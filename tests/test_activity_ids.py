"""Strava activity ids above 2**53 must survive the activity CSV and the store.

Strava may issue 64-bit activity ids after 1 June 2027. Above 2**53 a float64
can no longer hold every integer, so any step that passes an id through a
float (a pandas column with a blank, a JavaScript reader) silently changes it.

Today no product code writes a Strava id into ``all_routes.csv``: its ``id``
column holds GPX filenames. The CSV tests therefore cover the file's column
layout (``past_route_plotter.CSV_COLUMNS``) and its reader
(``all_activity_getter.get_existing_activity_ids``), ready for when one does.
"""

import asyncio

import pandas as pd
import pytest
from builders import utc

from melbourne_run import (
    all_activity_getter,
    boundaries,
    past_route_plotter,
    paths,
    run_store,
    strava_sync,
)

ABOVE_FLOAT_PRECISION = 2**53 + 1
LARGEST_SIGNED_64_BIT = 2**63 - 1
LARGE_IDS = pytest.mark.parametrize(
    "activity_id",
    [ABOVE_FLOAT_PRECISION, LARGEST_SIGNED_64_BIT],
    ids=["2**53+1", "2**63-1"],
)


@pytest.fixture
def activity_csv(tmp_path, monkeypatch):
    """Point all_activity_getter at an empty scratch gpx/ and CSV.

    It reads both defaults from ``melbourne_run.paths`` at call time.
    """
    csv_path = tmp_path / "all_routes.csv"
    monkeypatch.setattr(paths, "ALL_ROUTES_CSV", csv_path)
    monkeypatch.setattr(paths, "GPX_DIR", tmp_path / "gpx")
    return csv_path


def write_activity_csv(path, ids):
    rows = [{"name": f"activity {i}", "id": value} for i, value in enumerate(ids)]
    frame = pd.DataFrame(rows, columns=past_route_plotter.CSV_COLUMNS)
    frame.to_csv(path, index=False)


# --- Activity CSV ----------------------------------------------------------


@LARGE_IDS
def test_large_id_round_trips_through_the_activity_csv(activity_csv, activity_id):
    write_activity_csv(activity_csv, [activity_id])

    assert str(activity_id) in activity_csv.read_text()
    ids = all_activity_getter.get_existing_activity_ids()

    assert ids == {activity_id}
    assert all(type(value) is int for value in ids)


@pytest.mark.parametrize(
    "activity_id",
    [16_000_000_001, ABOVE_FLOAT_PRECISION],
    ids=["current-size", "2**53+1"],
)
def test_id_survives_a_blank_row_in_the_activity_csv(activity_csv, activity_id):
    # Written as text: building it through a DataFrame would itself turn the
    # column into float64 and round the id before the reader saw it.
    header = ",".join(past_route_plotter.CSV_COLUMNS)
    activity_csv.write_text(f"{header}\nno id,,\nactivity,{activity_id},\n")
    assert f",{activity_id}," in activity_csv.read_text()

    ids = all_activity_getter.get_existing_activity_ids()

    assert activity_id in ids
    assert {int(value) for value in ids} == {activity_id}


def test_gpx_filename_ids_stay_strings(activity_csv):
    # What the CSV's id column holds today; a blank row must not change that.
    filename = "run_2026-11-05T19:30:00Z.gpx"
    header = ",".join(past_route_plotter.CSV_COLUMNS)
    activity_csv.write_text(f"{header}\nno id,,\nactivity,{filename},\n")

    assert all_activity_getter.get_existing_activity_ids() == {filename}


@pytest.mark.parametrize("rows", ["", "no id,,\n"], ids=["header-only", "all-blank"])
def test_activity_csv_without_ids_gives_no_ids(activity_csv, rows):
    header = ",".join(past_route_plotter.CSV_COLUMNS)
    activity_csv.write_text(f"{header}\n{rows}")

    assert all_activity_getter.get_existing_activity_ids() == set()


# --- Run store ---------------------------------------------------------------


@LARGE_IDS
def test_large_id_round_trips_through_the_run_store(tmp_path, activity_id):
    path = tmp_path / "melbourne_runs.json"
    start = utc(2027, 6, 2, 20)
    run = run_store.Run(
        id=run_store.run_id_for(start),
        start=start,
        coords=[boundaries.HOME_LATLON],
        source="strava",
        strava_id=activity_id,
    )

    run_store.save([run], path)
    (loaded,) = run_store.load(path)

    assert f'"strava_id":{activity_id},' in path.read_text()
    assert loaded.strava_id == activity_id
    assert type(loaded.strava_id) is int


@LARGE_IDS
def test_large_id_from_strava_lands_in_the_store_unchanged(
    tmp_path, monkeypatch, activity_id
):
    class StubStrava:
        def __init__(self, *_credentials):
            self.streams = {"latlng": 1}
            self.refresh_token_rotated = False

        async def connect(self):
            pass

        async def get_strava_activities(self, page=1, after=None):
            if page > 1:
                return []
            return [
                {
                    "id": activity_id,
                    "type": "Run",
                    "start_date": "2027-06-02T20:00:00Z",
                    "start_latlng": list(boundaries.HOME_LATLON),
                }
            ]

        async def get_data_stream(self, requested_id):
            assert requested_id == activity_id
            return {"latlng": {"data": [list(boundaries.HOME_LATLON)]}}

        async def close(self):
            pass

    monkeypatch.setattr(strava_sync, "Strava2GPX", StubStrava)
    path = tmp_path / "melbourne_runs.json"

    _, added, _ = asyncio.run(strava_sync.sync(path))

    assert [run.strava_id for run in added] == [activity_id]
    assert [run.strava_id for run in run_store.load(path)] == [activity_id]
