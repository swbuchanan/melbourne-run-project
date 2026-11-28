"""strava_sync's activity filters, and sync() against a stub Strava client.

The stub replaces the whole Strava2GPX class, so no HTTP session is opened.
"""

import asyncio
from typing import ClassVar

import pytest
from builders import utc

from melbourne_run import boundaries, run_store, strava_sync

SOUTHBANK = list(boundaries.HOME_LATLON)
CANBERRA = [-35.2809, 149.1300]


class StubStrava:
    """Just enough of Strava2GPX for sync(): one page of activities, then none."""

    activities: ClassVar[list[dict]] = []
    streams_by_id: ClassVar[dict[int, list]] = {}
    instances: ClassVar[list["StubStrava"]] = []

    def __init__(self, client_id, client_secret, refresh_token):
        self.refresh_token = refresh_token
        self.refresh_token_rotated = False
        self.streams = {"latlng": 1, "altitude": 1, "heartrate": 0}
        self.requested_after = []
        self.closed = False
        self.instances.append(self)

    async def connect(self):
        pass

    async def get_strava_activities(self, page=1, after=None):
        self.requested_after.append(after)
        return list(self.activities) if page == 1 else []

    async def get_data_stream(self, activity_id):
        return {"latlng": {"data": self.streams_by_id.get(activity_id, [])}}

    async def close(self):
        self.closed = True


@pytest.fixture
def stub_strava(monkeypatch):
    # A fresh subclass per test, so no class-level state leaks between tests.
    class Stub(StubStrava):
        activities: ClassVar[list[dict]] = []
        streams_by_id: ClassVar[dict[int, list]] = {}
        instances: ClassVar[list[StubStrava]] = []

    monkeypatch.setattr(strava_sync, "Strava2GPX", Stub)
    return Stub


def activity(activity_id, start="2026-11-04T19:30:00Z", **fields):
    return {
        "id": activity_id,
        "type": "Run",
        "start_date": start,
        "start_latlng": SOUTHBANK,
        **fields,
    }


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, True),
        ({"type": "TrailRun"}, True),
        ({"type": "Virtual Run"}, True),
        ({"type": "Ride"}, False),
        ({"type": "Walk"}, False),
        ({"start_latlng": []}, False),  # treadmill: no GPS
        ({"start_latlng": None}, False),
        ({"start_latlng": CANBERRA}, False),
    ],
)
def test_is_melbourne_run(fields, expected):
    assert strava_sync._is_melbourne_run(activity(1, **fields)) is expected


def test_parse_start():
    assert strava_sync._parse_start(activity(1)) == utc(2026, 11, 4, 19, 30)
    assert strava_sync._parse_start({"start_date": ""}) is None
    assert strava_sync._parse_start({}) is None


def test_sync_adds_new_melbourne_runs_only(stub_strava, tmp_path):
    store = tmp_path / "store.json"
    existing = run_store.Run(
        id="run_2026-11-01T20:00:00Z",
        start=utc(2026, 11, 1, 20),
        coords=[(-37.8, 144.9)],
    )
    run_store.save([existing], store)
    trace = [[-37.82, 144.96 + i * 0.0005] for i in range(11)]
    stub_strava.activities = [
        activity(101, start="2026-11-04T19:30:00Z"),
        activity(102, start="2026-11-05T19:30:00Z", type="Ride"),
        activity(103, start="2026-11-06T19:30:00Z"),  # stream leaves Melbourne
        activity(104, start="2026-11-01T20:00:00Z"),  # already in the store
    ]
    stub_strava.streams_by_id = {101: trace, 103: [CANBERRA], 104: trace}

    runs, added, rotated = asyncio.run(strava_sync.sync(store))

    assert [run.id for run in added] == ["run_2026-11-04T19:30:00Z"]
    (new,) = added
    assert new.source == "strava"
    assert new.strava_id == 101
    assert new.coords == [(-37.82, 144.96), (-37.82, 144.965)]  # decimated
    assert run_store.load(store) == runs == [existing, new]
    assert rotated is None


def test_sync_asks_only_for_activities_after_the_newest_run(stub_strava, tmp_path):
    store = tmp_path / "store.json"
    newest = utc(2026, 11, 1, 20)
    run_store.save([run_store.Run(run_store.run_id_for(newest), newest)], store)

    asyncio.run(strava_sync.sync(store))

    (client,) = stub_strava.instances
    # One listing request: the first page is empty, so paging stops.
    assert client.requested_after == [(newest - strava_sync.OVERLAP).timestamp()]
    assert client.closed


def test_sync_of_an_empty_store_asks_for_everything(stub_strava, tmp_path):
    asyncio.run(strava_sync.sync(tmp_path / "store.json"))

    (client,) = stub_strava.instances
    assert client.requested_after == [None]


def test_sync_with_nothing_new_leaves_the_store_untouched(stub_strava, tmp_path):
    store = tmp_path / "store.json"

    runs, added, _ = asyncio.run(strava_sync.sync(store))

    assert (runs, added) == ([], [])
    assert not store.exists()
