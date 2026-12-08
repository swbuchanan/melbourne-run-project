"""The route planner, on a toy street graph laid out in metres.

The streets, in metres east and north of ``builders.METRIC_ORIGIN_LATLON``,
where routes start (node 0)::

        6 (-200, 700) ------------------------------------ 5 (2000, 700)
                                                           |
                       7 (500, 40)                         |
                       |                                   |
    0 (0, 0) --------- 1 (500, 0) -- 2 -- 3 (1500, 0) ---- 4 (2000, 0)

The suburbs are boxes: HOME around the start; SHALLOW north of the street,
entered only 30 m by the spur 0-7; NEAR across the street from x = 720; a
60 m wide NARROW strip across it at x = 1450; VISITED around node 4; FAR to
the north, only 400 m from the start as the crow flies but crossed only by
the long street 5-6, with no intersection inside it; and OUTSIDE, which no
street reaches. Nothing here reads ``data/`` or reaches OpenStreetMap.
"""

import json
import math
import subprocess
import sys

import gpxpy
import networkx as nx
import numpy as np
import pytest
from builders import from_metres, metre_boxes, metric_km, to_metric, utc
from shapely.geometry import LineString, Point

from melbourne_run import boundaries, main, paths, planner, progress, run_store
from melbourne_run import street_graph as street_graph_module

POINTS = {
    0: (0, 0),
    1: (500, 0),
    2: (1000, 0),
    3: (1500, 0),
    4: (2000, 0),
    5: (2000, 700),
    6: (-200, 700),
    7: (500, 40),
}
STREETS = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (1, 7)]

SUBURBS = metre_boxes(
    HOME=(-300, -300, 300, 300),
    SHALLOW=(320, 10, 680, 300),
    NEAR=(720, -300, 1300, 300),
    NARROW=(1450, -200, 1510, 200),
    VISITED=(1700, -300, 2300, 300),
    FAR=(0, 400, 640, 1000),
    OUTSIDE=(5000, 5000, 5600, 5600),
)
VISITED = {"HOME", "VISITED"}
(HOME,) = from_metres((0, 0))
DEPTH = planner.ENTRY_DEPTH_M

# Along the street from node 0 to 50 m inside each suburb; NARROW is 60 m
# wide, so its target is half its greatest depth, 15 m, inside.
NEAR_M = 770
NARROW_M = 1465
FAR_M = 2000 + 700 + (2000 - 590)

# Buffering approximates the corners of the inner area, and coordinates
# round-trip through lat/lon; a few millimetres either way is nothing.
TOLERANCE_M = 0.01


def toy_graph(geometry: dict | None = None) -> nx.MultiDiGraph:
    """The streets above, each both ways, as osmnx builds a walk network.

    ``geometry`` maps a directed edge (u, v) to the line stored on it, as
    points in metres; other edges have none, as straight osmnx edges do.
    """
    geometry = geometry or {}
    latlon = dict(zip(POINTS, from_metres(*POINTS.values()), strict=True))
    graph = nx.MultiDiGraph(crs="epsg:4326")
    for node, (lat, lon) in latlon.items():
        graph.add_node(node, y=lat, x=lon, street_count=1)
    for a, b in STREETS:
        for u, v in ((a, b), (b, a)):
            attrs = {"highway": "footway"}
            if (u, v) in geometry:
                line = from_metres(*geometry[(u, v)])
                attrs["geometry"] = LineString([(lon, lat) for lat, lon in line])
            graph.add_edge(u, v, **attrs)
    return graph


def plan_toy(graph=None, **kwargs) -> planner.Plan:
    return planner.plan(
        graph if graph is not None else toy_graph(),
        SUBURBS,
        VISITED,
        home=kwargs.pop("home", HOME),
        **kwargs,
    )


def metres_of(result: planner.Plan) -> dict[str, float]:
    return {reach.suburb: reach.metres for reach in result.ranked}


