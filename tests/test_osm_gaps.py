"""Possible OSM corrections from runs, on a toy area laid out in metres.

Nothing here reaches OpenStreetMap: the mapped ways come from a fake fetch
that records what it was asked for, and the graph is built in code.

The area is a 1000 m by 600 m ring of streets. Inside it, each run follows
a different kind of gap:

* y = 150, x 100-450: nothing mapped (two runs);
* y = 150, x 600-950: a footway mapped with area=yes, excluded by tags;
* y = 450, x 600-900: a footway OSM has but the graph lacks;
* y = 450, x 200-450: a footway the graph has, but cut off from the ring.
"""

import csv
import json
import re
import subprocess
import sys
from datetime import timedelta

import folium
import geopandas as gpd
import osmnx as ox
import pandas as pd
import pytest
import shapely
from builders import (
    METRIC_ORIGIN_LATLON,
    from_metres,
    metre_boxes,
    metre_graph,
    route_lines,
    utc,
)
from osmnx._errors import InsufficientResponseError
from shapely.geometry import LineString, Polygon

from melbourne_run import main as cli
from melbourne_run import map_matching, osm_gaps, paths, run_store, street_graph
from melbourne_run.map_matching import Stretch
from melbourne_run.osm_gaps import FilterClause, GapClass
from melbourne_run.past_route_plotter import TILES_REFERRER_POLICY

RING_NODES = {
    1: (0, 0),
    2: (500, 0),
    3: (1000, 0),
    4: (1000, 600),
    5: (500, 600),
    6: (0, 600),
    21: (200, 450),
    22: (450, 450),
}
RING_WAYS = {101: [1, 2, 3], 102: [3, 4], 103: [4, 5, 6], 104: [6, 1], 201: [21, 22]}

OSM_WAYS = {
    101: ({"highway": "residential", "name": "South Street"}, [(0, 0), (1000, 0)]),
    103: ({"highway": "residential"}, [(1000, 600), (0, 600)]),
    201: ({"highway": "footway"}, [(200, 450), (450, 450)]),
    301: (
        {"highway": "footway", "area": "yes", "surface": "paving_stones"},
        [(600, 150), (950, 150)],
    ),
    401: ({"highway": "footway", "surface": "gravel"}, [(600, 450), (900, 450)]),
    # A freeway beside the footway, 15 m away: near the run, but never nearest.
    501: ({"highway": "motorway"}, [(600, 165), (950, 165)]),
}

RUN_PATHS = [
    [(100, 150), (450, 150)],
    [(100, 160), (300, 145), (450, 158)],
    [(600, 155), (950, 148)],
    [(600, 450), (900, 455)],
    [(200, 452), (450, 447)],
    [(0, 5), (1000, 5)],  # along the street: no gap
    [(3000, 0), (3000, 600)],  # outside the area
]


def latlon_line(xy):
    return LineString([(lon, lat) for lat, lon in from_metres(*xy)])


def osm_features(ways=OSM_WAYS) -> gpd.GeoDataFrame:
    """Ways as osmnx returns them, plus a tagged node that must be ignored."""
    rows = [
        {"element": "way", "id": way_id, **tags} for way_id, (tags, _) in ways.items()
    ]
    # A closed way is an area, which osmnx returns as a polygon.
    geometries = [
        Polygon(latlon_line(xy).coords) if xy[0] == xy[-1] else latlon_line(xy)
        for _, xy in ways.values()
    ]
    rows.append({"element": "node", "id": 9, "highway": "crossing"})
    geometries.append(latlon_line([(500, 0), (500, 0)]).centroid)
    frame = pd.DataFrame(rows).set_index(["element", "id"])
    return gpd.GeoDataFrame(frame, geometry=geometries, crs="EPSG:4326")


class FakeFetch:
    def __init__(self, ways=OSM_WAYS):
        self.ways = ways
        self.areas = []

    def __call__(self, area):
        self.areas.append(area)
        return osm_features(self.ways)


def make_runs(paths_xy=RUN_PATHS) -> list[run_store.Run]:
    start = utc(2026, 9, 1, 8)
    return [
        run_store.Run(
            run_store.run_id_for(start + timedelta(days=i)),
            start + timedelta(days=i),
            coords=from_metres(*xy),
        )
        for i, xy in enumerate(paths_xy)
    ]


