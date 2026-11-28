"""Golden check: the tracked inputs give the published headline numbers.

``tracked_data/`` is in git, so this runs in CI without ``data/`` or ``gpx/``.
If a run is added to the store, update the numbers here with it.
"""

import json

import pytest
from builders import TRACKED_RUNS, TRACKED_SUBURBS
from shapely.geometry import box

from melbourne_run import boundaries, progress, publish, run_store

RUNS = 30
DISTANCE_KM = 273.5
SUBURBS_VISITED = 22
SUBURBS_TOTAL = 479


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


def test_summary_matches_the_cli_status(computed):
    summary = computed.summary()

    assert f"Runs:      {RUNS} (" in summary
    assert f"Distance:  {DISTANCE_KM} km" in summary
    assert f"Suburbs:   {SUBURBS_VISITED} of {SUBURBS_TOTAL}" in summary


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


def test_tracked_suburbs_are_unique_and_inside_the_box():
    suburbs = progress.load_publish_suburbs(TRACKED_SUBURBS)
    west, south, east, north = boundaries.MELBOURNE_BBOX

    assert suburbs[progress.NAME].is_unique
    assert suburbs.crs.to_epsg() == 4326
    assert suburbs.intersects(box(west, south, east, north)).all()
