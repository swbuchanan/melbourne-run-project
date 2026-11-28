"""The archive of Melbourne runs that the published progress tracker is built from.

The raw inputs to this project do not fit in git: ``gpx/`` holds 190-odd
personal GPX files and ``data/`` holds a 300 MB Vicmap geodatabase, both
gitignored. The published tracker must be reproducible without them - by an
unattended runner, or from a fresh clone. This module is the bridge: it keeps
the Melbourne runs - and only the Melbourne runs - in one small, git-tracked
JSON file that is the single input to :mod:`melbourne_run.progress`.

Two ways in:

* :func:`bootstrap_from_gpx` reads the local ``gpx/`` archive, on a machine
  that has it. ``melbourne-run update`` calls it every time; existing entries
  are left alone.
* :func:`melbourne_run.strava_sync.sync` appends runs published to Strava
  since the newest one already in the store, without needing ``gpx/``. It
  is the piece an unattended runner would call; no workflow calls it yet.

Traces are decimated on the way in (:func:`decimate`) and stored at six
decimal places. Raw Strava traces sample every second or two, which is far
more detail than suburb-sized polygons or a metro-scale map can use; dropping
the redundant points shrinks the store about fivefold without changing which
suburbs a run is found to have entered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from shapely.geometry import LineString

from . import boundaries, paths

DEFAULT_STORE_PATH = paths.TRACKED_DATA_DIR / "melbourne_runs.json"

# Six decimals is ~0.1 m at Melbourne's latitude: fine enough that storage
# rounding does not measurably lengthen a trace.
COORD_PRECISION = 6

# Douglas-Peucker tolerance for :func:`decimate`, in degrees (~1.1 m). Chosen
# as the largest value that leaves the computed suburb set untouched while
# still removing most of the per-second sampling redundancy.
DECIMATE_TOLERANCE_DEGREES = 1e-5

ID_PREFIX = "run_"
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass
class Run:
    """One Melbourne run: when it happened and where it went."""

    id: str
    start: datetime
    coords: list[tuple[float, float]] = field(default_factory=list)
    source: str = "gpx"
    strava_id: int | None = None

    @property
    def filename(self) -> str:
        """The ``gpx/`` filename this run came from, or would be saved as."""
        return f"{self.id}.gpx"


def run_id_for(start: datetime) -> str:
    """Stable id for a run, matching the ``gpx/run_<ISO>Z.gpx`` convention.

    Keying on the start instant rather than the Strava activity id means a run
    bootstrapped from a local GPX file and the same run seen later through the
    API collapse to one entry.
    """
    return ID_PREFIX + start.astimezone(UTC).strftime(TIMESTAMP_FORMAT)


def start_from_run_id(run_id: str) -> datetime | None:
    """Inverse of :func:`run_id_for`; None if the id is not in that form."""
    stamp = run_id.removeprefix(ID_PREFIX)
    try:
        return datetime.strptime(stamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def is_in_melbourne(coords) -> bool:
    """True if any point falls inside :data:`boundaries.MELBOURNE_BBOX`.

    Geography, not date: the GPX archive mixes Canberra, travel and Melbourne
    runs throughout, and a Melbourne-era run can still be somewhere else.
    """
    west, south, east, north = boundaries.MELBOURNE_BBOX
    return any(south <= lat <= north and west <= lon <= east for lat, lon in coords)


def decimate(
    coords, tolerance: float = DECIMATE_TOLERANCE_DEGREES
) -> list[tuple[float, float]]:
    """Drop trackpoints that do not change the shape of the trace.

    Douglas-Peucker in degrees, which is anisotropic (a degree of longitude is
    shorter than a degree of latitude) but at a ~1 m tolerance the difference
    does not matter. Traces of fewer than three points are returned unchanged.
    """
    if len(coords) < 3:
        return [tuple(point) for point in coords]

    # Shapely is (x, y) = (lon, lat); the store is (lat, lon).
    line = LineString([(lon, lat) for lat, lon in coords]).simplify(tolerance)
    return [(lat, lon) for lon, lat in line.coords]


def _round(coords) -> list[tuple[float, float]]:
    return [
        (round(float(lat), COORD_PRECISION), round(float(lon), COORD_PRECISION))
        for lat, lon in coords
    ]


def load(path: Path | str = DEFAULT_STORE_PATH) -> list[Run]:
    """Read the store, oldest run first. Missing file means an empty store."""
    path = Path(path)
    if not path.exists():
        return []

    payload = json.loads(path.read_text())
    runs = [
        Run(
            id=entry["id"],
            start=datetime.fromisoformat(entry["start"]),
            coords=[tuple(point) for point in entry["coords"]],
            source=entry.get("source", "gpx"),
            strava_id=entry.get("strava_id"),
        )
        for entry in payload["runs"]
    ]
    return sorted(runs, key=lambda run: run.start)


def save(runs: list[Run], path: Path | str = DEFAULT_STORE_PATH) -> Path:
    """Write the store, oldest run first.

    The JSON is laid out one run per line with inline coordinates so that a
    new run shows up as a single added line in ``git diff``.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    lines = []
    for run in sorted(runs, key=lambda run: run.start):
        entry = {
            "id": run.id,
            "start": run.start.astimezone(UTC).isoformat(),
            "source": run.source,
            "strava_id": run.strava_id,
            "coords": _round(run.coords),
        }
        lines.append("    " + json.dumps(entry, separators=(",", ":")))

    path.write_text('{\n  "runs": [\n' + ",\n".join(lines) + "\n  ]\n}\n")
    return path


