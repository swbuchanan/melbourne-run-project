"""Publish helpers: names, colour bins, the legend, the data file's shape and the
standalone HTML."""

import json
import math
from datetime import datetime

import folium
import geopandas as gpd
import pandas as pd
import pytest
from builders import (
    IN_A,
    IN_B,
    TOY_LAT,
    elements_of,
    haversine_m,
    home_leaks,
    on_toy_lat,
    route_lines,
    route_points,
    toy_suburbs,
    utc,
    write_locality_list,
)
from shapely.geometry import box

from melbourne_run import boundaries, progress, publish, run_store
from melbourne_run.run_store import Run

NAME = boundaries.SUBURB_NAME_COLUMN


def make_run(start, coords):
    return Run(id=run_store.run_id_for(start), start=start, coords=coords)


# 20:00 UTC is 07:00 the next morning in Melbourne (AEDT, UTC+11).
RUNS = [
    make_run(utc(2026, 11, 1, 20), on_toy_lat(*IN_A)),
    make_run(utc(2026, 11, 3, 20), on_toy_lat(*IN_A, *IN_B)),
    make_run(utc(2026, 11, 5, 20), on_toy_lat(*IN_B)),
]


def run_from_home(start) -> Run:
    """A run straight from home out to suburb A, about 300 m per trackpoint.

    Trimming keeps the far end, so its piece is drawn, but none of it is near
    home: the case a home marker or a home-centred view would give away.
    """
    (home_lat, home_lon), steps = boundaries.HOME_LATLON, 30
    out = [
        (
            home_lat + (TOY_LAT - home_lat) * step / steps,
            home_lon + (IN_A[0] - home_lon) * step / steps,
        )
        for step in range(steps + 1)
    ]
    return make_run(start, out + on_toy_lat(*IN_A))


@pytest.fixture
def computed():
    return progress.compute(RUNS, toy_suburbs())


@pytest.mark.parametrize(
    ("vicmap", "shown"),
    [
        ("MCKINNON", "McKinnon"),
        ("ST KILDA EAST", "St Kilda East"),
        ("BELLFIELD (GREATER MELBOURNE)", "Bellfield (Greater Melbourne)"),
        ("MACLEOD", "Macleod"),
        ("TEMPLESTOWE LOWER", "Templestowe Lower"),
    ],
)
def test_display_name(vicmap, shown):
    assert publish.display_name(vicmap) == shown


@pytest.mark.parametrize(
    ("runs", "label"),
    [
        (0, "not yet run"),
        (1, "1 run"),
        (2, "2-3 runs"),
        (3, "2-3 runs"),
        (4, "4-9 runs"),
        (9, "4-9 runs"),
        (10, "10+ runs"),
        (250, "10+ runs"),
    ],
)
def test_bin_for(runs, label):
    color, bin_label = publish._bin_for(runs)

    assert bin_label == label
    expected = {row[3]: row[2] for row in publish.RUN_BINS}
    assert color == expected.get(label, publish.UNVISITED_FILL)


def test_run_bins_are_contiguous():
    lows = [low for low, *_ in publish.RUN_BINS]
    highs = [high for _, high, *_ in publish.RUN_BINS]

    assert lows[0] == 1
    assert highs[-1] is None
    assert all(high + 1 == low for high, low in zip(highs, lows[1:], strict=False))


def test_legend_lists_only_bins_that_occur():
    legend = publish._legend_html(max_runs=3)

    assert "1 run" in legend
    assert "2-3 runs" in legend
    assert "4-9 runs" not in legend
    assert "10+ runs" not in legend
    assert "not yet run" in legend


def test_legend_with_nothing_run_still_explains_grey():
    legend = publish._legend_html(max_runs=0)

    assert "not yet run" in legend
    assert "1 run" not in legend


def test_build_data_shape(computed):
    data = publish.build_data(computed)

    assert set(data) == {
        "generated",
        "runs",
        "distance_km",
        "suburbs_total",
        "suburbs_visited",
        "suburbs_remaining",
        "percent_visited",
        "first_run",
        "latest_run",
        "min_points",
        "visited",
        "recent_runs",
    }
    assert json.loads(json.dumps(data)) == data, "must be plain JSON values"
    assert datetime.fromisoformat(data["generated"]).tzinfo is not None
    assert data["runs"] == 3
    assert data["distance_km"] == round(computed.total_km, 1)
    assert (data["suburbs_total"], data["suburbs_visited"]) == (3, 2)
    assert data["suburbs_remaining"] == 1
    assert data["percent_visited"] == 66.7
    assert data["min_points"] == 1


