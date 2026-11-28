"""Tracker numbers and per-suburb aggregation, on toy suburbs and runs."""

from itertools import pairwise

import numpy as np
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
        "From home: 0 of 2 runs start within 1 km of home; they reach 0 of 3 suburbs",
    ]


def test_empty_store():
    result = progress.compute([], toy_suburbs())

    assert result.summary() == "No Melbourne runs recorded yet."
    assert result.suburbs_visited == 0
    assert result.suburbs_total == 3


def test_runs_that_enter_no_suburb():
    outside = make_run(utc(2026, 11, 1), on_toy_lat(GAP, GAP + 0.005))

    result = progress.compute([outside], toy_suburbs())

    assert result.suburbs_visited == 0
    assert result.per_run["suburbs"][0] == []
    assert result.total_km == pytest.approx(path_km([GAP, GAP + 0.005]))


def test_write_progress_csv(computed, tmp_path):
    path = progress.write_progress_csv(computed, tmp_path / "out" / "progress.csv")

    table = pd.read_csv(path, keep_default_na=False)
    assert list(table.columns) == [
        "suburb",
        "runs",
        "km",
        "first_run",
        "runs_from_home",
    ]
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


# --- Starting from home ------------------------------------------------------
# One degree of latitude is 111.2 km everywhere; one degree of longitude at
# home's latitude is only about 87.9 km. The toy runs above start on TOY_LAT,
# about 7.5 km south of home, so none of them starts from home.

HOME_LAT, HOME_LON = boundaries.HOME_LATLON
METRES_PER_DEGREE_LAT = 111_194.9


def north_of_home(metres):
    return (HOME_LAT + metres / METRES_PER_DEGREE_LAT, HOME_LON)


def from_home_to_a(start):
    """A run that starts at ``start`` and then goes through suburb A."""
    return [start, *on_toy_lat(*IN_A)]


def test_home_distance_m_is_the_distance_of_the_first_point():
    start = north_of_home(900)
    run = make_run(utc(2026, 11, 1), from_home_to_a(start))

    [distance] = progress.home_distance_m([run])

    assert distance == pytest.approx(900, abs=0.5)
    assert distance == pytest.approx(haversine_m(HOME_LAT, HOME_LON, *start))


def test_home_distance_m_of_a_run_without_points_is_nan():
    empty = make_run(utc(2026, 11, 1), [])

    assert np.isnan(progress.home_distance_m([empty])).all()
    assert progress.home_distance_m([]).shape == (0,)


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (boundaries.HOME_LATLON, True),
        (north_of_home(900), True),
        (north_of_home(1100), False),
        (on_toy_lat(IN_A[0])[0], False),
    ],
)
def test_from_home_flag(start, expected):
    run = make_run(utc(2026, 11, 1), from_home_to_a(start))

    result = progress.compute([run], toy_suburbs())

    assert bool(result.per_run["from_home"][0]) is expected
    assert result.runs_from_home == int(expected)


def test_home_radius_is_measured_in_metres_not_degrees():
    # The same offset in degrees: inside the radius going east, where a degree
    # is shorter, outside it going north.
    offset = 0.0100
    east = make_run(utc(2026, 11, 1), from_home_to_a((HOME_LAT, HOME_LON + offset)))
    north = make_run(utc(2026, 11, 2), from_home_to_a((HOME_LAT + offset, HOME_LON)))

    result = progress.compute([east, north], toy_suburbs())

    assert list(result.per_run["home_distance_m"]) == [
        pytest.approx(879, abs=1),
        pytest.approx(1112, abs=1),
    ]
    assert list(result.per_run["from_home"]) == [True, False]


def test_runs_from_home_are_counted_alongside_every_run():
    home_run = make_run(utc(2026, 11, 5, 20), from_home_to_a(north_of_home(200)))

    result = progress.compute([RUN_1, RUN_2, home_run], toy_suburbs())

    assert list(result.per_run["from_home"]) == [False, False, True]
    assert result.runs_from_home == 1
    # A was reached by all three runs, one of them from home; B only by run 1.
    assert result.per_suburb.loc[SUBURB_A, ["runs", "runs_from_home"]].tolist() == [
        3,
        1,
    ]
    assert result.per_suburb.loc[SUBURB_B, ["runs", "runs_from_home"]].tolist() == [
        1,
        0,
    ]
    assert result.suburbs_visited == 2
    assert result.suburbs_visited_from_home == 1
    assert result.summary().splitlines()[-1] == (
        "From home: 1 of 3 runs start within 1 km of home; they reach 1 of 3 suburbs"
    )


def test_where_a_run_starts_does_not_change_coverage():
    # The same routes through A and B, started at home or 5 km north of it.
    # The first leg ends in the gap between suburbs, so no suburb's distance
    # depends on where the run started.
    def routes(start):
        return [
            make_run(
                utc(2026, 11, 1, 20), [start, *on_toy_lat(GAP, *IN_A, GAP, *IN_B)]
            ),
            make_run(utc(2026, 11, 3, 20), [start, *on_toy_lat(GAP, IN_A[1], GAP)]),
        ]

    from_home = progress.compute(routes(north_of_home(200)), toy_suburbs())
    from_away = progress.compute(routes(north_of_home(5000)), toy_suburbs())

    assert from_home.runs_from_home == 2
    assert from_away.runs_from_home == 0
    for result in (from_home, from_away):
        assert result.suburbs_visited == 2
    columns = ["runs", "km", "first_run"]
    pd.testing.assert_frame_equal(
        from_home.per_suburb[columns], from_away.per_suburb[columns]
    )
    assert from_home.per_suburb.loc[SUBURB_A, "km"] == pytest.approx(
        path_km([GAP, *IN_A]) + path_km([GAP, IN_A[1]])
    )
    pd.testing.assert_series_equal(
        from_home.per_suburb["runs"],
        from_home.per_suburb["runs_from_home"],
        check_names=False,
    )
    assert (from_away.per_suburb["runs_from_home"] == 0).all()


def test_empty_store_has_the_home_columns():
    result = progress.compute([], toy_suburbs())

    assert {"home_distance_m", "from_home"} <= set(result.per_run.columns)
    assert result.runs_from_home == 0
    assert result.suburbs_visited_from_home == 0
