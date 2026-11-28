"""The tracked run store: ids, the Melbourne filter, decimation, load/save,
merging and the GPX bootstrap."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from builders import utc, write_gpx

from melbourne_run import boundaries, run_store
from melbourne_run.run_store import Run

MELBOURNE = ZoneInfo("Australia/Melbourne")
SOUTHBANK = boundaries.HOME_LATLON
CANBERRA = (-35.2809, 149.1300)


# --- Ids ---------------------------------------------------------------------


def test_run_id_uses_the_utc_instant():
    # 06:30 on 5 November in Melbourne (AEDT, UTC+11) is still 4 November in UTC.
    start = datetime(2026, 11, 5, 6, 30, tzinfo=MELBOURNE)

    assert run_store.run_id_for(start) == "run_2026-11-04T19:30:00Z"


def test_run_id_round_trips():
    start = utc(2026, 11, 4, 19, 30, 5)

    assert run_store.start_from_run_id(run_store.run_id_for(start)) == start


@pytest.mark.parametrize(
    "run_id", ["run_2026-11-04", "run_yesterday", "2026-11-04T19:30:00Z.gpx", ""]
)
def test_start_from_malformed_run_id_is_none(run_id):
    assert run_store.start_from_run_id(run_id) is None


def test_filename_follows_the_gpx_convention():
    run = Run(id="run_2026-11-04T19:30:00Z", start=utc(2026, 11, 4, 19, 30))

    assert run.filename == "run_2026-11-04T19:30:00Z.gpx"


# --- Melbourne filter ------------------------------------------------------


@pytest.mark.parametrize(
    ("coords", "expected"),
    [
        ([SOUTHBANK], True),
        ([CANBERRA], False),
        ([CANBERRA, SOUTHBANK], True),  # any one point is enough
        ([], False),
    ],
)
def test_is_in_melbourne(coords, expected):
    assert run_store.is_in_melbourne(coords) is expected


def test_melbourne_bbox_edges_are_inclusive():
    west, south, east, north = boundaries.MELBOURNE_BBOX

    assert run_store.is_in_melbourne([(south, west)])
    assert run_store.is_in_melbourne([(north, east)])
    assert not run_store.is_in_melbourne([(south - 1e-6, west)])
    assert not run_store.is_in_melbourne([(north, east + 1e-6)])


# --- Decimation ------------------------------------------------------------


def test_decimate_drops_collinear_points_and_keeps_lat_lon_order():
    # A straight line due east, then a corner north.
    straight = [(-37.80, 144.90 + i * 0.001) for i in range(5)]
    corner = [(-37.80 + 0.001, 144.904)]

    decimated = run_store.decimate(straight + corner)

    assert decimated == [(-37.80, 144.90), (-37.80, 144.904), (-37.799, 144.904)]


def test_decimate_keeps_detail_above_the_tolerance():
    # A 2e-5 degree (~2 m) kink is twice the default tolerance.
    coords = [(-37.80, 144.90), (-37.80 + 2e-5, 144.901), (-37.80, 144.902)]

    assert run_store.decimate(coords) == coords


@pytest.mark.parametrize("coords", [[], [(-37.8, 144.9)], [(-37.8, 144.9)] * 2])
def test_decimate_returns_short_traces_unchanged(coords):
    assert run_store.decimate(coords) == coords


# --- Load and save -----------------------------------------------------------


def _run(start, coords=((-37.8, 144.9),), **fields):
    return Run(
        id=run_store.run_id_for(start), start=start, coords=list(coords), **fields
    )


def test_load_of_a_missing_file_is_an_empty_store(tmp_path):
    assert run_store.load(tmp_path / "missing.json") == []


def test_save_then_load_round_trips(tmp_path):
    path = tmp_path / "store.json"
    runs = [
        _run(utc(2026, 11, 3, 20), [(-37.8, 144.9), (-37.81, 144.91)]),
        _run(utc(2026, 11, 5, 20), source="strava", strava_id=16_000_000_001),
    ]

    run_store.save(runs, path)

    assert run_store.load(path) == runs


def test_save_sorts_oldest_first_and_load_sorts_too(tmp_path):
    path = tmp_path / "store.json"
    newer, older = _run(utc(2026, 11, 5, 20)), _run(utc(2026, 11, 3, 20))

    run_store.save([newer, older], path)
    lines = path.read_text().splitlines()

    assert [run.id for run in run_store.load(path)] == [older.id, newer.id]
    assert older.id in lines[2] and newer.id in lines[3]


def test_save_writes_one_run_per_line(tmp_path):
    path = tmp_path / "store.json"
    runs = [_run(utc(2026, 11, day, 20)) for day in (1, 2, 3)]

    run_store.save(runs, path)
    lines = path.read_text().splitlines()

    assert lines[:2] == ["{", '  "runs": [']
    assert lines[-2:] == ["  ]", "}"]
    assert len(lines) == 2 + len(runs) + 2
    assert json.loads(path.read_text())["runs"][0]["id"] == runs[0].id


def test_save_rounds_coordinates_to_six_decimals(tmp_path):
    path = tmp_path / "store.json"

    run_store.save([_run(utc(2026, 11, 3), [(-37.123456789, 144.987654321)])], path)

    assert run_store.load(path)[0].coords == [(-37.123457, 144.987654)]


def test_save_stores_start_in_utc(tmp_path):
    path = tmp_path / "store.json"
    start = datetime(2026, 11, 5, 6, 30, tzinfo=MELBOURNE)

    run_store.save([_run(start)], path)

    entry = json.loads(path.read_text())["runs"][0]
    assert entry["start"] == "2026-11-04T19:30:00+00:00"
    assert run_store.load(path)[0].start == start


def test_save_creates_parent_directories(tmp_path):
    path = tmp_path / "nested" / "store.json"

    assert run_store.save([], path) == path
    assert run_store.load(path) == []


def test_load_defaults_missing_optional_fields(tmp_path):
    path = tmp_path / "store.json"
    entry = {"id": "run_2026-11-03T20:00:00Z", "start": "2026-11-03T20:00:00+00:00"}
    path.write_text(json.dumps({"runs": [{**entry, "coords": [[-37.8, 144.9]]}]}))

    (run,) = run_store.load(path)

    assert run.source == "gpx"
    assert run.strava_id is None
    assert run.coords == [(-37.8, 144.9)]


def test_latest_start():
    runs = [_run(utc(2026, 11, 5)), _run(utc(2026, 11, 9)), _run(utc(2026, 11, 1))]

    assert run_store.latest_start(runs) == utc(2026, 11, 9)
    assert run_store.latest_start([]) is None


# --- Merge (dedupe) --------------------------------------------------------


def test_merge_adds_only_new_ids_and_keeps_existing_entries():
    existing = _run(utc(2026, 11, 3), source="gpx")
    same_run_from_strava = _run(utc(2026, 11, 3), source="strava", strava_id=42)
    new = _run(utc(2026, 11, 1))

    merged, added = run_store.merge([existing], [same_run_from_strava, new])

    assert added == [new]
    assert merged == [new, existing]  # oldest first; the stored copy wins


def test_merge_with_nothing_new():
    runs = [_run(utc(2026, 11, 3))]

    assert run_store.merge(runs, []) == (runs, [])


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "Bug: merge checks new runs only against the existing store, not against "
        "each other, so two new runs with the same id (e.g. one run uploaded twice "
        "to Strava) are both reported as added while the store keeps one."
    ),
)
def test_merge_dedupes_within_one_batch():
    first = _run(utc(2026, 11, 3), source="strava", strava_id=1)
    duplicate = _run(utc(2026, 11, 3), source="strava", strava_id=2)

    merged, added = run_store.merge([], [first, duplicate])

    assert len(merged) == 1
    assert added == merged


# --- Bootstrap from gpx/ -----------------------------------------------------


@pytest.fixture
def gpx_dir(tmp_path):
    directory = tmp_path / "gpx"
    straight = [(-37.82, 144.96 + i * 0.0005) for i in range(11)]
    write_gpx(directory / "run_2026-11-03T20:00:00Z.gpx", straight)
    write_gpx(directory / "run_2026-11-01T20:00:00Z.gpx", [CANBERRA, CANBERRA])
    write_gpx(directory / "run_not-a-timestamp.gpx", [SOUTHBANK])
    write_gpx(directory / "run_2026-11-02T20:00:00Z.gpx")
    (directory / "run_2026-11-04T20:00:00Z.gpx").write_text("<gpx><trk><trkseg")
    write_gpx(directory / "ride_2026-11-05T20:00:00Z.gpx", [SOUTHBANK])
    return directory


def test_bootstrap_keeps_only_readable_melbourne_runs(gpx_dir, tmp_path):
    store = tmp_path / "store.json"

    runs, added, skipped = run_store.bootstrap_from_gpx(gpx_dir, store)

    assert [run.id for run in runs] == ["run_2026-11-03T20:00:00Z"]
    assert added == runs
    (run,) = runs
    assert run.start == utc(2026, 11, 3, 20)
    assert run.source == "gpx"
    assert run.coords == [(-37.82, 144.96), (-37.82, 144.965)]  # decimated
    assert run_store.load(store) == runs

    reasons = dict(skipped)
    assert reasons.keys() == {
        "run_not-a-timestamp.gpx",
        "run_2026-11-02T20:00:00Z.gpx",
        "run_2026-11-04T20:00:00Z.gpx",
    }
    assert reasons["run_not-a-timestamp.gpx"] == "filename has no usable timestamp"
    assert reasons["run_2026-11-02T20:00:00Z.gpx"] == "no trackpoints"


def test_bootstrap_is_idempotent(gpx_dir, tmp_path):
    store = tmp_path / "store.json"
    run_store.bootstrap_from_gpx(gpx_dir, store)
    first = store.read_bytes()

    runs, added, _ = run_store.bootstrap_from_gpx(gpx_dir, store)

    assert added == []
    assert len(runs) == 1
    assert store.read_bytes() == first


def test_bootstrap_without_a_gpx_dir_keeps_the_store(tmp_path):
    store = tmp_path / "store.json"
    existing = [_run(utc(2026, 11, 3))]
    run_store.save(existing, store)

    runs, added, skipped = run_store.bootstrap_from_gpx(tmp_path / "no-gpx", store)

    assert (runs, added, skipped) == (existing, [], [])