def latest_start(runs: list[Run]) -> datetime | None:
    """Start time of the newest run in the store, or None if it is empty."""
    return max((run.start for run in runs), default=None)


def merge(runs: list[Run], new_runs) -> tuple[list[Run], list[Run]]:
    """Add runs whose id is not already present.

    The first copy of an id wins, whether it is already stored or earlier in
    ``new_runs``. Returns the merged list and just the runs that were actually
    added, so callers can report and skip committing when nothing changed.
    """
    by_id = {run.id: run for run in runs}
    added = []
    for run in new_runs:
        if run.id not in by_id:
            by_id[run.id] = run
            added.append(run)
    return sorted(by_id.values(), key=lambda run: run.start), added


def bootstrap_from_gpx(
    gpx_dir: Path | str = paths.GPX_DIR,
    path: Path | str = DEFAULT_STORE_PATH,
) -> tuple[list[Run], list[Run], list[tuple[str, str]]]:
    """Add every Melbourne run in ``gpx_dir`` to the store and save it.

    Non-Melbourne runs - most of the archive - are passed over silently;
    that is the normal case, not a problem. Files that cannot be read are
    returned as ``(filename, reason)`` pairs for the caller to report, since
    a handful of truncated downloads sit in the archive permanently and
    listing them on every update is just noise.

    Existing entries are left alone, so this is safe to re-run.
    """
    from .parsers import get_parser_for

    gpx_dir = Path(gpx_dir)
    found = []
    skipped = []
    for gpx_path in sorted(gpx_dir.glob("run_*.gpx")):
        start = start_from_run_id(gpx_path.name.removesuffix(".gpx"))
        if start is None:
            skipped.append((gpx_path.name, "filename has no usable timestamp"))
            continue
        try:
            coords = get_parser_for(gpx_path).parse(gpx_path)
        except Exception as error:  # noqa: BLE001
            # Deliberately broad: skip an unreadable GPX, keep going.
            skipped.append((gpx_path.name, str(error)))
            continue
        if not coords:
            skipped.append((gpx_path.name, "no trackpoints"))
            continue
        if not is_in_melbourne(coords):
            continue
        found.append(
            Run(
                id=run_id_for(start),
                start=start,
                coords=decimate(coords),
                source="gpx",
            )
        )

    runs, added = merge(load(path), found)
    save(runs, path)
    return runs, added, skipped


if __name__ == "__main__":
    runs, added, skipped = bootstrap_from_gpx()
    for name, reason in skipped:
        print(f"Skipped {name}: {reason}")
    print(
        f"{len(added)} run(s) added; store now holds {len(runs)} Melbourne run(s) "
        f"-> {DEFAULT_STORE_PATH}"
    )
