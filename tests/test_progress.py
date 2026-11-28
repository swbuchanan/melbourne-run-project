"""Tracker numbers and per-suburb aggregation, on toy suburbs and runs."""

from itertools import pairwise

import pandas as pd
import pytest
from builders import (
    GAP,
    IN_A,
    IN_B,
    SUBURB_A,
    SUBURB_B,
    SUBURB_C,
    TOY_LAT,
    haversine_m,
    on_toy_lat,
    toy_suburbs,
    utc,
    write_locality_list,
)

from melbourne_run import boundaries, progress, run_store
from melbourne_run.run_store import Run


def make_run(start, coords):
    return Run(id=run_store.run_id_for(start), start=start, coords=coords)


# Run 1 goes A, A, A, gap, B, B. Run 2 touches A once, then leaves.
RUN_1 = make_run(utc(2026, 11, 1, 20), on_toy_lat(*IN_A, GAP, *IN_B))
RUN_2 = make_run(utc(2026, 11, 3, 20), on_toy_lat(IN_A[1], GAP, GAP + 0.005))


def path_km(lons):
    return (
        sum(haversine_m(TOY_LAT, west, TOY_LAT, east) for west, east in pairwise(lons))
        / 1000
    )


@pytest.fixture
def computed():
    return progress.compute([RUN_1, RUN_2], toy_suburbs())


def test_haversine_one_degree_of_latitude():
    metres = progress._haversine_m(-38.0, 145.0, -37.0, 145.0)

    assert metres == pytest.approx(111_194.9, abs=0.1)


def test_headline_numbers(computed):
    assert computed.suburbs_total == 3
    assert computed.suburbs_visited == 2
    assert computed.suburbs_remaining == 1
    expected_km = path_km([*IN_A, GAP, *IN_B]) + path_km([IN_A[1], GAP, GAP + 0.005])
    assert computed.total_km == pytest.approx(expected_km)


def test_per_run(computed):
    per_run = computed.per_run

    assert list(per_run["run"]) == [RUN_1.id, RUN_2.id]
    assert list(per_run["suburbs"]) == [[SUBURB_A, SUBURB_B], [SUBURB_A]]
    assert list(per_run["n_suburbs"]) == [2, 1]
    assert per_run["km"][0] == pytest.approx(path_km([*IN_A, GAP, *IN_B]))


def test_per_suburb_attributes_each_segment_to_its_end_point(computed):
    per_suburb = computed.per_suburb

    # Every suburb has a row, visited or not, most-run first.
    assert list(per_suburb.index) == [SUBURB_A, SUBURB_B, SUBURB_C]
    assert list(per_suburb["runs"]) == [2, 1, 0]
    a, b, c = per_suburb["km"]
    assert a == pytest.approx(path_km(IN_A))  # run 2's only A point is its first
    assert b == pytest.approx(path_km([GAP, *IN_B]))  # the gap segment ends in B
    assert c == 0.0
    assert per_suburb.loc[SUBURB_A, "first_run"] == RUN_1.start
    assert pd.isna(per_suburb.loc[SUBURB_C, "first_run"])


def test_entry_order_follows_the_run_not_the_alphabet():
    backwards = make_run(utc(2026, 11, 1), on_toy_lat(*reversed(IN_B), *reversed(IN_A)))

    result = progress.compute([backwards], toy_suburbs())

    assert result.per_run["suburbs"][0] == [SUBURB_B, SUBURB_A]


def test_min_points_threshold():
    result = progress.compute([RUN_1, RUN_2], toy_suburbs(), min_points=2)

    assert result.min_points == 2
    assert list(result.per_run["suburbs"]) == [[SUBURB_A, SUBURB_B], []]
    assert list(result.per_run["n_suburbs"]) == [2, 0]
    # Run 2 no longer counts in A; A and B tie on runs, so km decides.
    assert list(result.per_suburb.index) == [SUBURB_B, SUBURB_A, SUBURB_C]
    assert list(result.per_suburb["runs"]) == [1, 1, 0]
    # A run's own distance does not depend on the threshold.
    assert result.total_km == pytest.approx(
        progress.compute([RUN_1, RUN_2], toy_suburbs()).total_km
    )


def test_a_suburb_split_over_several_rows_is_counted_once():
    suburbs = toy_suburbs()
    split = pd.concat([suburbs, suburbs.iloc[[0]]], ignore_index=True)

    result = progress.compute([RUN_1], split)

    assert result.suburbs_total == 3
    assert result.per_suburb.loc[SUBURB_A, "runs"] == 1


def test_runs_are_sorted_by_start_whatever_the_input_order():
    result = progress.compute([RUN_2, RUN_1], toy_suburbs())

    assert list(result.per_run["run"]) == [RUN_1.id, RUN_2.id]


def test_summary(computed):
    assert computed.summary().splitlines() == [
        "Runs:      2 (2026-11-01 to 2026-11-03)",
        f"Distance:  {computed.total_km:,.1f} km",
        "Suburbs:   2 of 3 (1 remaining)",
        "Threshold: 1 point(s) inside a suburb counts as a visit",
    ]


NO_SUBURB_BUG = pytest.mark.xfail(
    strict=True,
    raises=KeyError,
    reason=(
        "Bug: compute() raises KeyError('run') when no trackpoint lands in any "
        "suburb. The entry-order filter indexes an empty table with an empty "
        "list, which pandas reads as selecting no columns rather than as an "
        "empty boolean mask, so sort_values(['run', 'idx']) finds no columns. "
        "This makes summary()'s 'No Melbourne runs recorded yet.' unreachable."
    ),
)


@NO_SUBURB_BUG
def test_empty_store():
    result = progress.compute([], toy_suburbs())

    assert result.summary() == "No Melbourne runs recorded yet."
    assert result.suburbs_visited == 0
    assert result.suburbs_total == 3


@NO_SUBURB_BUG
def test_runs_that_enter_no_suburb():
    outside = make_run(utc(2026, 11, 1), on_toy_lat(GAP, GAP + 0.005))

    result = progress.compute([outside], toy_suburbs())

    assert result.suburbs_visited == 0
    assert result.per_run["suburbs"][0] == []
    assert result.total_km == pytest.approx(path_km([GAP, GAP + 0.005]))


def test_write_progress_csv(computed, tmp_path):
    path = progress.write_progress_csv(computed, tmp_path / "out" / "progress.csv")

    table = pd.read_csv(path, keep_default_na=False)
    assert list(table.columns) == ["suburb", "runs", "km", "first_run"]
    assert list(table["suburb"]) == [SUBURB_A, SUBURB_B, SUBURB_C]
    assert list(table["first_run"]) == ["2026-11-01", "2026-11-01", ""]
    assert list(table["km"]) == [round(km, 2) for km in computed.per_suburb["km"]]


def test_load_publish_suburbs_reads_the_tracked_copy_without_data(tmp_path):
    path = tmp_path / "suburbs_publish.geojson"
    toy_suburbs().to_file(path, driver="GeoJSON")

    localities = write_locality_list(tmp_path / "localities.csv")

    suburbs = progress.load_publish_suburbs(
        path, data_dir=tmp_path / "no-data", localities_path=localities
    )

    assert list(suburbs[progress.NAME]) == [SUBURB_A, SUBURB_B, SUBURB_C]


def test_suburb_containing():
    suburbs = toy_suburbs()

    assert boundaries.suburb_containing(TOY_LAT, IN_B[0], suburbs) == SUBURB_B
    assert boundaries.suburb_containing(TOY_LAT, GAP, suburbs) is None