def test_build_data_dates_are_melbourne_dates(computed):
    data = publish.build_data(computed)

    assert data["first_run"] == "2026-11-02"
    assert data["latest_run"] == "2026-11-06"
    first_runs = {row["suburb"]: row["first_run"] for row in data["visited"]}
    assert first_runs == {"McKinnon": "2026-11-02", "St Kilda": "2026-11-04"}


def test_build_data_visited_suburbs(computed):
    visited = publish.build_data(computed)["visited"]

    # Same order as per_suburb: runs, then km, descending. Both have 2 runs,
    # and more of the route lies in McKinnon: run 2 crosses from it into St
    # Kilda in one segment, which is split at each boundary.
    assert [row["suburb"] for row in visited] == ["McKinnon", "St Kilda"]
    assert [row["runs"] for row in visited] == [2, 2]
    assert visited[0]["km"] > visited[1]["km"]
    for row in visited:
        assert set(row) == {"suburb", "runs", "km", "first_run"}
        assert row["km"] == round(row["km"], 1)


def test_recent_runs_are_newest_first_with_new_suburbs(computed):
    recent = publish.build_data(computed)["recent_runs"]

    assert [row["date"] for row in recent] == ["2026-11-06", "2026-11-04", "2026-11-02"]
    assert [row["suburbs"] for row in recent] == [
        ["St Kilda"],
        ["McKinnon", "St Kilda"],
        ["McKinnon"],
    ]
    assert [row["new_suburbs"] for row in recent] == [[], ["St Kilda"], ["McKinnon"]]


def test_recent_runs_are_capped():
    many = [make_run(utc(2026, 10, day, 20), on_toy_lat(*IN_A)) for day in range(1, 13)]

    recent = publish.build_data(progress.compute(many, toy_suburbs()))["recent_runs"]

    assert len(recent) == publish.RECENT_RUNS
    assert recent[0]["date"] == "2026-10-13"


# --- Trimming routes around home ------------------------------------------
# Toy traces around a made-up centre, laid out in metres east and north of it.
# Distances are checked with builders.haversine_m, independently of the
# publish module's own maths. Offsets avoid landing exactly on RADIUS.

CENTRE = (-37.80, 144.95)
RADIUS = 500


def offset(east_m: float, north_m: float) -> tuple[float, float]:
    """The point ``east_m``, ``north_m`` metres from CENTRE, near enough."""
    lat = CENTRE[0] + math.degrees(north_m / 6_371_000.0)
    lon = CENTRE[1] + math.degrees(
        east_m / (6_371_000.0 * math.cos(math.radians(CENTRE[0])))
    )
    return (lat, lon)


def trim(coords):
    return publish.trim_around(coords, centre=CENTRE, radius_m=RADIUS)


def assert_clear_of_centre(pieces):
    for piece in pieces:
        assert len(piece) >= 2
        for lat, lon in piece:
            assert haversine_m(CENTRE[0], CENTRE[1], lat, lon) >= RADIUS


def test_trim_removes_both_ends_of_a_run_from_home():
    # Out north, across east, and back south to the start: a loop from home.
    north = [offset(0, d) for d in range(50, 2000, 100)]
    across = [offset(e, 1950) for e in range(150, 2000, 100)]
    south = [offset(1950, d) for d in range(1850, 1000, -100)]
    home = [offset(e, e) for e in range(950, 0, -100)]
    route = north + across + south + home

    pieces = trim(route)

    assert_clear_of_centre(pieces)
    # The cuts fall on trackpoints: everything from the first point beyond
    # the radius, 550 m out, to the last one, 636 m out on the way back.
    first, last = route.index(offset(0, 550)), route.index(offset(450, 450))
    assert pieces == [route[first : last + 1]]


