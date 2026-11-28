"""Suburb boundary data for the Melbourne metro area.

Source of truth is Vicmap Admin's ``LOCALITY_POLYGON`` layer (the Victorian
government's official/gazetted locality boundaries), downloaded as
``data/VMADMIN.gdb``. This module loads that layer once, trims it to the
Melbourne metro area, and caches the result as ``data/suburbs.geojson`` so
later runs don't need the (large) source geodatabase to be read again.

What counts as Melbourne is decided by :func:`select_melbourne`: a locality
is in when its centroid lies inside :data:`MELBOURNE_BBOX`. The localities
that rule selects are frozen in ``tracked_data/melbourne_localities.csv``,
which is what the published total counts (see :func:`restrict_to_localities`).
Rebuilding from the source geodatabase checks the rule's result against that
list, so a change in the source data cannot silently move the total.
"""

from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point

from . import paths

# Approximate metropolitan Melbourne bounding box (lon/lat, EPSG:4326).
# A locality belongs to Melbourne when its centroid is inside this box; see
# select_melbourne. Edit this if the project's definition of "Melbourne"
# changes, then update tracked_data/melbourne_localities.csv to match.
MELBOURNE_BBOX = (
    144.55,  # west
    -38.15,  # south
    145.55,  # east
    -37.45,  # north
)

SUBURB_NAME_COLUMN = "LOCALITY_NAME"

# GDA2020 / MGA zone 55, in metres. Centroids are computed here rather than in
# lon/lat, where a degree of longitude is shorter than a degree of latitude.
PROJECTED_CRS = "EPSG:7855"

# Where the runs start from: the apartment in Southbank. Every "run from home
# to somewhere" in this project is measured from here.
HOME_LATLON = (-37.8226, 144.9648)

# How close to HOME_LATLON a run's first trackpoint must be for the run to
# count as starting from home. The watch takes a moment to get a GPS fix, so
# a run from the apartment starts a few hundred metres down the road (no
# tracked run from home starts more than 700 m away), while runs from
# elsewhere start kilometres away. 1 km sits well clear of both.
HOME_RADIUS_M = 1_000

SUBURBS_FILENAME = "suburbs.geojson"
SOURCE_GDB_FILENAME = "VMADMIN.gdb"

# Tracked: the localities that make up Melbourne, one name per row.
DEFAULT_LOCALITIES_PATH = paths.TRACKED_DATA_DIR / "melbourne_localities.csv"


def centroid_in_bbox(
    localities: gpd.GeoDataFrame, bbox: tuple[float, float, float, float]
) -> pd.Series:
    """Whether each locality's centroid lies inside ``bbox`` (lon/lat).

    The centroid is computed in :data:`PROJECTED_CRS` and converted back to
    lon/lat for the comparison, because the box is defined in lon/lat. Points
    on the box's edge count as inside.
    """
    centroids = localities.geometry.to_crs(PROJECTED_CRS).centroid.to_crs("EPSG:4326")
    west, south, east, north = bbox
    return centroids.x.between(west, east) & centroids.y.between(south, north)


def select_melbourne(
    localities: gpd.GeoDataFrame,
    bbox: tuple[float, float, float, float] = MELBOURNE_BBOX,
) -> gpd.GeoDataFrame:
    """Keep the localities whose centroid lies inside ``bbox``.

    Merely touching the box is not enough: that would bring in places such as
    Drysdale, Macedon and Healesville, which are mostly outside it.
    """
    return localities[centroid_in_bbox(localities, bbox)]


def read_locality_list(path: Path | str = DEFAULT_LOCALITIES_PATH) -> list[str]:
    """The frozen list of Melbourne locality names."""
    names = pd.read_csv(path, dtype=str, keep_default_na=False)[SUBURB_NAME_COLUMN]
    duplicated = sorted(set(names[names.duplicated()]))
    if duplicated:
        raise ValueError(f"{path} lists these localities twice: {duplicated}")
    return list(names)