def metric_point(latlon) -> Point:
    return Point(to_metric([latlon])[0])


def polygon_in_metres(name: str):
    suburbs = SUBURBS.to_crs(planner.METRIC_CRS)
    return suburbs.loc[suburbs[planner.NAME] == name].geometry.iloc[0]


# --- Ranking ---------------------------------------------------------------


def test_ranks_unvisited_suburbs_by_street_distance():
    result = plan_toy()

    # FAR is the nearest as the crow flies, but the furthest by street.
    assert [reach.suburb for reach in result.ranked] == ["NEAR", "NARROW", "FAR"]
    assert metres_of(result) == pytest.approx(
        {"NEAR": NEAR_M, "NARROW": NARROW_M, "FAR": FAR_M}, abs=TOLERANCE_M
    )
    assert result.ranked[0].out_and_back_m == pytest.approx(2 * NEAR_M)


def test_visited_suburbs_are_not_ranked():
    result = planner.plan(toy_graph(), SUBURBS, {"HOME", "NEAR"}, home=HOME)

    ranked = [reach.suburb for reach in result.ranked]
    assert "NEAR" not in ranked
    # VISITED is unvisited here, and node 4 is inside it.
    assert ranked[:2] == ["NARROW", "VISITED"]


def test_a_street_without_an_intersection_inside_reaches_the_suburb():
    far = plan_toy().reach("far")

    assert far.edge == (5, 6, 0)
    assert far.offset_m == pytest.approx(2000 - 590, abs=TOLERANCE_M)
    assert far.depth_m == DEPTH


def test_a_geometry_stored_the_wrong_way_round_gives_the_same_route():
    # The long street's line for 5 -> 6 is stored from 6 to 5.
    backwards = {(5, 6): [POINTS[6], (1000, 700), POINTS[5]]}

    result = plan_toy(toy_graph(backwards))

    assert metres_of(result)["FAR"] == pytest.approx(FAR_M, abs=TOLERANCE_M)


def test_routes_follow_the_shape_of_the_street():
    bend = (2100, 350)
    curved = {(4, 5): [POINTS[4], bend, POINTS[5]]}

    result = plan_toy(toy_graph(curved))
    route = result.route(result.reach("FAR"))

    around = 2 * math.hypot(100, 350)
    assert route.metres == pytest.approx(2000 + around + 1410, abs=TOLERANCE_M)
    assert metric_km(route.coords) * 1000 == pytest.approx(route.metres, abs=0.01)
    bend_point = metric_point(from_metres(bend)[0])
    assert min(metric_point(p).distance(bend_point) for p in route.coords) < 1e-3


def test_a_narrow_suburb_is_aimed_at_half_its_greatest_depth():
    narrow = plan_toy().reach("NARROW")

    assert narrow.depth_m == pytest.approx(15, abs=0.5)
    assert narrow.metres == pytest.approx(1450 + narrow.depth_m, abs=TOLERANCE_M)


def test_a_suburb_the_streets_go_into_but_not_deep_enough_is_unreachable():
    result = plan_toy()

    assert "SHALLOW" in result.unreachable
    assert result.reach("SHALLOW") is None


def test_a_suburb_no_street_goes_into_is_unreachable():
    result = plan_toy()

    assert result.reach("OUTSIDE") is None
    assert "OUTSIDE" in result.unreachable


def test_only_suburbs_within_the_radius_are_planned_for():
    result = plan_toy(radius_m=1000)

    # NEAR comes within 720 m of home, FAR 400 m and SHALLOW 320 m; NARROW
    # and OUTSIDE do not, and HOME and VISITED are visited.
    assert result.in_range == 3
    assert [reach.suburb for reach in result.ranked] == ["NEAR", "FAR"]
    assert result.unreachable == ["SHALLOW"]


def test_a_deeper_target_moves_the_reach_point_in():
    near = plan_toy(depth_m=100).reach("NEAR")

    assert near.metres == pytest.approx(720 + 100, abs=TOLERANCE_M)


