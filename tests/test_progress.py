"""Tracker numbers and per-suburb aggregation, on toy suburbs and runs."""

import numpy as np
import pandas as pd
import pytest
import shapely
from builders import (
    GAP,
    IN_A,
    IN_B,
    METRIC_CRS,
    SUBURB_A,
    SUBURB_B,
    SUBURB_C,
    TOY_BOXES,
    TOY_LAT,
    from_metres,
    haversine_m,
    metre_boxes,
    metric_km,
    metric_segments,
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
    return metric_km(on_toy_lat(*lons))


# Where the toy runs cross out of A and into B.
A_EAST = TOY_BOXES[SUBURB_A].bounds[2]
B_WEST = TOY_BOXES[SUBURB_B].bounds[0]
# The toy boxes and runs are drawn in degrees, so once projected to metres a
# box's edge and a run along a parallel are straight only to within about a
# centimetre over these distances. Lengths split at a toy boundary are checked
# to 10 cm; the shapes laid out in metres, further down, are checked exactly.
SPLIT_KM = 1e-4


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


def test_per_suburb_credits_the_length_inside_each_suburb(computed):
    per_suburb = computed.per_suburb

    # Every suburb has a row, visited or not, most-run first.
    assert list(per_suburb.index) == [SUBURB_A, SUBURB_B, SUBURB_C]
    assert list(per_suburb["runs"]) == [2, 1, 0]
    a, b, c = per_suburb["km"]
    # The segments that leave A and enter B are split at the boundary.
    assert a == pytest.approx(
        path_km([IN_A[0], A_EAST]) + path_km([IN_A[1], A_EAST]), abs=SPLIT_KM
    )
    assert b == pytest.approx(path_km([B_WEST, IN_B[-1]]), abs=SPLIT_KM)
    assert c == 0.0
    assert per_suburb.loc[SUBURB_A, "first_run"] == RUN_1.start
    assert pd.isna(per_suburb.loc[SUBURB_C, "first_run"])


def test_entry_order_follows_the_run_not_the_alphabet():
    backwards = make_run(utc(2026, 11, 1), on_toy_lat(*reversed(IN_B), *reversed(IN_A)))

    result = progress.compute([backwards], toy_suburbs())

    assert result.per_run["suburbs"][0] == [SUBURB_B, SUBURB_A]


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
        "Visits:    a run visits every suburb its route goes inside",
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
        path_km([A_EAST, *IN_A, A_EAST]) + 2 * path_km([IN_A[1], A_EAST]), abs=SPLIT_KM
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


# --- A run is a line ---------------------------------------------------------
# Suburbs and runs laid out in metres (builders.from_metres), so the length
# of route inside each suburb is known exactly. Every box spans y = 0 to 1000.

SHAPES = metre_boxes(
    NARROW=(0, 0, 30, 1000),
    CORNER=(1000, 0, 2000, 1000),
    TOUCHED=(3000, 0, 4000, 1000),
    WEST=(5000, 0, 6000, 1000),
    EAST=(6000, 0, 7000, 1000),
    # Two suburbs overlapping between x = 8050 and 8100, as two polygons
    # simplified one at a time would.
    LEFT=(8000, 0, 8100, 1000),
    RIGHT=(8050, 0, 8150, 1000),
)


def metre_run(*xy, day=1):
    return make_run(utc(2026, 11, day), from_metres(*xy))


def km_in(result, suburb):
    return result.per_suburb.loc[suburb, "km"]


def test_a_straight_line_across_a_narrow_suburb_counts_with_no_point_inside():
    run = metre_run((-200, 500), (230, 500))

    result = progress.compute([run], SHAPES)

    assert [boundaries.suburb_containing(*point, SHAPES) for point in run.coords] == [
        None,
        None,
    ]
    assert result.per_run["suburbs"][0] == ["NARROW"]
    assert result.per_suburb.loc["NARROW", "runs"] == 1
    assert km_in(result, "NARROW") == pytest.approx(0.030, abs=1e-9)


def test_a_corner_clip_counts_for_the_length_inside():
    # The line y = x - 50 cuts the corner at (1000, 1000) from (1000, 950) to
    # (1050, 1000); neither trackpoint is inside.
    run = metre_run((950, 900), (1100, 1050))

    result = progress.compute([run], SHAPES)

    assert result.per_run["suburbs"][0] == ["CORNER"]
    assert km_in(result, "CORNER") == pytest.approx(50 * 2**0.5 / 1000, abs=1e-9)


@pytest.mark.parametrize(
    "turn",
    [
        pytest.param((3000, 1000), id="at a corner"),
        pytest.param((3000, 500), id="on an edge"),
    ],
)
def test_touching_a_suburb_without_going_inside_is_not_a_visit(turn):
    x, y = turn
    run = metre_run((x - 100, y - 100), turn, (x - 100, y + 100))

    result = progress.compute([run], SHAPES)

    assert result.per_run["suburbs"][0] == []
    assert result.per_suburb.loc["TOUCHED", "runs"] == 0
    assert km_in(result, "TOUCHED") == 0.0


def test_a_run_along_a_shared_boundary_visits_both_and_splits_the_length():
    # Exactly along x = 6000, the edge WEST and EAST share.
    run = metre_run((6000, 0), (6000, 1000))

    result = progress.compute([run], SHAPES)

    assert sorted(result.per_run["suburbs"][0]) == ["EAST", "WEST"]
    assert result.per_suburb.loc[["WEST", "EAST"], "runs"].tolist() == [1, 1]
    assert km_in(result, "WEST") == pytest.approx(0.5, abs=1e-9)
    assert km_in(result, "EAST") == pytest.approx(0.5, abs=1e-9)
    assert result.per_suburb["km"].sum() == pytest.approx(result.total_km, abs=1e-9)


def test_where_two_suburbs_overlap_the_length_is_split_between_them():
    run = metre_run((7950, 500), (8200, 500))

    result = progress.compute([run], SHAPES)

    # 50 m in LEFT only, 50 m in both, 50 m in RIGHT only.
    assert km_in(result, "LEFT") == pytest.approx(0.075, abs=1e-9)
    assert km_in(result, "RIGHT") == pytest.approx(0.075, abs=1e-9)


def test_entry_order_within_a_single_segment_follows_the_run():
    # One segment through CORNER and then NARROW, heading west.
    run = metre_run((1500, 500), (-200, 500))

    result = progress.compute([run], SHAPES)

    assert result.per_run["suburbs"][0] == ["CORNER", "NARROW"]
    assert km_in(result, "CORNER") == pytest.approx(0.5, abs=1e-9)


def test_a_route_run_there_and_back_counts_its_length_twice_and_its_run_once():
    run = metre_run((-200, 500), (230, 500), (-200, 500))

    result = progress.compute([run], SHAPES)

    assert result.per_run["suburbs"][0] == ["NARROW"]
    assert result.per_suburb.loc["NARROW", "runs"] == 1
    assert km_in(result, "NARROW") == pytest.approx(0.060, abs=1e-9)


def test_a_run_of_one_trackpoint_has_no_length_and_visits_nothing():
    run = metre_run((15, 500))

    result = progress.compute([run], SHAPES)

    assert result.per_run["km"][0] == 0.0
    assert result.per_run["suburbs"][0] == []
    assert result.suburbs_visited == 0


def test_suburb_totals_are_the_route_length_inside_melbourne():
    # Through every shape, including the shared edge and the overlap, and out
    # into open ground between them.
    runs = [
        metre_run((-200, 500), (1500, 500), (1500, 1200), (2900, 1100), day=1),
        metre_run((3000, 1000), (6000, 1000), (6000, 0), (8200, 300), day=2),
        metre_run((8200, 300), (-100, 900), day=3),
    ]

    result = progress.compute(runs, SHAPES)

    # Independently: each segment against the union of every shape.
    melbourne = shapely.union_all(SHAPES.to_crs(METRIC_CRS).geometry.to_numpy())
    segments = [segment for run in runs for segment in metric_segments(run.coords)]
    route_m = sum(segment.length for segment in segments)
    inside_m = sum(segment.intersection(melbourne).length for segment in segments)

    assert result.per_suburb["km"].sum() == pytest.approx(inside_m / 1000, abs=1e-9)
    assert result.total_km == pytest.approx(route_m / 1000, abs=1e-9)
    assert result.visits["km"].sum() == pytest.approx(inside_m / 1000, abs=1e-9)