AREA = metre_boxes(TOYVILLE=(-100, -100, 1100, 700)).geometry.iloc[0]
FETCH_AREA = metre_boxes(TOYVILLE=(-175, -175, 1175, 775)).geometry.iloc[0]


@pytest.fixture
def graph():
    return metre_graph(RING_NODES, RING_WAYS)


@pytest.fixture
def report(graph):
    fetch = FakeFetch()
    result = osm_gaps.find_gaps(make_runs(), graph, AREA, FETCH_AREA, fetch)
    result.fetch = fetch
    return result


def by_class(report) -> dict[GapClass, osm_gaps.Candidate]:
    found = {c.gap_class: c for c in report.candidates}
    assert len(found) == len(report.candidates), "one place per class here"
    return found


# --- The way filters ---------------------------------------------------------


def test_the_graphs_way_filters_parse():
    filters = osm_gaps.way_filters()

    assert len(filters) == len(street_graph.WAY_FILTERS)
    # The first is osmnx's own walk filter.
    assert filters[0].clauses[0] == FilterClause("highway")
    assert FilterClause("foot", "!~", "no") in filters[0].clauses


def test_a_filter_osmnx_would_not_write_is_refused():
    with pytest.raises(ValueError, match="Not a filter"):
        osm_gaps.parse_filter('["highway"]["foot"="no"]')


@pytest.mark.parametrize(
    ("clause", "tags", "admitted"),
    [
        (FilterClause("highway"), {"highway": "path"}, True),
        (FilterClause("highway"), {"leisure": "track"}, False),
        (FilterClause("foot", "!~", "no"), {}, True),
        (FilterClause("foot", "!~", "no"), {"foot": "no"}, False),
        # Overpass matches anywhere in the value, unanchored.
        (FilterClause("highway", "!~", "motor"), {"highway": "motorway_link"}, False),
        (FilterClause("surface", "~", "grav"), {"surface": "gravel"}, True),
        (FilterClause("surface", "~", "grav"), {}, False),
        (FilterClause("highway", "~", "^cycleway$"), {"highway": "cycleway"}, True),
        (FilterClause("highway", "~", "^cycleway$"), {"highway": "x-cycleway"}, False),
    ],
)
def test_filter_clause(clause, tags, admitted):
    assert clause.admits(tags) is admitted


@pytest.mark.parametrize(
    ("tags", "reasons"),
    [
        ({"highway": "footway"}, []),
        ({"highway": "residential", "foot": "yes"}, []),
        # Shared paths are in unless their tags keep walkers off them.
        ({"highway": "cycleway", "foot": "designated"}, []),
        ({"highway": "cycleway", "foot": "yes"}, []),
        ({"highway": "cycleway"}, []),
        ({"highway": "cycleway", "foot": "no"}, ["foot=no"]),
        ({"highway": "cycleway", "foot": "use_sidepath"}, ["foot=use_sidepath"]),
        ({"highway": "cycleway", "foot": "private"}, ["foot=private"]),
        (
            {"highway": "cycleway", "foot": "designated", "access": "private"},
            ["access=private"],
        ),
        ({"highway": "cycleway", "area": "yes"}, ["area=yes"]),
        # So are pedestrian plazas, and no other area.
        ({"highway": "pedestrian", "area": "yes"}, []),
        ({"highway": "pedestrian", "area": "yes", "foot": "yes"}, []),
        ({"highway": "pedestrian", "area": "yes", "foot": "no"}, ["foot=no"]),
        (
            {"highway": "pedestrian", "area": "yes", "access": "private"},
            ["access=private"],
        ),
        ({"highway": "footway", "area": "yes"}, ["area=yes"]),
        ({"highway": "service", "area": "yes"}, ["area=yes"]),
        # Everything else osmnx's walk filter excludes stays excluded.
        ({"highway": "motorway"}, ["highway=motorway"]),
        ({"highway": "footway", "access": "private"}, ["access=private"]),
        ({"highway": "footway", "foot": "no"}, ["foot=no"]),
        ({"highway": "service", "service": "private"}, ["service=private"]),
        ({"highway": "residential", "sidewalk": "separate"}, ["sidewalk=separate"]),
        ({"highway": "construction"}, ["highway=construction"]),
        ({"leisure": "track"}, ["no highway tag"]),
    ],
)
def test_excluded_by_follows_the_graphs_filters(tags, reasons):
    assert osm_gaps.excluded_by(tags, osm_gaps.way_filters()) == reasons