def test_depth_must_be_positive():
    with pytest.raises(ValueError, match="depth_m"):
        plan_toy(depth_m=0)


def test_a_graph_without_streets_is_refused():
    graph = nx.MultiDiGraph(crs="epsg:4326")
    graph.add_node(0, y=HOME[0], x=HOME[1])

    with pytest.raises(ValueError, match="no streets"):
        planner.plan(graph, SUBURBS, VISITED, home=HOME)


# --- Start and radius --------------------------------------------------------


def test_routes_start_at_the_node_nearest_home():
    (beside,) = from_metres((0, -30))

    result = plan_toy(home=beside)

    assert result.start_offset_m == pytest.approx(30, abs=TOLERANCE_M)
    assert result.route(result.reach("NEAR")).coords[0] == pytest.approx(HOME)
    assert metres_of(result)["NEAR"] == pytest.approx(NEAR_M, abs=TOLERANCE_M)


def test_distances_are_proven_up_to_the_radius():
    result = plan_toy(radius_m=1500)

    assert [result.proven(reach) for reach in result.ranked] == [True, True, False]


def test_without_a_radius_every_distance_is_proven():
    result = plan_toy()

    assert all(result.proven(reach) for reach in result.ranked)


def test_the_start_offset_counts_against_the_radius():
    (beside,) = from_metres((0, -30))

    result = plan_toy(home=beside, radius_m=NEAR_M + 10)

    assert not result.proven(result.reach("NEAR"))


def test_suburbs_within_the_radius():
    assert planner.suburbs_within(SUBURBS, 350, HOME) == ["HOME", "SHALLOW"]
    assert planner.suburbs_within(SUBURBS, 400, HOME) == ["FAR", "HOME", "SHALLOW"]


def test_load_graph_fetches_every_suburb_within_the_radius(monkeypatch, tmp_path):
    calls = []

    def build_graph(suburbs, data_dir):
        calls.append((suburbs, data_dir))
        return toy_graph()

    monkeypatch.setattr(street_graph_module, "build_graph", build_graph)

    planner.load_graph(400, SUBURBS, data_dir=tmp_path, home=HOME)

    assert calls == [(["FAR", "HOME", "SHALLOW"], tmp_path)]


# --- Routes and the tracker's rule ---------------------------------------------


def test_a_route_ends_its_depth_inside_the_suburb():
    result = plan_toy()

    for reach in result.ranked:
        route = result.route(reach)
        end = metric_point(route.coords[-1])
        polygon = polygon_in_metres(reach.suburb)
        assert polygon.contains(end)
        assert polygon.exterior.distance(end) >= reach.depth_m - TOLERANCE_M
        assert metric_km(route.coords) * 1000 == pytest.approx(reach.metres, abs=0.01)


def test_every_route_counts_under_the_trackers_rule():
    result = plan_toy()

    for reach in result.ranked:
        route = result.route(reach)
        run = run_store.Run("route", utc(2026, 12, 8), route.coords)
        computed = progress.compute([run], SUBURBS)
        km_inside = computed.visits.set_index("suburb")["km"]

        assert reach.suburb in km_inside.index
        # Its last depth_m metres are all inside.
        assert km_inside[reach.suburb] * 1000 >= reach.depth_m - TOLERANCE_M
        assert computed.total_km * 1000 == pytest.approx(reach.metres, abs=0.01)


def test_suburbs_entered_on_the_way():
    result = plan_toy()
    routes = [result.route(result.reach(name)) for name in ("NEAR", "FAR")]

    entered = planner.suburbs_entered(routes, SUBURBS)

    assert entered == [
        ["HOME", "NEAR"],
        ["HOME", "NEAR", "NARROW", "VISITED", "FAR"],
    ]
    assert planner.suburbs_entered([], SUBURBS) == []