def check_against_list(
    localities: gpd.GeoDataFrame, path: Path | str = DEFAULT_LOCALITIES_PATH
) -> None:
    """Raise unless ``localities`` are exactly the ones in the frozen list."""
    selected = set(localities[SUBURB_NAME_COLUMN])
    frozen = set(read_locality_list(path))
    if selected == frozen:
        return
    raise ValueError(
        f"The Melbourne localities no longer match {path}.\n"
        f"  Selected but not listed: {sorted(selected - frozen)}\n"
        f"  Listed but not selected: {sorted(frozen - selected)}\n"
        "If the change is intended, update the list to match; the published "
        "total counts the localities it names."
    )


def restrict_to_localities(
    suburbs: gpd.GeoDataFrame, path: Path | str = DEFAULT_LOCALITIES_PATH
) -> gpd.GeoDataFrame:
    """Keep only the polygons of the localities in the frozen list.

    The list, not the polygon file, decides what is counted: extra polygons
    are dropped, and a listed locality without a polygon is an error.
    """
    names = read_locality_list(path)
    missing = sorted(set(names) - set(suburbs[SUBURB_NAME_COLUMN]))
    if missing:
        raise ValueError(f"No polygon for these localities listed in {path}: {missing}")
    return suburbs[suburbs[SUBURB_NAME_COLUMN].isin(names)]


def _build_suburbs(data_dir: Path, localities_path: Path | str) -> gpd.GeoDataFrame:
    gdb_path = data_dir / SOURCE_GDB_FILENAME
    if not gdb_path.exists():
        raise FileNotFoundError(
            f"Could not find {gdb_path}. Download Vicmap Admin's LOCALITY_POLYGON "
            "layer (VMADMIN.gdb) into the data/ directory first."
        )

    # The bbox filter only narrows the read to the localities touching the
    # box; select_melbourne then applies the actual rule.
    localities = gpd.read_file(
        gdb_path,
        layer="LOCALITY_POLYGON",
        engine="pyogrio",
        bbox=MELBOURNE_BBOX,
        columns=[SUBURB_NAME_COLUMN, "GAZETTED_LOCALITY_NAME"],
    )
    suburbs = select_melbourne(localities.to_crs("EPSG:4326"))
    check_against_list(suburbs, localities_path)
    return suburbs


def load_suburbs(
    data_dir: Path | str = paths.DATA_DIR,
    force_rebuild: bool = False,
    localities_path: Path | str = DEFAULT_LOCALITIES_PATH,
) -> gpd.GeoDataFrame:
    """Load Melbourne suburb boundary polygons.

    Reads the cached ``data/suburbs.geojson`` if present; otherwise (or if
    ``force_rebuild`` is set) rebuilds it from ``data/VMADMIN.gdb``, checks
    the result against the list at ``localities_path``, and writes the cache
    for next time. A cache written under an earlier, looser rule is trimmed
    by the same :func:`select_melbourne` rule as it is read.
    """
    data_dir = Path(data_dir)
    suburbs_path = data_dir / SUBURBS_FILENAME

    if suburbs_path.exists() and not force_rebuild:
        return select_melbourne(gpd.read_file(suburbs_path))

    suburbs = _build_suburbs(data_dir, localities_path)
    data_dir.mkdir(parents=True, exist_ok=True)
    suburbs.to_file(suburbs_path, driver="GeoJSON")
    return suburbs


def suburb_containing(
    lat: float,
    lon: float,
    suburbs: gpd.GeoDataFrame | None = None,
    data_dir: Path | str = paths.DATA_DIR,
) -> str | None:
    """Return the name of the suburb containing (lat, lon), or None."""
    if suburbs is None:
        suburbs = load_suburbs(data_dir)

    point = Point(lon, lat)
    matches = suburbs[suburbs.contains(point)]
    if matches.empty:
        return None
    return matches.iloc[0][SUBURB_NAME_COLUMN]


if __name__ == "__main__":
    suburbs = load_suburbs(force_rebuild=True)
    print(f"Loaded {len(suburbs):,} suburbs -> {paths.DATA_DIR / SUBURBS_FILENAME}")