def test_trim_drops_a_run_that_never_leaves_the_radius():
    route = [offset(e, n) for e, n in [(0, 0), (200, 100), (300, -300), (-400, 0)]]

    assert trim(route) == []


def test_trim_splits_a_run_that_passes_home_mid_route():
    route = [offset(e, 0) for e in range(-2050, 2100, 100)]

    pieces = trim(route)

    assert len(pieces) == 2
    assert_clear_of_centre(pieces)
    assert pieces[0] == [offset(e, 0) for e in range(-2050, -500, 100)]
    assert pieces[1] == [offset(e, 0) for e in range(550, 2100, 100)]


def test_trim_drops_a_segment_that_cuts_across_the_radius():
    # Both ends of the middle segment are well outside, but the straight line
    # between them passes 300 m from the centre.
    route = [offset(-900, 300), offset(-700, 300), offset(700, 300), offset(900, 300)]

    assert trim(route) == [route[:2], route[2:]]


def test_trim_keeps_a_route_far_from_home_whole_and_leaves_the_input_alone():
    route = [offset(5000 + e, 3000) for e in range(0, 1000, 100)]
    original = list(route)

    assert trim(route) == [route]
    assert route == original


@pytest.mark.parametrize("route", [[], [offset(2000, 2000)]])
def test_trim_of_a_trace_too_short_to_draw(route):
    assert trim(route) == []


def test_trim_defaults_to_home_and_the_privacy_radius():
    near_home = [boundaries.HOME_LATLON, CENTRE]

    assert publish.PRIVACY_RADIUS_METRES == 500
    assert publish.trim_around(near_home) == []


def test_build_map_draws_trimmed_routes_and_skips_ones_left_empty():
    home = boundaries.HOME_LATLON
    runs = [*RUNS, make_run(utc(2026, 11, 7, 20), [home, home])]

    route_map = publish.build_map(
        progress.compute(runs, toy_suburbs()), runs, toy_suburbs()
    )

    # The toy runs are all far from home, so only the run at home disappears.
    assert len(route_lines(route_map)) == len(RUNS)
    assert all(
        haversine_m(*home, lat, lon) >= publish.PRIVACY_RADIUS_METRES
        for lat, lon in route_points(route_map)
    )


# Bounds below are flat (south, west, north, east) tuples, which
# pytest.approx can compare.


def fitted_bounds(route_map):
    (fit,) = elements_of(route_map, folium.FitBounds)
    (south, west), (north, east) = fit.bounds
    return (south, west, north, east)


def drawn_bounds(route_map):
    lats, lons = zip(*route_points(route_map), strict=True)
    return (min(lats), min(lons), max(lats), max(lons))


def test_build_map_frames_the_drawn_routes_and_marks_nothing():
    runs = [*RUNS, run_from_home(utc(2026, 11, 7, 20))]

    route_map = publish.build_map(
        progress.compute(runs, toy_suburbs()), runs, toy_suburbs()
    )

    assert len(route_lines(route_map)) == len(runs)
    assert fitted_bounds(route_map) == drawn_bounds(route_map)
    south, west, north, east = fitted_bounds(route_map)
    assert route_map.location == [(south + north) / 2, (west + east) / 2]
    assert elements_of(route_map, folium.Marker) == []
    assert elements_of(route_map, folium.CircleMarker) == []


def suburb_bounds(*rows):
    west, south, east, north = toy_suburbs().iloc[list(rows)].total_bounds
    return (south, west, north, east)


def test_build_map_with_nothing_drawn_frames_the_visited_suburbs():
    # A run through a suburb around home, never leaving the trimmed circle:
    # it visits that suburb, but none of it is drawn.
    home_lat, home_lon = boundaries.HOME_LATLON
    around_home = box(
        home_lon - 0.003, home_lat - 0.003, home_lon + 0.003, home_lat + 0.003
    )
    suburbs = pd.concat(
        [
            toy_suburbs(),
            gpd.GeoDataFrame(
                {NAME: ["SOUTHBANK"]}, geometry=[around_home], crs="EPSG:4326"
            ),
        ],
        ignore_index=True,
    )
    runs = [
        make_run(
            utc(2026, 11, 1, 20),
            [(home_lat - 0.002, home_lon), (home_lat + 0.002, home_lon)],
        )
    ]

    computed = progress.compute(runs, suburbs)
    route_map = publish.build_map(computed, runs, suburbs)

    assert computed.per_run["suburbs"][0] == ["SOUTHBANK"]
    assert route_lines(route_map) == []
    west, south, east, north = around_home.bounds
    assert fitted_bounds(route_map) == pytest.approx((south, west, north, east))