def test_excluded_by_osmnx_alone_drops_every_cycleway():
    walk_only = osm_gaps.way_filters([street_graph.OSMNX_WALK_FILTER])
    tags = {"highway": "cycleway", "foot": "designated"}

    assert osm_gaps.excluded_by(tags, walk_only) == ["highway=cycleway"]


@pytest.mark.parametrize(
    ("tags", "fragment"),
    [
        ({"highway": "cycleway", "foot": "no"}, "signs on the ground"),
        ({"leisure": "track"}, "no highway=* tag"),
        ({"highway": "footway", "area": "yes"}, "highway=pedestrian plazas"),
        ({"highway": "residential", "sidewalk": "separate"}, "separate ways"),
        ({"highway": "construction"}, "open on the ground"),
        ({"highway": "footway", "access": "private"}, "signs on the ground"),
    ],
)
def test_exclusion_hint(tags, fragment):
    reasons = osm_gaps.excluded_by(tags, osm_gaps.way_filters())

    assert fragment in osm_gaps.exclusion_hint(tags, reasons)


@pytest.mark.parametrize(
    ("tags", "strict"),
    [
        ({"highway": "footway", "area": "yes"}, True),
        ({"highway": "service", "area": "yes"}, True),
        # Walkers are kept off, so OSM may be what is wrong.
        ({"highway": "cycleway", "foot": "no"}, False),
        ({"highway": "footway", "area": "yes", "access": "private"}, False),
        ({"highway": "footway", "access": "private"}, False),
        ({"highway": "residential", "sidewalk": "separate"}, False),
        ({"leisure": "track"}, False),
    ],
)
def test_filter_is_strict(tags, strict):
    reasons = osm_gaps.excluded_by(tags, osm_gaps.way_filters())

    assert osm_gaps.filter_is_strict(tags, reasons) is strict


def test_a_walkable_way_is_not_strictly_excluded():
    assert not osm_gaps.filter_is_strict({"highway": "footway"}, [])


# --- Merging -----------------------------------------------------------------


def stretch(run_id, *xy):
    line = LineString(
        gpd.GeoSeries([latlon_line(xy)], crs="EPSG:4326")
        .to_crs(osm_gaps.PROJECTED_CRS)
        .iloc[0]
        .coords
    )
    return Stretch(run_id, line, max_offset_m=100.0)


def test_traces_of_one_path_from_two_runs_merge():
    a = stretch("a", (0, 0), (300, 0))
    b = stretch("b", (50, 12), (400, -8))

    (candidate,) = osm_gaps.merge_stretches([a, b])

    assert candidate.run_ids == ["a", "b"]
    assert candidate.total_m == pytest.approx(a.length_m + b.length_m)
    assert candidate.longest is b


def test_one_run_passing_twice_counts_once():
    (candidate,) = osm_gaps.merge_stretches(
        [stretch("a", (0, 0), (300, 0)), stretch("a", (300, 5), (0, 5))]
    )

    assert candidate.run_count == 1
    assert len(candidate.stretches) == 2


def test_parallel_paths_further_apart_stay_separate():
    first, second = osm_gaps.merge_stretches(
        [stretch("a", (0, 0), (300, 0)), stretch("b", (0, 60), (300, 60))]
    )

    assert first.run_ids == ["a"]
    assert second.run_ids == ["b"]


def test_a_path_that_only_touches_another_stays_separate():
    # A long path, and a short one that leaves it at a right angle.
    first, second = osm_gaps.merge_stretches(
        [stretch("a", (0, 0), (300, 0)), stretch("b", (150, 10), (150, 200))]
    )

    assert {c.run_ids[0] for c in (first, second)} == {"a", "b"}


def test_merging_nothing():
    assert osm_gaps.merge_stretches([]) == []


def test_a_routable_way_can_never_explain_a_stretch():
    # Stretches stay further than OFF_NETWORK_M from every routable edge.
    assert osm_gaps.WAY_MATCH_M < map_matching.OFF_NETWORK_M


# --- Classification ----------------------------------------------------------


def test_every_kind_of_gap_is_found_and_ranked(report):
    ranked = [(c.rank, c.gap_class, c.run_count) for c in report.candidates]

    assert ranked == [
        (1, GapClass.NO_WAY, 2),
        (2, GapClass.EXCLUDED, 1),
        (3, GapClass.NOT_IN_GRAPH, 1),
        (4, GapClass.DISCONNECTED, 1),
    ]