def test_out_and_back_returns_the_same_way():
    route = planner.Route("X", 10.0, [(1.0, 2.0), (3.0, 4.0), (5.0, 6.0)])

    assert route.out_and_back == [
        (1.0, 2.0),
        (3.0, 4.0),
        (5.0, 6.0),
        (3.0, 4.0),
        (1.0, 2.0),
    ]
    assert route.out_and_back_m == 20.0


# --- Route files -------------------------------------------------------------


@pytest.fixture
def near_route():
    result = plan_toy()
    return result.route(result.reach("NEAR"))


def test_gpx_holds_the_run_there_and_back(near_route, tmp_path):
    path = planner.write_gpx(near_route, tmp_path / "a" / "near.gpx", "Near and back")

    gpx = gpxpy.parse(path.read_text())
    (track,) = gpx.tracks
    (segment,) = track.segments
    points = [(p.latitude, p.longitude) for p in segment.points]
    assert track.name == "Near and back"
    np.testing.assert_allclose(points, near_route.out_and_back, atol=1e-6)
    assert points[0] == points[-1]


def test_geojson_holds_the_run_there_and_back(near_route, tmp_path):
    path = planner.write_geojson(near_route, tmp_path / "near.geojson", "Near and back")

    (feature,) = json.loads(path.read_text())["features"]
    assert feature["geometry"]["type"] == "LineString"
    coordinates = [(lat, lon) for lon, lat in feature["geometry"]["coordinates"]]
    np.testing.assert_allclose(coordinates, near_route.out_and_back, atol=1e-6)
    assert feature["properties"] == {
        "name": "Near and back",
        "suburb": "NEAR",
        "km_one_way": pytest.approx(NEAR_M / 1000, abs=1e-3),
        "km_out_and_back": pytest.approx(2 * NEAR_M / 1000, abs=1e-3),
    }


@pytest.mark.parametrize(
    ("suburb", "route_format", "expected"),
    [
        ("EAST MELBOURNE", "gpx", "east-melbourne.gpx"),
        (
            "BELLFIELD (GREATER MELBOURNE)",
            "geojson",
            "bellfield-greater-melbourne.geojson",
        ),
    ],
)
def test_route_filename(suburb, route_format, expected):
    assert planner.route_filename(suburb, route_format) == expected


def test_route_filename_refuses_an_unknown_format():
    with pytest.raises(ValueError, match="kml"):
        planner.route_filename("CARLTON", "kml")


def test_routes_are_written_under_data_by_default():
    # data/ is gitignored and never published: a route starts at home.
    path = planner.default_route_path("CARLTON", "gpx")

    assert path == paths.DATA_DIR / "routes" / "carlton.gpx"
    assert path.is_relative_to(paths.DATA_DIR)


# --- melbourne-run plan --------------------------------------------------------


@pytest.fixture
def toy_world(monkeypatch):
    """The CLI's inputs replaced by the toy: home, suburbs, runs and graph.

    Two runs, through HOME and through VISITED. Returns the calls made to
    load the graph.
    """
    monkeypatch.setattr(boundaries, "HOME_LATLON", HOME)
    monkeypatch.setattr(
        progress, "load_publish_suburbs", lambda *_args, **_kwargs: SUBURBS
    )
    runs = [
        run_store.Run("a", utc(2026, 12, 1), from_metres((-100, 0), (100, 0))),
        run_store.Run("b", utc(2026, 12, 2), from_metres((1800, 0), (2100, 0))),
    ]
    monkeypatch.setattr(run_store, "load", lambda *_args, **_kwargs: runs)
    calls = []

    def load_graph(radius_m, suburbs, data_dir, home):
        calls.append({"radius_m": radius_m, "data_dir": data_dir, "home": home})
        return toy_graph()

    monkeypatch.setattr(planner, "load_graph", load_graph)
    return calls


def run_plan(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["melbourne-run", "plan", *argv])
    return main.main()


