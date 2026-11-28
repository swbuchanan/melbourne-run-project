"""Phase 3: how much of Melbourne has actually been run.

Suburb coverage is decided by plain point-in-polygon: every trackpoint of
every run is spatially joined against the suburb polygons, and a run counts
as having gone through a suburb once at least ``min_points`` of its points
land inside that polygon. No street graph is involved. Suburb polygons are
large and simple, so the GPS noise that makes graph map-matching fragile does
not matter at this scale.

The polygons used here are a simplified copy of the Vicmap boundaries
(:func:`load_publish_suburbs`), not the full-resolution ones, so that the
same computation runs locally and in CI, where the source geodatabase is not
available. See that function for why the simplification is harmless.

Inputs come from :mod:`melbourne_run.run_store`, never from ``gpx/``
directly, for the same reason.

Every run counts toward coverage wherever it starts. Each run is also flagged
as starting from home or not, by how far its first trackpoint is from
:data:`boundaries.HOME_LATLON`, and the suburbs reached by runs from home are
counted alongside the overall figures, never instead of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from . import boundaries, paths, run_store

DEFAULT_SUBURBS_PATH = paths.TRACKED_DATA_DIR / "suburbs_publish.geojson"
DEFAULT_PROGRESS_CSV = paths.DATA_DIR / "progress.csv"

NAME = boundaries.SUBURB_NAME_COLUMN

# Simplification applied to the published polygons. 20 m in EPSG:7855
# (metres); coordinates then snapped to 1e-5 degrees, about 1.1 m.
SIMPLIFY_METRES = 20
COORD_PRECISION_DEGREES = 1e-5

#: Default "hit" threshold: how many trackpoints must land in a suburb for
#: the run to count as having gone through it.
DEFAULT_MIN_POINTS = 1

EARTH_RADIUS_M = 6_371_000.0


def _haversine_m(lat1, lon1, lat2, lon2):
    phi1, phi2 = np.radians(lat1), np.radians(lat2)
    dphi = np.radians(lat2 - lat1)
    dlambda = np.radians(lon2 - lon1)
    a = np.sin(dphi / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


def build_publish_suburbs(
    data_dir: Path | str = paths.DATA_DIR,
    localities_path: Path | str = boundaries.DEFAULT_LOCALITIES_PATH,
) -> gpd.GeoDataFrame:
    """Simplify the full Vicmap boundaries down to a git-tracked size.

    The full ``data/suburbs.geojson`` is 20 MB, which is too big to commit
    and too big to inline into a web page. Simplifying to 20 m and snapping
    coordinates to ~1.1 m brings all 446 metro suburbs to under a megabyte.
    Both tolerances are well inside the GPS noise of the traces being
    classified, so suburb assignment is unaffected except for points within a
    few metres of a boundary - where which suburb "really" applies is already
    arbitrary.
    """
    suburbs = boundaries.load_suburbs(data_dir, localities_path=localities_path)
    # Checked here as well as in load_suburbs, which skips the check when it
    # reads its own cache rather than the source geodatabase.
    boundaries.check_against_list(suburbs, localities_path)
    suburbs = suburbs[[NAME, "geometry"]]
    simplified = suburbs.to_crs("EPSG:7855")
    simplified.geometry = simplified.geometry.simplify(
        SIMPLIFY_METRES, preserve_topology=True
    )
    simplified = simplified.to_crs("EPSG:4326")
    simplified.geometry = shapely.set_precision(
        simplified.geometry, COORD_PRECISION_DEGREES
    )
    return simplified


def load_publish_suburbs(
    path: Path | str = DEFAULT_SUBURBS_PATH,
    data_dir: Path | str = paths.DATA_DIR,
    force_rebuild: bool = False,
    localities_path: Path | str = boundaries.DEFAULT_LOCALITIES_PATH,
) -> gpd.GeoDataFrame:
    """Load the git-tracked simplified suburb polygons.

    Only the localities named in the frozen list at ``localities_path`` are
    returned (:func:`boundaries.restrict_to_localities`), so that list, not
    the polygon file, sets the published total.

    Rebuilds the polygons from ``data/VMADMIN.gdb`` if the tracked file is
    missing, which only works on a machine that has the source geodatabase.
    """
    path = Path(path)
    if path.exists() and not force_rebuild:
        return boundaries.restrict_to_localities(gpd.read_file(path), localities_path)

    suburbs = build_publish_suburbs(data_dir, localities_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    suburbs.to_file(path, driver="GeoJSON", coordinate_precision=5)
    return suburbs


@dataclass
class Progress:
    """The computed state of the project.

    ``per_run`` has one row per run; ``per_suburb`` has one row for *every*
    metro suburb, including the unvisited ones, which is what the published
    "22 of 446" figure needs. ``points`` is the per-trackpoint join, kept for
    drawing maps and for drilling into a single run.

    ``per_run["from_home"]`` says whether a run started within
    ``home_radius_m`` of home, and ``per_suburb["runs_from_home"]`` counts
    only those runs. Every other figure counts every run.
    """

    per_run: pd.DataFrame
    per_suburb: pd.DataFrame
    points: pd.DataFrame
    min_points: int
    home_radius_m: float

    @property
    def suburbs_total(self) -> int:
        return len(self.per_suburb)

    @property
    def suburbs_visited(self) -> int:
        return int((self.per_suburb["runs"] > 0).sum())

    @property
    def suburbs_remaining(self) -> int:
        return self.suburbs_total - self.suburbs_visited

    @property
    def total_km(self) -> float:
        return float(self.per_run["km"].sum())

    @property
    def runs_from_home(self) -> int:
        return int(self.per_run["from_home"].sum())

    @property
    def suburbs_visited_from_home(self) -> int:
        return int((self.per_suburb["runs_from_home"] > 0).sum())

    def summary(self) -> str:
        """One-line-per-fact summary, for the CLI and the notebook."""
        if self.per_run.empty:
            return "No Melbourne runs recorded yet."
        first = self.per_run["start"].min().date()
        latest = self.per_run["start"].max().date()
        return "\n".join(
            [
                f"Runs:      {len(self.per_run)} ({first} to {latest})",
                f"Distance:  {self.total_km:,.1f} km",
                (
                    f"Suburbs:   {self.suburbs_visited} of {self.suburbs_total}"
                    f" ({self.suburbs_remaining} remaining)"
                ),
                f"Threshold: {self.min_points} point(s) inside a suburb counts as a visit",
                (
                    f"From home: {self.runs_from_home} of {len(self.per_run)} runs"
                    f" start within {self.home_radius_m / 1000:g} km of home;"
                    f" they reach {self.suburbs_visited_from_home} of"
                    f" {self.suburbs_total} suburbs"
                ),
            ]
        )


def _join_points(runs: list[run_store.Run], suburbs: gpd.GeoDataFrame) -> pd.DataFrame:
    """Label every trackpoint with its suburb and its distance from the last one."""
    rows = [
        (run.id, index, lat, lon)
        for run in runs
        for index, (lat, lon) in enumerate(run.coords)
    ]
    columns = ["run", "idx", "lat", "lon"]
    if not rows:
        return pd.DataFrame(columns=[*columns, "suburb", "seg_m"])

    points = pd.DataFrame(rows, columns=columns)
    points = gpd.GeoDataFrame(
        points,
        geometry=gpd.points_from_xy(points["lon"], points["lat"]),
        crs="EPSG:4326",
    )

    joined = gpd.sjoin(
        points, suburbs[[NAME, "geometry"]], how="left", predicate="within"
    )
    # A point exactly on a shared boundary matches both suburbs; keep one.
    joined = joined[~joined.index.duplicated(keep="first")]
    joined = joined.sort_values(["run", "idx"])
    joined = joined.rename(columns={NAME: "suburb"}).drop(columns="index_right")

    # Distance from the previous point of the same run; 0 for the first point.
    previous_lat = joined.groupby("run")["lat"].shift()
    previous_lon = joined.groupby("run")["lon"].shift()
    joined["seg_m"] = _haversine_m(
        previous_lat, previous_lon, joined["lat"], joined["lon"]
    ).fillna(0.0)

    return pd.DataFrame(joined.drop(columns="geometry"))


def home_distance_m(runs: list[run_store.Run]) -> np.ndarray:
    """How far each run starts from home: its first trackpoint, in metres.

    Great-circle distance, like every other distance here. A run with no
    trackpoints has no start, so its distance is NaN.
    """
    starts = np.array(
        [run.coords[0] if run.coords else (np.nan, np.nan) for run in runs],
        dtype=float,
    ).reshape(-1, 2)
    home_lat, home_lon = boundaries.HOME_LATLON
    return _haversine_m(home_lat, home_lon, starts[:, 0], starts[:, 1])


def compute(
    runs: list[run_store.Run] | None = None,
    suburbs: gpd.GeoDataFrame | None = None,
    min_points: int = DEFAULT_MIN_POINTS,
    home_radius_m: float = boundaries.HOME_RADIUS_M,
) -> Progress:
    """Compute suburb coverage from the run store.

    Distance inside a suburb is attributed to whichever suburb a segment's
    *end* point falls in, rather than being split at the boundary. At a 1-2
    second sampling rate the segments are a few metres long, so the error per
    boundary crossing is negligible.

    A run starts from home when its first trackpoint is within
    ``home_radius_m`` of :data:`boundaries.HOME_LATLON`. That only adds the
    ``from_home`` and ``runs_from_home`` columns; which runs count toward
    coverage does not depend on it.
    """
    if runs is None:
        runs = run_store.load()
    if suburbs is None:
        suburbs = load_publish_suburbs()

    points = _join_points(runs, suburbs)
    starts = {run.id: run.start for run in runs}
    distances = home_distance_m(runs)
    # NaN, for a run with no trackpoints, compares False: no start, not home.
    at_home = distances <= home_radius_m
    from_home = dict(zip([run.id for run in runs], at_home, strict=True))

    # One row per (suburb, run) that cleared the threshold.
    inside = points.dropna(subset=["suburb"])
    visits = (
        inside.groupby(["suburb", "run"])
        .agg(points=("idx", "size"), km=("seg_m", "sum"))
        .reset_index()
    )
    visits = visits[visits["points"] >= min_points]
    visits["km"] /= 1000
    visits["start"] = visits["run"].map(starts)
    visits["from_home"] = visits["run"].map(from_home).astype(bool)

    # Per-run distance, and the suburbs it entered in the order it entered them.
    km_by_run = points.groupby("run")["seg_m"].sum() / 1000
    cleared = set(zip(visits["run"], visits["suburb"], strict=True))
    entry_order = (
        inside.groupby(["run", "suburb"])["idx"]
        .min()
        .reset_index()
        .pipe(
            # An explicit boolean mask: a plain empty list would select no
            # columns rather than no rows.
            lambda table: table[
                np.array(
                    [
                        (run, suburb) in cleared
                        for run, suburb in zip(
                            table["run"], table["suburb"], strict=True
                        )
                    ],
                    dtype=bool,
                )
            ]
        )
        .sort_values(["run", "idx"])
        .groupby("run")["suburb"]
        .apply(list)
    )

    per_run = pd.DataFrame(
        {
            "run": [run.id for run in runs],
            "start": [run.start for run in runs],
            "home_distance_m": distances,
            "from_home": at_home,
        }
    )
    per_run["km"] = per_run["run"].map(km_by_run).fillna(0.0)
    per_run["suburbs"] = per_run["run"].map(entry_order)
    per_run["suburbs"] = per_run["suburbs"].apply(
        lambda value: value if isinstance(value, list) else []
    )
    per_run["n_suburbs"] = per_run["suburbs"].apply(len)
    per_run = per_run.sort_values("start").reset_index(drop=True)

    tally = visits.groupby("suburb").agg(
        runs=("run", "nunique"),
        km=("km", "sum"),
        first_run=("start", "min"),
        # visits has one row per (suburb, run), so this counts runs.
        runs_from_home=("from_home", "sum"),
    )
    per_suburb = (
        suburbs[[NAME]]
        .drop_duplicates()
        .rename(columns={NAME: "suburb"})
        .set_index("suburb")
        .join(tally)
    )
    per_suburb["runs"] = per_suburb["runs"].fillna(0).astype(int)
    per_suburb["km"] = per_suburb["km"].fillna(0.0)
    per_suburb["runs_from_home"] = per_suburb["runs_from_home"].fillna(0).astype(int)
    per_suburb = per_suburb.sort_values(
        ["runs", "km", "suburb"], ascending=[False, False, True]
    )

    return Progress(
        per_run=per_run,
        per_suburb=per_suburb,
        points=points,
        min_points=min_points,
        home_radius_m=home_radius_m,
    )


def write_progress_csv(
    progress: Progress, path: Path | str = DEFAULT_PROGRESS_CSV
) -> Path:
    """Write one row per metro suburb, visited or not."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    table = progress.per_suburb.copy()
    table["km"] = table["km"].round(2)
    table["first_run"] = table["first_run"].apply(
        lambda value: value.date().isoformat() if pd.notna(value) else ""
    )
    table.to_csv(path)
    return path


if __name__ == "__main__":
    progress = compute()
    print(progress.summary())
    print()
    print(f"Wrote {write_progress_csv(progress)}")