def test_which_places_are_worth_checking_in_osm(report):
    worth = {c.gap_class: c.worth_checking for c in report.candidates}

    assert worth == {
        GapClass.NO_WAY: True,
        # A footway mapped as an area: osmnx's filter, not OSM.
        GapClass.EXCLUDED: False,
        # Cut off with no walkable way at its nodes: a real gap.
        GapClass.DISCONNECTED: True,
        # OSM already has it; the cache is old.
        GapClass.NOT_IN_GRAPH: False,
    }


def test_no_way(report):
    candidate = by_class(report)[GapClass.NO_WAY]

    assert candidate.ways == []
    assert candidate.explained_share == 0
    assert candidate.evidence().startswith("No mapped way (highway=*")


def test_excluded_names_the_way_and_its_tags(report):
    candidate = by_class(report)[GapClass.EXCLUDED]

    (evidence,) = candidate.ways
    assert evidence.way.id == 301
    assert evidence.excluded_by == ["area=yes"]
    assert evidence.way.tags["surface"] == "paving_stones"
    assert candidate.explained_share == pytest.approx(1, abs=0.05)
    assert "way 301 (highway=footway, area=yes)" in candidate.evidence()
    assert "excluded by area=yes" in candidate.evidence()


def test_disconnected_names_the_piece_and_the_gap(report):
    candidate = by_class(report)[GapClass.DISCONNECTED]

    (evidence,) = candidate.ways
    assert evidence.way.id == 201
    assert evidence.component_nodes == 2
    # Its nodes are 150 m below the north street.
    assert evidence.gap_to_routable_m == pytest.approx(150, abs=1)
    assert "separate piece of 2 node(s)" in candidate.evidence()


def test_a_piece_joined_through_an_excluded_way_says_so(graph):
    # A footway area from the cut-off footway's east end up to the north street.
    ways = OSM_WAYS | {
        302: ({"highway": "footway", "area": "yes"}, [(450, 450), (500, 600)])
    }

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[4]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    (evidence,) = candidate.ways
    assert evidence.way.id == 201
    assert [way.id for way in evidence.joined_via] == [302]
    assert "it is joined to way 302 (highway=footway, area=yes)" in candidate.evidence()
    assert "probably reaches the rest through it" in candidate.evidence()
    assert not candidate.worth_checking


def test_a_piece_joined_through_a_private_way_is_still_worth_checking(graph):
    ways = OSM_WAYS | {
        302: ({"highway": "service", "access": "private"}, [(450, 450), (500, 600)])
    }

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[4]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    assert candidate.ways[0].joined_via == []
    assert candidate.worth_checking


def test_a_piece_with_no_excluded_way_at_its_nodes_is_a_real_gap(report):
    (evidence,) = by_class(report)[GapClass.DISCONNECTED].ways

    assert evidence.joined_via == []
    assert "joined to" not in evidence.describe()
    assert "junction or a connecting path is missing" in evidence.hint()


def test_the_evidence_names_the_ways_most_of_it_is_on(graph):
    # Five consecutive pieces of the footway area, one per 70 m.
    pieces = {
        310 + i: (OSM_WAYS[301][0], [(600 + 70 * i, 150), (670 + 70 * i, 150)])
        for i in range(5)
    }

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[2]]), graph, AREA, FETCH_AREA, FakeFetch(pieces)
    )

    (candidate,) = result.candidates
    assert len(candidate.ways) == 5
    assert sum(e.explained_m for e in candidate.ways) == pytest.approx(350, abs=1)
    assert candidate.evidence().count("excluded by area=yes") == 3
    assert "; and 2 more way(s). " in candidate.evidence()
    # Three ways with the same tags give their hint once.
    assert candidate.evidence().count("highway=pedestrian plazas") == 1


def test_not_in_graph(report):
    (evidence,) = by_class(report)[GapClass.NOT_IN_GRAPH].ways

    assert evidence.way.id == 401
    assert "rebuild" in evidence.hint()


