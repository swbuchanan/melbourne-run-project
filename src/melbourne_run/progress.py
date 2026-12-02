"""Phase 3: how much of Melbourne has actually been run.

Each run is treated as a line: its stored trackpoints joined in order by
straight segments. A run has visited every suburb the line goes inside for
any positive length, and each suburb is credited with exactly the length of
line inside it. No street graph is involved. See :func:`compute` for the
rules at boundaries.

Lengths are measured in :data:`METRIC_CRS` (GDA2020 / MGA zone 55, metres),
which agrees with the ellipsoidal (GRS80) length of the tracked runs to about
0.002%. Distances from home stay great-circle (:func:`_haversine_m`): they are
compared with a 1 km radius, where that difference does not matter.

The polygons used here are a simplified copy of the Vicmap boundaries
(:func:`load_publish_suburbs`), not the full-resolution ones, so that the
same computation runs locally and in CI, where the source geodatabase is not
available. See :func:`build_publish_suburbs` for how the simplification
keeps neighbouring suburbs meeting edge to edge.

Inputs come from :mod:`melbourne_run.run_store`, never from ``gpx/``
directly, for the same reason.

Every run counts toward coverage wherever it starts. Each run is also flagged
as starting from home or not, by how far its first trackpoint is from
:data:`boundaries.HOME_LATLON`, and the suburbs reached by runs from home are
counted alongside the overall figures, never instead of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from . import boundaries, paths, run_store

DEFAULT_SUBURBS_PATH = paths.TRACKED_DATA_DIR / "suburbs_publish.geojson"
DEFAULT_PROGRESS_CSV = paths.DATA_DIR / "progress.csv"

NAME = boundaries.SUBURB_NAME_COLUMN

#: Where every length is measured: GDA2020 / MGA zone 55, in metres.
METRIC_CRS = boundaries.PROJECTED_CRS

# Simplification applied to the published polygons: shapely.coverage_simplify
# with this tolerance in METRIC_CRS, then coordinates snapped to 1e-5 degrees,
# about 1.1 m. The tolerance is not a distance bound; at 10 the boundaries
# move up to 36 m from the source (25 m at the 99th percentile), about as far
# as the earlier per-polygon 20 m simplification moved them.
SIMPLIFY_TOLERANCE = 10
COORD_PRECISION_DEGREES = 1e-5

# A piece of route inside a suburb shorter than this is floating-point noise
# (a trackpoint that lies on a boundary, projected), not a visit. Real corner
# clips measured against the full-resolution boundaries go down to 0.9 m.
_NOISE_METRES = 1e-3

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
    and too big to inline into a web page. The suburbs are simplified
    together, as a coverage (:func:`shapely.coverage_simplify`), so that
    every stretch of boundary two suburbs share is simplified once and stays
    shared. Simplifying each polygon on its own leaves slivers where
    neighbours overlap or miss each other, and a run along a boundary road
    would then pass through two suburbs at once.
    """
    suburbs = boundaries.load_suburbs(data_dir, localities_path=localities_path)
    # Checked here as well as in load_suburbs, which skips the check when it
    # reads its own cache rather than the source geodatabase.
    boundaries.check_against_list(suburbs, localities_path)
    projected = suburbs[[NAME, "geometry"]].to_crs(METRIC_CRS)
    simplified = gpd.GeoDataFrame(
        {NAME: projected[NAME]},
        geometry=shapely.coverage_simplify(
            projected.geometry.to_numpy(), SIMPLIFY_TOLERANCE
        ),
        index=projected.index,
        crs=METRIC_CRS,
    ).to_crs("EPSG:4326")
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
    "22 of 446" figure needs. ``visits`` has one row per run and suburb it
    went inside, with the kilometres inside, kept for drilling into a single
    run.

    ``per_run["from_home"]`` says whether a run started within
    :data:`boundaries.HOME_RADIUS_M` of home, and ``per_suburb["runs_from_home"]`` counts
    only those runs. Every other figure counts every run.
    """

    per_run: pd.DataFrame
    per_suburb: pd.DataFrame
    visits: pd.DataFrame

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
                "Visits:    a run visits every suburb its route goes inside",
                (
                    f"From home: {self.runs_from_home} of {len(self.per_run)} runs"
                    f" start within {boundaries.HOME_RADIUS_M / 1000:g} km of home;"
                    f" they reach {self.suburbs_visited_from_home} of"
                    f" {self.suburbs_total} suburbs"
                ),
            ]
        )


def _segments(runs: list[run_store.Run]) -> tuple[np.ndarray, np.ndarray]:
    """Every run as straight segments between its trackpoints, in metres.

    Returns the segments, in run order and along each run, and the position
    in ``runs`` of the run each one belongs to. A run with fewer than two
    trackpoints has no segments.
    """
    counts = np.array([len(run.coords) for run in runs], dtype=int)
    if counts.sum() == 0:
        return np.array([], dtype=object), np.array([], dtype=int)

    lat_lon = np.array([point for run in runs for point in run.coords], dtype=float)
    xy = (
        gpd.GeoSeries(gpd.points_from_xy(lat_lon[:, 1], lat_lon[:, 0]), crs="EPSG:4326")
        .to_crs(METRIC_CRS)
        .get_coordinates()
        .to_numpy()
    )
    run_of_point = np.repeat(np.arange(len(runs)), counts)
    starts = np.flatnonzero(run_of_point[:-1] == run_of_point[1:])
    segments = shapely.linestrings(np.stack([xy[starts], xy[starts + 1]], axis=1))
    return segments, run_of_point[starts]


def _shares(segments: np.ndarray, polygons: np.ndarray) -> pd.DataFrame:
    """How much of each segment lies in each polygon, in metres.

    One row per (segment, polygon, piece of the segment inside the polygon),
    with ``offset``, how far along the segment the piece starts, and
    ``metres``. A stretch of segment inside several polygons at once, which
    only happens along a boundary they share, is shared equally between
    them, so every metre is credited once.
    """
    if len(segments) == 0:
        empty = np.array([], dtype=int)
        return pd.DataFrame(
            {"segment": empty, "polygon": empty, "offset": [], "metres": []}
        )

    segment, polygon = shapely.STRtree(polygons).query(segments, predicate="intersects")
    pieces = shapely.intersection(segments[segment], polygons[polygon])
    # A segment can leave a polygon and come back; keep each stretch inside,
    # and drop the points where it only touches the boundary.
    parts, pair = shapely.get_parts(pieces, return_index=True)
    stretches = (shapely.get_type_id(parts) == shapely.GeometryType.LINESTRING) & (
        shapely.length(parts) > _NOISE_METRES
    )
    parts, pair = parts[stretches], pair[stretches]
    segment, polygon = segment[pair], polygon[pair]

    # Each stretch is an interval along its (straight) segment.
    ends = [
        shapely.line_locate_point(segments[segment], shapely.get_point(parts, end))
        for end in (0, -1)
    ]
    start, stop = np.minimum(*ends), np.maximum(*ends)
    metres = stop - start

    # Where intervals of one segment overlap, split the overlap equally.
    order = np.argsort(segment, kind="stable")
    _, first, count = np.unique(segment[order], return_index=True, return_counts=True)
    for rows in (order[f : f + n] for f, n in zip(first, count, strict=True) if n > 1):
        metres[rows] = 0.0
        cuts = np.unique(np.concatenate([start[rows], stop[rows]]))
        for left, right in pairwise(cuts):
            middle = (left + right) / 2
            covering = rows[(start[rows] <= middle) & (middle <= stop[rows])]
            if covering.size:
                metres[covering] += (right - left) / covering.size

    return pd.DataFrame(
        {"segment": segment, "polygon": polygon, "offset": start, "metres": metres}
    )


def home_distance_m(runs: list[run_store.Run]) -> np.ndarray:
    """How far each run starts from home: its first trackpoint, in metres.

    Great-circle distance. A run with no trackpoints has no start, so its
    distance is NaN.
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
) -> Progress:
    """Compute suburb coverage from the run store.

    Each run is a line through its trackpoints, and every length is measured
    along it in :data:`METRIC_CRS`, the run's own distance included, so a
    run's kilometres always equal the sum of what it credits to suburbs
    plus what it ran outside them. The rules:

    - A run visits a suburb when any positive length of its line is inside
      the suburb's polygon, however short: a straight segment across a narrow
      suburb or across a corner counts even with no trackpoint inside. The
      boundaries are simplified, so a clip of a few metres can be an
      artefact; but real clips that short exist too, and no threshold tells
      them apart.
    - A line that only touches a polygon, at a point, has no length inside
      and does not visit it.
    - A stretch of line exactly along a boundary two suburbs share is inside
      both, so it visits both and its length is split equally between them.
      Every metre is credited once, so the suburbs' kilometres add up to the
      length of route inside Melbourne.
    - A suburb's kilometres include every pass, so a route run there and back
      counts twice.

    A run starts from home when its first trackpoint is within
    :data:`boundaries.HOME_RADIUS_M` of :data:`boundaries.HOME_LATLON`. That only adds the
    ``from_home`` and ``runs_from_home`` columns; which runs count toward
    coverage does not depend on it.
    """
    if runs is None:
        runs = run_store.load()
    if suburbs is None:
        suburbs = load_publish_suburbs()

    ids = [run.id for run in runs]
    starts = {run.id: run.start for run in runs}
    distances = home_distance_m(runs)
    # NaN, for a run with no trackpoints, compares False: no start, not home.
    at_home = distances <= boundaries.HOME_RADIUS_M
    from_home = dict(zip(ids, at_home, strict=True))

    segments, run_of_segment = _segments(runs)
    polygons = suburbs.to_crs(METRIC_CRS)
    shares = _shares(segments, polygons.geometry.to_numpy())
    shares["run"] = [ids[position] for position in run_of_segment[shares["segment"]]]
    shares["suburb"] = polygons[NAME].to_numpy()[shares["polygon"]]

    # One row per (run, suburb) the run went inside, in the order it did.
    visits = (
        shares.sort_values(["segment", "offset"], kind="stable")
        .reset_index(drop=True)
        .rename_axis("entered")
        .reset_index()
        .groupby(["run", "suburb"], as_index=False)
        .agg(km=("metres", "sum"), entered=("entered", "min"))
        .sort_values("entered", kind="stable")
        .reset_index(drop=True)
    )
    visits["km"] /= 1000
    visits["start"] = visits["run"].map(starts)
    visits["from_home"] = visits["run"].map(from_home).astype(bool)

    km_by_run = (
        pd.Series(shapely.length(segments), dtype=float)
        .groupby(run_of_segment)
        .sum()
        .reindex(range(len(runs)), fill_value=0.0)
        / 1000
    )
    entry_order = visits.groupby("run", sort=False)["suburb"].apply(list)

    per_run = pd.DataFrame(
        {
            "run": ids,
            "start": [run.start for run in runs],
            "home_distance_m": distances,
            "from_home": at_home,
            "km": km_by_run.to_numpy(),
        }
    )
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
        visits=visits.drop(columns="entered"),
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
