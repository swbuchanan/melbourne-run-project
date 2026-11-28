"""Suburb boundary data for the Melbourne metro area.

Source of truth is Vicmap Admin's ``LOCALITY_POLYGON`` layer (the Victorian
government's official/gazetted locality boundaries), downloaded as
``data/VMADMIN.gdb``. This module loads that layer once, trims it to the
Melbourne metro area, and caches the result as ``data/suburbs.geojson`` so
later runs don't need the (large) source geodatabase to be read again.
"""

from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point

# Approximate metropolitan Melbourne bounding box (lon/lat, EPSG:4326).
# Edit this if the project's definition of "Melbourne" changes.
MELBOURNE_BBOX = (
    144.55,  # west
    -38.15,  # south
    145.55,  # east
    -37.45,  # north
)

SUBURB_NAME_COLUMN = "LOCALITY_NAME"

# Where the runs start from: the apartment in Southbank. Every "run from home
# to somewhere" in this project is measured from here.
HOME_LATLON = (-37.8226, 144.9648)

DEFAULT_DATA_DIR = Path("data")
SUBURBS_FILENAME = "suburbs.geojson"
SOURCE_GDB_FILENAME = "VMADMIN.gdb"


def _build_suburbs(data_dir: Path) -> gpd.GeoDataFrame:
    gdb_path = data_dir / SOURCE_GDB_FILENAME
    if not gdb_path.exists():
        raise FileNotFoundError(
            f"Could not find {gdb_path}. Download Vicmap Admin's LOCALITY_POLYGON "
            "layer (VMADMIN.gdb) into the data/ directory first."
        )

    localities = gpd.read_file(
        gdb_path,
        layer="LOCALITY_POLYGON",
        engine="pyogrio",
        bbox=MELBOURNE_BBOX,
        columns=[SUBURB_NAME_COLUMN, "GAZETTED_LOCALITY_NAME"],
    )
    return localities.to_crs("EPSG:4326")


def load_suburbs(
    data_dir: Path | str = DEFAULT_DATA_DIR, force_rebuild: bool = False
) -> gpd.GeoDataFrame:
    """Load Melbourne suburb boundary polygons.

    Reads the cached ``data/suburbs.geojson`` if present; otherwise (or if
    ``force_rebuild`` is set) rebuilds it from ``data/VMADMIN.gdb`` and
    writes the cache for next time.
    """
    data_dir = Path(data_dir)
    suburbs_path = data_dir / SUBURBS_FILENAME

    if suburbs_path.exists() and not force_rebuild:
        return gpd.read_file(suburbs_path)

    suburbs = _build_suburbs(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    suburbs.to_file(suburbs_path, driver="GeoJSON")
    return suburbs


def suburb_containing(
    lat: float,
    lon: float,
    suburbs: gpd.GeoDataFrame | None = None,
    data_dir: Path | str = DEFAULT_DATA_DIR,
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
    print(f"Loaded {len(suburbs):,} suburbs -> data/{SUBURBS_FILENAME}")