def test_build_map_of_no_runs_frames_every_suburb():
    route_map = publish.build_map(
        progress.compute([], toy_suburbs()), [], toy_suburbs()
    )

    assert route_lines(route_map) == []
    assert fitted_bounds(route_map) == pytest.approx(suburb_bounds(0, 1, 2))


def test_finalise_html(tmp_path):
    path = tmp_path / "map.html"
    path.write_text(
        "<!DOCTYPE html>\n<html>\n<head>\n</head>\n<body>\n<div></div>\n"
        "</body>\n<script>\nmap();\n</script>\n</html>"
    )

    publish._finalise_html(path)
    html = path.read_text()

    assert html.startswith('<!DOCTYPE html>\n<html lang="en">')
    assert f"<title>{publish.PAGE_TITLE}</title>" in html
    assert html.count("</body>") == 1
    assert html.index("map();") < html.index("</body>")
    assert html.endswith("</body>\n</html>")


def test_finalise_html_keeps_an_existing_title(tmp_path):
    path = tmp_path / "map.html"
    path.write_text(
        "<html>\n<head><title>Mine</title></head>\n<body>\n</body>\n</html>"
    )

    publish._finalise_html(path)

    assert "<title>Mine</title>" in path.read_text()
    assert publish.PAGE_TITLE not in path.read_text()


def test_build_map_renders_offline(computed, tmp_path):
    route_map = publish.build_map(computed, RUNS, toy_suburbs())
    path = tmp_path / "map.html"
    route_map.save(str(path))
    publish._finalise_html(path)
    html = path.read_text()

    assert "Mckinnon" not in html and "McKinnon" in html
    assert publish.ROUTE_COLOR in html
    assert home_leaks(html, boundaries.HOME_LATLON) == []
    assert html.rstrip().endswith("</body>\n</html>")


def publish_runs(runs, tmp_path, monkeypatch):
    """Run publish.main() on ``runs`` and the toy suburbs; its two output paths."""
    # main() loads the tracked inputs through the loaders' default paths. Those
    # defaults are bound when run_store and progress are imported, so patching
    # melbourne_run.paths cannot reach them: swap in zero-argument loaders that
    # read scratch copies instead, which also fail if main() passes a path.
    tracked = tmp_path / "tracked_data"
    tracked.mkdir()
    store_path = tracked / "melbourne_runs.json"
    suburbs_path = tracked / "suburbs_publish.geojson"
    run_store.save(runs, store_path)
    toy_suburbs().to_file(suburbs_path, driver="GeoJSON")
    localities_path = write_locality_list(tracked / "melbourne_localities.csv")
    load_runs = run_store.load
    load_suburbs = progress.load_publish_suburbs
    monkeypatch.setattr(run_store, "load", lambda: load_runs(store_path))
    monkeypatch.setattr(
        progress,
        "load_publish_suburbs",
        lambda: load_suburbs(suburbs_path, localities_path=localities_path),
    )
    return publish.main(tmp_path / "out")


def test_main_writes_both_artefacts(tmp_path, monkeypatch):
    map_path, data_path = publish_runs(RUNS, tmp_path, monkeypatch)

    assert map_path == tmp_path / "out" / publish.MAP_FILENAME
    assert data_path == tmp_path / "out" / publish.DATA_FILENAME
    assert "<title>" in map_path.read_text()
    data = json.loads(data_path.read_text())
    assert (data["runs"], data["suburbs_visited"], data["suburbs_total"]) == (3, 2, 3)


def test_published_artefacts_never_give_away_home(tmp_path, monkeypatch):
    runs = [*RUNS, run_from_home(utc(2026, 11, 7, 20))]

    paths = publish_runs(runs, tmp_path, monkeypatch)

    for path in paths:
        assert home_leaks(path.read_text(), boundaries.HOME_LATLON) == [], path.name