@pytest.mark.parametrize("foot", ["designated", "yes", None])
def test_a_shared_path_is_one_the_graph_should_have(graph, foot):
    tags = {"highway": "cycleway", "bicycle": "designated"}
    if foot:
        tags["foot"] = foot
    ways = {301: (tags, OSM_WAYS[301][1])}

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[2]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    assert candidate.gap_class is GapClass.NOT_IN_GRAPH
    assert not candidate.worth_checking


def test_a_cycleway_closed_to_walkers_is_worth_checking(graph):
    ways = {301: ({"highway": "cycleway", "foot": "no"}, OSM_WAYS[301][1])}

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[2]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    assert candidate.gap_class is GapClass.EXCLUDED
    assert candidate.ways[0].excluded_by == ["foot=no"]
    assert "signs on the ground" in candidate.evidence()
    assert candidate.worth_checking


# A plaza the graph has, by its outline, joined to the ring's east corner.
PLAZA_NODES = {31: (600, 250), 32: (900, 250), 33: (900, 400), 34: (600, 400)}
PLAZA_XY = [PLAZA_NODES[n] for n in (31, 32, 33, 34, 31)]
PLAZA_TAGS = {"highway": "pedestrian", "area": "yes"}


@pytest.fixture
def plaza_graph():
    return metre_graph(
        RING_NODES | PLAZA_NODES,
        RING_WAYS | {601: [31, 32, 33, 34, 31], 602: [32, 3]},
    )


