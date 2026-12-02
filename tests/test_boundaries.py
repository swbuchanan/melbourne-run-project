"""What counts as Melbourne: the centroid rule and the frozen locality list.

Everything here runs on toy polygons in a temporary directory, including a
toy ``VMADMIN.gdb``, so it needs no ``data/``.
"""

import geopandas as gpd
import numpy as np
import pytest
import shapely
from builders import from_metres, write_locality_list
from shapely.geometry import Polygon, box

from melbourne_run import boundaries, progress

NAME = boundaries.SUBURB_NAME_COLUMN
WEST, SOUTH, EAST, NORTH = boundaries.MELBOURNE_BBOX

# Toy localities on one line of latitude, against the box's east edge.
INSIDE = "INSIDE"
CENTROID_IN = "CENTROID IN"  # 62% inside the box; its centroid is inside.
CENTROID_OUT = "CENTROID OUT"  # 25% inside the box; its centroid is outside.
TOUCHING = "TOUCHING"  # Shares only the box's edge.
OUTSIDE = "OUTSIDE"
TOY_LOCALITIES = {
    INSIDE: box(145.00, -37.90, 145.02, -37.88),
    CENTROID_IN: box(145.50, -37.90, 145.58, -37.88),
    CENTROID_OUT: box(145.53, -37.90, 145.61, -37.88),
    TOUCHING: box(EAST, -37.90, 145.60, -37.88),
    OUTSIDE: box(146.00, -37.90, 146.02, -37.88),
}
MELBOURNE = [CENTROID_IN, INSIDE]


def toy_localities() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            NAME: list(TOY_LOCALITIES),
            "GAZETTED_LOCALITY_NAME": list(TOY_LOCALITIES),
        },
        geometry=list(TOY_LOCALITIES.values()),
        crs="EPSG:4326",
    )


@pytest.fixture
def localities_csv(tmp_path):
    return write_locality_list(tmp_path / "localities.csv", MELBOURNE)


@pytest.fixture
def source_gdb(tmp_path):
    """A toy Vicmap Admin geodatabase, in lon/lat as the bbox prefilter needs."""
    toy_localities().to_crs("EPSG:7844").to_file(
        tmp_path / boundaries.SOURCE_GDB_FILENAME,
        layer="LOCALITY_POLYGON",
        driver="OpenFileGDB",
    )
    return tmp_path


def test_rule_keeps_a_locality_only_when_its_centroid_is_in_the_box():
    localities = toy_localities()

    selected = boundaries.select_melbourne(localities)

    assert sorted(selected[NAME]) == MELBOURNE
    # Every toy locality but OUTSIDE touches the box, which was the old rule.
    assert localities.intersects(box(WEST, SOUTH, EAST, NORTH)).sum() == 4


def test_centroid_is_computed_in_metres_not_degrees():
    # The planar centroid of this triangle in lon/lat is x = 145.33333, but in
    # GDA2020 / MGA zone 55 it is x = 145.33104, about 200 m further west. The
    # box edge sits between the two.
    triangle = Polygon([(145.0, -38.6), (146.0, -38.6), (145.0, -37.0)])
    localities = gpd.GeoDataFrame(
        {NAME: ["TRIANGLE"]}, geometry=[triangle], crs="EPSG:4326"
    )

    inside = boundaries.centroid_in_bbox(localities, (144.0, -39.0, 145.332, -36.0))

    assert inside.tolist() == [True]


def test_locality_list_rejects_duplicates(tmp_path):
    path = write_locality_list(tmp_path / "localities.csv", [INSIDE, OUTSIDE, INSIDE])

    with pytest.raises(ValueError, match=INSIDE):
        boundaries.read_locality_list(path)


def test_restrict_drops_unlisted_polygons(localities_csv):
    restricted = boundaries.restrict_to_localities(toy_localities(), localities_csv)

    assert sorted(restricted[NAME]) == MELBOURNE


def test_restrict_rejects_a_listed_locality_without_a_polygon(tmp_path):
    path = write_locality_list(tmp_path / "localities.csv", [INSIDE, "NOWHERE"])

    with pytest.raises(ValueError, match="NOWHERE"):
        boundaries.restrict_to_localities(toy_localities(), path)


