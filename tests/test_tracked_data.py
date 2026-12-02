"""Golden check: the tracked inputs give the published headline numbers.

``tracked_data/`` is in git, so this runs in CI without ``data/`` or ``gpx/``.
If a run is added to the store, update the numbers here with it.
"""

import json

import geopandas as gpd
import pytest
import shapely
from builders import (
    METRIC_CRS,
    TRACKED_LOCALITIES,
    TRACKED_RUNS,
    TRACKED_SUBURBS,
    haversine_m,
    home_leaks,
    metric_segments,
    route_lines,
    route_points,
)

from melbourne_run import boundaries, progress, publish, run_store

RUNS = 30
DISTANCE_KM = 273.6
SUBURBS_VISITED = 22
SUBURBS_TOTAL = 446
# The four runs of July 2026 start about 15 km from home; every later run
# starts within 700 m of it. Box Hill and Box Hill North are reached only by
# those four, so runs from home reach two fewer suburbs.
RUNS_AWAY_FROM_HOME = 4
SUBURBS_VISITED_FROM_HOME = 20


@pytest.fixture(scope="module")
def runs():
    return run_store.load(TRACKED_RUNS)


@pytest.fixture(scope="module")
def computed(runs):
    return progress.compute(runs, progress.load_publish_suburbs(TRACKED_SUBURBS))


def test_headline_numbers(computed):
    assert len(computed.per_run) == RUNS
    assert round(computed.total_km, 1) == DISTANCE_KM
    assert computed.suburbs_visited == SUBURBS_VISITED
    assert computed.suburbs_total == SUBURBS_TOTAL


def test_suburb_totals_are_the_route_length_inside_melbourne(runs, computed):
    # Independently of progress: every segment of every run, in metres,
    # against the union of the suburbs. Per segment, because intersecting a
    # whole run at once merges the stretches it runs twice.
    suburbs = progress.load_publish_suburbs(TRACKED_SUBURBS).to_crs(METRIC_CRS)
    melbourne = shapely.union_all(suburbs.geometry.to_numpy())
    inside_m = sum(
        segment.intersection(melbourne).length
        for run in runs
        for segment in metric_segments(run.coords)
    )

    # Within a metre over 270 km: the union is computed differently, and the
    # suburbs still overlap by a fraction of a square metre in all.
    assert computed.per_suburb["km"].sum() == pytest.approx(inside_m / 1000, abs=1e-3)
    # No more than the runs' own length, up to rounding.
    assert computed.per_suburb["km"].sum() <= computed.total_km + 1e-9


def test_summary_matches_the_cli_status(computed):
    summary = computed.summary()

    assert f"Runs:      {RUNS} (" in summary
    assert f"Distance:  {DISTANCE_KM} km" in summary
    assert f"Suburbs:   {SUBURBS_VISITED} of {SUBURBS_TOTAL}" in summary


def test_runs_from_home(computed):
    per_run = computed.per_run
    away = per_run[~per_run["from_home"]]

    assert boundaries.HOME_RADIUS_M == 1_000
    assert len(away) == RUNS_AWAY_FROM_HOME
    assert (away["home_distance_m"] > 10_000).all()
    assert (per_run.loc[per_run["from_home"], "home_distance_m"] < 700).all()
    assert computed.runs_from_home == RUNS - RUNS_AWAY_FROM_HOME
    assert computed.suburbs_visited_from_home == SUBURBS_VISITED_FROM_HOME
    assert f"From home: {RUNS - RUNS_AWAY_FROM_HOME} of {RUNS} runs" in (
        computed.summary()
    )


def test_published_data_carries_the_same_numbers(computed):
    data = publish.build_data(computed)

    assert json.loads(json.dumps(data)) == data
    assert data["runs"] == RUNS
    assert data["distance_km"] == DISTANCE_KM
    assert (data["suburbs_visited"], data["suburbs_total"]) == (
        SUBURBS_VISITED,
        SUBURBS_TOTAL,
    )
    assert len(data["visited"]) == SUBURBS_VISITED
    assert len(data["recent_runs"]) == publish.RECENT_RUNS


def test_published_routes_stay_clear_of_home(runs, computed):
    route_map = publish.build_map(
        computed, runs, progress.load_publish_suburbs(TRACKED_SUBURBS)
    )

    home = boundaries.HOME_LATLON
    nearest = min(haversine_m(*home, lat, lon) for lat, lon in route_points(route_map))
    assert nearest >= publish.PRIVACY_RADIUS_METRES
    # Every tracked run reaches beyond the radius, so every one is still drawn.
    assert len(route_lines(route_map)) == RUNS
    # Only the drawing is trimmed: the numbers still come from the full traces.
    assert len(computed.per_run) == RUNS
    assert round(computed.total_km, 1) == DISTANCE_KM
    assert (computed.suburbs_visited, computed.suburbs_total) == (
        SUBURBS_VISITED,
        SUBURBS_TOTAL,
    )


def test_published_artefacts_never_give_away_home(runs, computed, tmp_path):
    route_map = publish.build_map(
        computed, runs, progress.load_publish_suburbs(TRACKED_SUBURBS)
    )
    map_path = tmp_path / publish.MAP_FILENAME
    route_map.save(str(map_path))
    publish._finalise_html(map_path)
    data = json.dumps(publish.build_data(computed))

    home = boundaries.HOME_LATLON
    assert home_leaks(map_path.read_text(), home) == []
    assert home_leaks(data, home) == []


def test_store_round_trips_byte_for_byte(runs, tmp_path):
    # This is why `melbourne-run update --no-fetch` leaves `git status` clean.
    copy = run_store.save(runs, tmp_path / "melbourne_runs.json")

    assert copy.read_bytes() == TRACKED_RUNS.read_bytes()


def test_store_entries_are_well_formed(runs):
    ids = [run.id for run in runs]

    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids), "ids sort like their start times"
    for run in runs:
        assert run.id == run_store.run_id_for(run.start)
        assert run.start.tzinfo is not None
        assert run.source in {"gpx", "strava"}
        assert run.strava_id is None or isinstance(run.strava_id, int)
        assert run_store.is_in_melbourne(run.coords)


def test_tracked_suburbs_are_the_frozen_list():
    # Read the file directly: load_publish_suburbs would hide extra polygons.
    suburbs = gpd.read_file(TRACKED_SUBURBS)
    names = boundaries.read_locality_list(TRACKED_LOCALITIES)

    assert len(names) == SUBURBS_TOTAL
    assert names == sorted(names)
    assert suburbs[progress.NAME].is_unique
    assert set(suburbs[progress.NAME]) == set(names)
    assert suburbs.crs.to_epsg() == 4326


def test_tracked_suburbs_meet_edge_to_edge():
    # Simplified together, neighbours share their boundaries rather than
    # overlapping along them, so a run along a boundary road is not inside
    # two suburbs at once.
    suburbs = gpd.read_file(TRACKED_SUBURBS).to_crs(METRIC_CRS).geometry.to_numpy()
    left, right = shapely.STRtree(suburbs).query(suburbs, predicate="intersects")
    pairs = left < right

    overlap = shapely.intersection(suburbs[left[pairs]], suburbs[right[pairs]])

    assert shapely.area(overlap).sum() < 1.0


def test_frozen_list_is_what_the_rule_selects():
    suburbs = gpd.read_file(TRACKED_SUBURBS)

    assert len(boundaries.select_melbourne(suburbs)) == SUBURBS_TOTAL