def test_plan_lists_the_nearest_and_writes_the_first(
    monkeypatch, toy_world, tmp_path, capsys
):
    status = run_plan(monkeypatch, "--data-dir", str(tmp_path))

    out = capsys.readouterr().out
    assert status == 0
    assert toy_world == [{"radius_m": 8000.0, "data_dir": tmp_path, "home": HOME}]
    assert "2 of 7 suburbs visited. The graph covers the 5 unvisited ones within" in out
    assert "  1. Near     0.8 km there,  1.5 km out and back\n" in out
    assert "  2. Narrow   1.5 km there,  2.9 km out and back  also enters Near\n" in out
    assert (
        "  3. Far      4.1 km there,  8.2 km out and back  also enters Near, Narrow\n"
        in out
    )
    assert "No street goes 50 m into: Outside, Shallow." in out
    assert "*" not in out
    written = tmp_path / "routes" / "near.gpx"
    assert f"Wrote Near and back (1.5 km) to {written}" in out
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [written]


def test_plan_flags_distances_beyond_the_radius(
    monkeypatch, toy_world, tmp_path, capsys
):
    run_plan(monkeypatch, "--data-dir", str(tmp_path), "--radius-km", "1.5")

    out = capsys.readouterr().out
    assert toy_world[0]["radius_m"] == 1500
    assert "  3. Far      4.1 km there,  8.2 km out and back *  also enters" in out
    assert "* Beyond the graph's 1.5 km" in out


def test_plan_writes_the_suburb_asked_for(monkeypatch, toy_world, tmp_path, capsys):
    output = tmp_path / "elsewhere" / "far.json"

    status = run_plan(
        monkeypatch,
        "--data-dir",
        str(tmp_path),
        "--suburb",
        "far",
        "--format",
        "geojson",
        "--output",
        str(output),
        "--nearest",
        "1",
    )

    out = capsys.readouterr().out
    assert status == 0
    assert "  2. " not in out
    assert f"Wrote Far and back (8.2 km) to {output}" in out
    (feature,) = json.loads(output.read_text())["features"]
    assert feature["properties"]["suburb"] == "FAR"


@pytest.mark.parametrize(
    ("suburb", "reason", "loads_graph"),
    [
        ("visited", "visited has already been run", False),
        ("Nowhere", "Nowhere is not one of the 7 Melbourne suburbs", False),
        ("Shallow", "Shallow cannot be reached within the 8 km graph", True),
    ],
)
def test_plan_refuses_a_suburb_it_cannot_route_to(
    monkeypatch, toy_world, tmp_path, suburb, reason, loads_graph
):
    with pytest.raises(SystemExit, match=reason):
        run_plan(monkeypatch, "--data-dir", str(tmp_path), "--suburb", suburb)

    assert bool(toy_world) == loads_graph
    assert not (tmp_path / "routes").exists()


@pytest.mark.parametrize("option", ["--nearest", "--radius-km", "--depth-m"])
def test_plan_options_must_be_positive(monkeypatch, option, capsys):
    with pytest.raises(SystemExit):
        run_plan(monkeypatch, option, "0")

    assert "must be more than 0" in capsys.readouterr().err


def test_plan_defaults_are_the_planners():
    args = main.build_parser().parse_args(["plan"])

    assert args.radius_km * 1000 == planner.DEFAULT_RADIUS_M
    assert args.depth_m == planner.ENTRY_DEPTH_M
    assert args.data_dir == paths.DATA_DIR
    assert args.format == planner.ROUTE_FORMATS[0]
    assert set(planner.WRITERS) == set(planner.ROUTE_FORMATS)


def test_the_other_commands_do_not_load_the_planner():
    code = (
        "import sys\n"
        "from melbourne_run import main\n"
        "main.build_parser()\n"
        "print('melbourne_run.planner' in sys.modules, 'osmnx' in sys.modules)\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert result.stdout.split() == ["False", "False"]