def test_check_names_differences_both_ways(tmp_path):
    path = write_locality_list(tmp_path / "localities.csv", [INSIDE, "NOWHERE"])
    selected = boundaries.select_melbourne(toy_localities())

    with pytest.raises(ValueError) as error:
        boundaries.check_against_list(selected, path)

    message = str(error.value)
    assert f"Selected but not listed: ['{CENTROID_IN}']" in message
    assert "Listed but not selected: ['NOWHERE']" in message


def test_rebuild_applies_the_rule_and_caches_the_result(source_gdb, localities_csv):
    suburbs = boundaries.load_suburbs(
        source_gdb, force_rebuild=True, localities_path=localities_csv
    )

    assert sorted(suburbs[NAME]) == MELBOURNE
    assert suburbs.crs.to_epsg() == 4326
    cached = gpd.read_file(source_gdb / boundaries.SUBURBS_FILENAME)
    assert sorted(cached[NAME]) == MELBOURNE


def test_rebuild_fails_when_the_rule_and_the_list_disagree(source_gdb, tmp_path):
    path = write_locality_list(tmp_path / "other.csv", [INSIDE])

    with pytest.raises(ValueError, match=CENTROID_IN):
        boundaries.load_suburbs(source_gdb, force_rebuild=True, localities_path=path)
    assert not (source_gdb / boundaries.SUBURBS_FILENAME).exists()


def test_a_cache_built_under_the_old_rule_is_trimmed(tmp_path):
    toy_localities().to_file(tmp_path / boundaries.SUBURBS_FILENAME, driver="GeoJSON")

    suburbs = boundaries.load_suburbs(tmp_path)

    assert sorted(suburbs[NAME]) == MELBOURNE


def test_publish_rebuild_checks_the_list_even_from_the_cache(tmp_path):
    toy_localities().to_file(tmp_path / boundaries.SUBURBS_FILENAME, driver="GeoJSON")
    path = write_locality_list(tmp_path / "localities.csv", [*MELBOURNE, OUTSIDE])

    with pytest.raises(ValueError, match=OUTSIDE):
        progress.build_publish_suburbs(tmp_path, localities_path=path)


def test_publish_rebuild_writes_the_listed_polygons(tmp_path, localities_csv):
    toy_localities().to_file(tmp_path / boundaries.SUBURBS_FILENAME, driver="GeoJSON")
    tracked = tmp_path / "tracked" / "suburbs_publish.geojson"

    suburbs = progress.load_publish_suburbs(
        tracked, data_dir=tmp_path, localities_path=localities_csv
    )

    assert sorted(suburbs[NAME]) == MELBOURNE
    assert sorted(gpd.read_file(tracked)[NAME]) == MELBOURNE


def neighbours_with_a_curved_shared_edge() -> gpd.GeoDataFrame:
    """Two localities, 1 km either side of a curved boundary they share.

    The eastern ring starts part-way along the shared edge. Simplifying each
    polygon on its own then keeps different points of the curve in each, and
    they overlap and gap along it by thousands of square metres.
    """
    ys = np.linspace(0, 2000, 81)
    edge = list(zip(60 * np.sin(ys / 2000 * 3 * np.pi), ys, strict=True))
    west = [(-1000, 0), *edge, (-1000, 2000)]
    east = [(1000, 2000), *reversed(edge), (1000, 0)]
    east = east[55:] + east[:55]
    polygons = [
        Polygon([(lon, lat) for lat, lon in from_metres(*ring)])
        for ring in (west, east)
    ]
    return gpd.GeoDataFrame(
        {NAME: ["WESTSIDE", "EASTSIDE"]}, geometry=polygons, crs="EPSG:4326"
    )


def test_publish_rebuild_keeps_shared_boundaries_shared(tmp_path):
    neighbours = neighbours_with_a_curved_shared_edge()
    neighbours.to_file(tmp_path / boundaries.SUBURBS_FILENAME, driver="GeoJSON")
    path = write_locality_list(tmp_path / "localities.csv", list(neighbours[NAME]))

    simplified = progress.build_publish_suburbs(tmp_path, localities_path=path)

    original = neighbours.to_crs(boundaries.PROJECTED_CRS).geometry.to_numpy()
    west, east = simplified.to_crs(boundaries.PROJECTED_CRS).geometry.to_numpy()
    assert shapely.get_num_coordinates(west) < shapely.get_num_coordinates(original[0])
    assert west.intersection(east).area < 1.0
    assert shapely.union_all(original).area - west.union(east).area < 1.0