def test_a_run_across_a_routable_plaza_is_on_the_network(plaza_graph):
    ways = OSM_WAYS | {601: (PLAZA_TAGS, PLAZA_XY)}
    # Across the middle, 75 m from the outline either side.
    across = [(610, 325), (890, 325)]

    result = osm_gaps.find_gaps(
        make_runs([across]), plaza_graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    assert result.candidates == []
    assert result.across_areas == 1
    assert "1 more cross(es) the middle of a plaza" in osm_gaps.summary(result)


def test_a_plaza_the_graph_lacks_is_not_in_graph(graph):
    ways = OSM_WAYS | {601: (PLAZA_TAGS, PLAZA_XY)}

    result = osm_gaps.find_gaps(
        make_runs([[(610, 325), (890, 325)]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    assert candidate.gap_class is GapClass.NOT_IN_GRAPH
    assert candidate.ways[0].way.id == 601
    assert result.across_areas == 0


def test_a_routable_path_mapped_further_than_the_graph_is_not_in_graph():
    # The graph has the path only as far as (700, 300); OSM has it go on east.
    graph = metre_graph(RING_NODES | {36: (700, 300)}, RING_WAYS | {603: [2, 36]})
    ways = OSM_WAYS | {
        603: ({"highway": "footway"}, [(500, 0), (700, 300), (950, 300)])
    }

    result = osm_gaps.find_gaps(
        make_runs([[(720, 300), (950, 300)]]), graph, AREA, FETCH_AREA, FakeFetch(ways)
    )

    (candidate,) = result.candidates
    assert candidate.gap_class is GapClass.NOT_IN_GRAPH
    assert candidate.ways[0].way.id == 603
    assert result.across_areas == 0


def test_routable_streets_are_never_evidence(report):
    ways = {e.way.id for c in report.candidates for e in c.ways}

    assert ways.isdisjoint({101, 103})


def test_osm_is_asked_once_for_the_graph_area_not_the_runs(report):
    assert report.fetch.areas == [FETCH_AREA]


def test_osm_is_not_asked_when_nothing_leaves_the_network(graph):
    fetch = FakeFetch()

    result = osm_gaps.find_gaps(
        make_runs(RUN_PATHS[5:]), graph, AREA, FETCH_AREA, fetch
    )

    assert result.candidates == []
    assert fetch.areas == []


def test_a_way_explaining_too_little_is_no_way(graph):
    # The footway area only covers the first 100 m of the 350 m stretch.
    short = {301: (OSM_WAYS[301][0], [(600, 150), (700, 150)])}

    result = osm_gaps.find_gaps(
        make_runs([RUN_PATHS[2]]), graph, AREA, FETCH_AREA, FakeFetch(short)
    )

    (candidate,) = result.candidates
    assert candidate.gap_class is GapClass.NO_WAY
    assert candidate.explained_share == pytest.approx(100 / 350, abs=0.08)


def test_the_report_counts_what_was_checked(report):
    assert report.runs_checked == 6
    assert report.total_km == pytest.approx(3.2, abs=0.01)
    # Everything but the 600 m run outside the area.
    assert report.checked_km == pytest.approx(2.6, abs=0.01)
    assert report.osm_way_count == len(OSM_WAYS)
    # The freeway beside the footway is near the run but never nearest to it.
    assert report.exclusion_counts() == {"area=yes": 1}
    assert report.counts() == dict.fromkeys(GapClass, 1)


def test_summary(report):
    text = osm_gaps.summary(report)

    assert "4 place(s) where runs leave the network" in text
    assert "2 of them worth checking in OSM" in text
    assert "  Excluded by tags: 1" in text
    assert "  area=yes: 1" in text
    assert f"checked against {len(OSM_WAYS)} mapped OSM way(s)" in text


# --- Output ------------------------------------------------------------------

LAT, LON = METRIC_ORIGIN_LATLON


def test_links_point_at_the_place(report):
    candidate = by_class(report)[GapClass.NO_WAY]
    lat, lon = candidate.latlon

    assert lat == pytest.approx(LAT, abs=0.01)
    assert lon == pytest.approx(LON, abs=0.01)
    assert candidate.view_url == (
        f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=18/{lat}/{lon}"
    )
    assert candidate.edit_url == (
        f"https://www.openstreetmap.org/edit?editor=id#map=19/{lat}/{lon}"
    )


def test_geojson(report, tmp_path):
    path = osm_gaps.write_geojson(report, tmp_path / "gaps.geojson")

    collection = json.loads(path.read_text())
    assert [f["properties"]["rank"] for f in collection["features"]] == [1, 2, 3, 4]
    first, excluded = collection["features"][:2]
    assert first["geometry"]["type"] == "MultiLineString"
    assert len(first["geometry"]["coordinates"]) == 2  # one line per run
    lon, lat = first["geometry"]["coordinates"][0][0]
    assert (lat, lon) == pytest.approx(METRIC_ORIGIN_LATLON, abs=0.01)
    assert first["properties"]["runs"] == 2
    assert first["properties"]["worth_checking"] is True
    assert first["properties"]["class"] == "no-osm-way"
    (way,) = excluded["properties"]["ways"]
    assert way["id"] == 301
    assert way["url"] == "https://www.openstreetmap.org/way/301"
    assert way["edit_url"] == "https://www.openstreetmap.org/edit?editor=id&way=301"
    assert way["tags"]["surface"] == "paving_stones"
    assert way["excluded_by"] == ["area=yes"]


def test_csv(report, tmp_path):
    path = osm_gaps.write_csv(report, tmp_path / "gaps.csv")

    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert list(rows[0]) == osm_gaps.CSV_COLUMNS
    assert [row["class"] for row in rows] == [
        "no-osm-way",
        "excluded-by-tags",
        "not-in-graph",
        "disconnected",
    ]
    assert rows[1]["way_ids"] == "301"
    assert [row["worth_checking"] for row in rows] == ["True", "False", "False", "True"]
    assert rows[0]["runs"] == "2"
    assert rows[0]["osm_edit"].startswith("https://www.openstreetmap.org/edit")


def test_map(report, tmp_path):
    runs = make_runs()
    route_map = osm_gaps.build_map(report, runs)

    lines = route_lines(route_map)
    # Every run, then per stretch a casing and the line, then the ways.
    assert len(lines) == len(runs) + 2 * 5 + 3

    path = osm_gaps.write_map(report, runs, tmp_path / "gaps.html")
    page = path.read_text()
    assert "<title>Possible OpenStreetMap corrections</title>" in page
    assert '<html lang="en">' in page
    assert "#1 No OSM way" in page
    assert "Worth checking in OSM" in page
    assert "Probably not an OSM error" in page
    assert "https://www.openstreetmap.org/way/301" in page
    assert "edit?editor=id#map=19/" in page
    assert re.search(r"No OSM way \(1\)", page)


def test_the_map_has_only_the_osm_basemap(report):
    route_map = osm_gaps.build_map(report, make_runs())

    (basemap,) = [
        child
        for child in route_map._children.values()
        if isinstance(child, folium.TileLayer)
    ]
    assert basemap.tiles == "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    # OSM refuses tile requests without a Referer.
    assert basemap.options["referrerPolicy"] == TILES_REFERRER_POLICY
    # The only base layer, so the layer control lists only overlays.
    assert basemap.control is False


def test_the_query_outline_is_small_and_covers_the_area():
    # A 2 km square with a saw-tooth edge of 400 teeth, 5 m deep.
    teeth = [(x * 5, 2000 + (x % 2) * 5) for x in range(401)]
    jagged = Polygon(
        [(lon, lat) for lat, lon in from_metres((0, 0), (2000, 0), *teeth[::-1])]
    )

    outline = osm_gaps.query_polygon(jagged)

    assert outline.contains(jagged)
    assert shapely.get_num_coordinates(outline) < 50


def test_the_real_fetch_queries_the_simplified_outline(monkeypatch):
    asked = []

    def features_from_polygon(polygon, tags):
        asked.append((polygon, tags))
        return osm_features()

    monkeypatch.setattr(ox, "features_from_polygon", features_from_polygon)

    ways = osm_gaps.fetch_osm_ways(AREA)

    ((polygon, tags),) = asked
    assert polygon.contains(AREA)
    assert tags == osm_gaps.OSM_TAGS
    assert len(ways) == len(OSM_WAYS) + 1


def test_a_fetch_with_no_ways_stops_rather_than_reporting_none_mapped(monkeypatch):
    def features_from_polygon(polygon, tags):
        raise InsufficientResponseError("No matching features.")

    monkeypatch.setattr(ox, "features_from_polygon", features_from_polygon)

    with pytest.raises(RuntimeError, match="Overpass request failed"):
        osm_gaps.fetch_osm_ways(AREA)


def test_outputs_stay_under_the_ignored_data_dir():
    assert osm_gaps.DEFAULT_OUTPUT_DIR.is_relative_to(paths.DATA_DIR)
    csv_path = paths.DATA_DIR / "osm_gaps" / "osm_gaps.csv"
    checked = subprocess.run(
        ["git", "check-ignore", "--no-index", "--quiet", str(csv_path)],
        cwd=paths.REPO_ROOT,
        check=False,
    )
    assert checked.returncode == 0


# --- The whole command -------------------------------------------------------


@pytest.fixture
def data_dir(graph, tmp_path):
    """A data dir with the toy suburb and its graph already cached."""
    metre_boxes(TOYVILLE=(-100, -100, 1100, 700)).to_file(
        tmp_path / "suburbs.geojson", driver="GeoJSON"
    )
    graph.graph["suburb_set"] = '["TOYVILLE"]'
    graph.graph["way_filters"] = json.dumps(list(street_graph.WAY_FILTERS))
    ox.save_graphml(graph, tmp_path / street_graph.GRAPHML_FILENAME)
    return tmp_path


@pytest.fixture
def store(tmp_path):
    return run_store.save(make_runs(), tmp_path / "store.json")


@pytest.fixture
def fake_fetch(monkeypatch):
    fetch = FakeFetch()
    monkeypatch.setattr(osm_gaps, "fetch_osm_ways", fetch)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the test tried to fetch from OpenStreetMap")

    monkeypatch.setattr(ox, "graph_from_polygon", refuse)
    monkeypatch.setattr(ox, "features_from_polygon", refuse)
    return fetch


def test_main_writes_three_files_under_the_data_dir(data_dir, store, fake_fetch):
    report, written = osm_gaps.main(["Toyville"], data_dir=data_dir, store=store)

    assert [p.name for p in written] == [
        "osm_gaps.geojson",
        "osm_gaps.csv",
        "osm_gaps.html",
    ]
    assert all(p.parent == data_dir / "osm_gaps" and p.is_file() for p in written)
    assert len(report.candidates) == 4
    (area,) = fake_fetch.areas
    assert isinstance(area, Polygon)
    assert area.equals(street_graph.fetch_polygon(["TOYVILLE"], data_dir))


def test_the_cli_command(monkeypatch, data_dir, store, fake_fetch, tmp_path, capsys):
    output = tmp_path / "review"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "melbourne-run",
            "osm-gaps",
            "--suburbs",
            "Toyville",
            "--data-dir",
            str(data_dir),
            "--store",
            str(store),
            "--output",
            str(output),
        ],
    )

    assert cli.main() == 0

    out = capsys.readouterr().out
    assert "4 place(s) where runs leave the network" in out
    assert str(output / "osm_gaps.html") in out
    assert "nothing was sent to OSM" in out
    assert (output / "osm_gaps.csv").is_file()
