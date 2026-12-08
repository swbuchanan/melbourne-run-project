"""Finding where a run leaves the street graph, on a toy block laid out in metres.

The block is a 1000 m by 600 m ring of streets with its south-west corner at
the builders' metre origin. Runs are given in metres too, so every expected
length can be worked out by hand.
"""

import pytest
import shapely
from builders import (
    METRIC_CRS,
    METRIC_ORIGIN_LATLON,
    from_metres,
    metre_graph,
    to_metric,
)
from shapely.geometry import box

from melbourne_run import map_matching
from melbourne_run.map_matching import (
    MIN_STRETCH_M,
    OFF_NETWORK_M,
    SAMPLE_SPACING_M,
    NetworkIndex,
    off_network_stretches,
    project_coords,
)

RING_NODES = {
    1: (0, 0),
    2: (500, 0),
    3: (1000, 0),
    4: (1000, 600),
    5: (500, 600),
    6: (0, 600),
}
RING_WAYS = {101: [1, 2, 3], 102: [3, 4], 103: [4, 5, 6], 104: [6, 1]}


@pytest.fixture(scope="module")
def network():
    return NetworkIndex(metre_graph(RING_NODES, RING_WAYS))


def run_line(*xy):
    return project_coords(from_metres(*xy))


def stretches(line, network, within=None):
    found, _ = off_network_stretches("run", line, network, within)
    return found


def metric_box(west, south, east, north):
    """A box given in metres from the origin, in the runs' projection."""
    x, y = to_metric([METRIC_ORIGIN_LATLON])[0]
    return box(x + west, y + south, x + east, y + north)


def test_the_tests_lay_out_runs_in_the_matching_projection():
    assert METRIC_CRS == map_matching.PROJECTED_CRS


def test_thresholds_are_ordered():
    assert SAMPLE_SPACING_M < map_matching.REJOIN_TOLERANCE_M < MIN_STRETCH_M
    assert map_matching.REJOIN_TOLERANCE_M < 2 * OFF_NETWORK_M


def test_distances_to_the_nearest_edge(network):
    line = run_line((500, 0), (500, 100), (500, 300), (1100, 300))

    distances = network.distances(shapely.points(line.coords))

    assert distances == pytest.approx([0, 100, 300, 100], abs=0.5)


def test_a_run_along_the_streets_has_no_stretch(network):
    # Up to 20 m either side of the street, as on a footpath with GPS error.
    line = run_line((0, 10), (250, -20), (500, 15), (750, -20), (1000, 5))

    assert stretches(line, network) == []


def test_a_run_across_the_block_is_one_stretch(network):
    line = run_line((500, 0), (500, 600))

    (stretch,) = stretches(line, network)

    # Off the network wherever it is more than 30 m from both streets.
    assert stretch.length_m == pytest.approx(600 - 2 * OFF_NETWORK_M, abs=10)
    assert stretch.max_offset_m == pytest.approx(300, abs=1)
    assert stretch.run_id == "run"
    assert stretch.midpoint.distance(line.interpolate(300)) < 1


def test_a_gps_spike_is_too_short_to_report(network):
    # Out to 50 m and back: only 2 x 20 m of it is beyond 30 m.
    line = run_line((495, 0), (500, 50), (505, 0))

    assert stretches(line, network) == []


def test_a_detour_just_long_enough_is_reported(network):
    line = run_line((400, 0), (400, 100), (600, 100), (600, 0))

    (stretch,) = stretches(line, network)

    # 70 m up, 200 m across, 70 m down, all beyond 30 m.
    assert stretch.length_m == pytest.approx(70 + 200 + 70, abs=10)


def test_flicker_across_the_threshold_does_not_split_a_stretch(network):
    # 40 m from the street, dipping to 25 m for a few metres.
    line = run_line((100, 40), (400, 40), (402, 25), (404, 40), (700, 40))

    (stretch,) = stretches(line, network)

    assert stretch.length_m == pytest.approx(line.length, abs=SAMPLE_SPACING_M)


def test_crossing_a_street_splits_a_stretch():
    # The ring with a street across its middle, at 300 m north.
    graph = metre_graph(
        {**RING_NODES, 7: (0, 300), 8: (1000, 300)}, {**RING_WAYS, 105: [7, 8]}
    )
    line = run_line((500, 0), (500, 600))

    first, second = stretches(line, NetworkIndex(graph))

    for stretch in (first, second):
        assert stretch.length_m == pytest.approx(300 - 2 * OFF_NETWORK_M, abs=10)
        assert stretch.max_offset_m == pytest.approx(150, abs=1)


def test_only_the_part_inside_the_graph_area_is_checked(network):
    line = run_line((500, 0), (500, 600))
    lower_half = metric_box(-100, -100, 1100, 300)

    (stretch,), checked = off_network_stretches("run", line, network, lower_half)

    assert stretch.length_m == pytest.approx(300 - OFF_NETWORK_M, abs=10)
    assert checked == pytest.approx(300, abs=SAMPLE_SPACING_M)


def test_a_run_outside_the_graph_area_is_not_checked(network):
    line = run_line((2000, 0), (2000, 600))

    found, checked = off_network_stretches(
        "run", line, network, metric_box(-100, -100, 1100, 700)
    )

    assert found == []
    assert checked == 0


def test_the_whole_line_is_checked_without_an_area(network):
    line = run_line((0, 0), (500, 0), (500, 600))

    _, checked = off_network_stretches("run", line, network)

    assert checked == pytest.approx(1100, abs=1)


def test_a_zero_length_run_has_nothing_to_check(network):
    assert off_network_stretches("run", run_line((5, 5), (5, 5)), network) == (
        [],
        0.0,
    )


def test_an_empty_graph_is_refused():
    with pytest.raises(ValueError, match="no edges"):
        NetworkIndex(metre_graph({1: (0, 0)}, {}))
