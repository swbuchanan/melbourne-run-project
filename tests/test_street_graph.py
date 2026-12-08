"""Graph overrides, component pruning and the graph cache, on toy graphs.

Nothing here reaches OpenStreetMap: the fetch is replaced by a function that
fails the test if it is ever called.
"""

import csv

import networkx as nx
import osmnx as ox
import pytest
from builders import TRACKED_OVERRIDES, haversine_m, toy_suburbs

from melbourne_run import street_graph

# Three nodes on a line near Southbank, as osmnx stores them (x = lon, y = lat).
NODES = {
    1: (-37.8226, 144.9648),
    2: (-37.8230, 144.9660),
    3: (-37.8240, 144.9680),
}


@pytest.fixture
def graph():
    toy = nx.MultiDiGraph(crs="epsg:4326")
    for node, (lat, lon) in NODES.items():
        toy.add_node(node, y=lat, x=lon, street_count=1)
    for u, v in ((1, 2), (2, 1), (2, 3), (3, 2)):
        toy.add_edge(u, v, highway="footway", length=1.0)
    return toy


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("the test tried to fetch from OpenStreetMap")

    monkeypatch.setattr(street_graph, "_fetch_combined_graph", refuse)
    monkeypatch.setattr(ox, "graph_from_polygon", refuse)


def write_overrides(path, *rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=street_graph.OVERRIDE_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def edges(graph, u, v):
    return list(graph.get_edge_data(u, v, default={}).values())


# --- Parsing -----------------------------------------------------------------


def test_missing_overrides_file_is_empty(tmp_path):
    overrides = street_graph.load_overrides(tmp_path / "missing.csv")

    assert overrides.empty
    assert list(overrides.columns) == street_graph.OVERRIDE_COLUMNS


def test_tracked_overrides_parse():
    overrides = street_graph.load_overrides(TRACKED_OVERRIDES)

    assert list(overrides.columns) == street_graph.OVERRIDE_COLUMNS
    assert len(overrides) == 4
    assert set(overrides["action"]) <= street_graph.OVERRIDE_ACTIONS
    for column in ("node_a", "node_b"):
        node_ids = [street_graph._parse_node_id(v) for v in overrides[column]]
        assert all(isinstance(node, int) and node > 0 for node in node_ids)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (591432788, 591432788),
        ("13686382194", 13686382194),
        (591432788.0, 591432788),  # a float column, after a blank cell
        ("footbridge-north", "footbridge-north"),
    ],
)
def test_parse_node_id(value, expected):
    parsed = street_graph._parse_node_id(value)

    assert parsed == expected
    assert type(parsed) is type(expected)


# --- Application -------------------------------------------------------------


def test_missing_file_returns_an_unmodified_copy(graph, tmp_path):
    result = street_graph.apply_overrides(graph, tmp_path / "missing.csv")

    assert result is not graph
    assert nx.utils.graphs_equal(result, graph)


def test_add_edge_between_existing_nodes(graph, tmp_path):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "add_edge", "node_a": 1, "node_b": 3, "reason": "laneway"},
    )

    result = street_graph.apply_overrides(graph, path)

    expected_length = haversine_m(*NODES[1], *NODES[3])
    for u, v in ((1, 3), (3, 1)):
        (edge,) = edges(result, u, v)
        assert edge["highway"] == "user_added"
        assert edge["oneway"] is False
        assert edge["reason"] == "laneway"
        assert edge["length"] == pytest.approx(expected_length, rel=1e-3)
    assert not graph.has_edge(1, 3), "the input graph must not be modified"


def test_add_edge_creates_a_missing_node_from_lat_lon(graph, tmp_path):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {
            "action": "add_edge",
            "node_a": 3,
            "node_b": "footbridge-north",
            "lat": -37.8250,
            "lon": 144.9700,
        },
    )

    result = street_graph.apply_overrides(graph, path)

    node = result.nodes["footbridge-north"]
    assert (node["y"], node["x"]) == (-37.8250, 144.9700)
    assert node["highway"] == "user_added"
    assert result.has_edge(3, "footbridge-north")
    assert result.has_edge("footbridge-north", 3)


def test_add_edge_to_an_unknown_node_without_lat_lon_is_skipped(
    graph, tmp_path, capsys
):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "add_edge", "node_a": 1, "node_b": 999},
    )

    result = street_graph.apply_overrides(graph, path)

    assert nx.utils.graphs_equal(result, graph)
    assert "node 999 isn't in the graph" in capsys.readouterr().out


@pytest.mark.parametrize("action", sorted(street_graph.REMOVE_ACTIONS))
def test_remove_actions_drop_both_directions_and_parallel_edges(
    action, graph, tmp_path
):
    graph.add_edge(1, 2, highway="path", length=2.0)  # a parallel edge
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": action, "node_a": 2, "node_b": 1},
    )

    result = street_graph.apply_overrides(graph, path)

    assert not result.has_edge(1, 2)
    assert not result.has_edge(2, 1)
    assert result.has_edge(2, 3)
    assert len(edges(graph, 1, 2)) == 2, "the input graph must not be modified"


def test_removing_a_missing_edge_is_skipped(graph, tmp_path, capsys):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "remove_edge", "node_a": 1, "node_b": 3},
    )

    result = street_graph.apply_overrides(graph, path)

    assert nx.utils.graphs_equal(result, graph)
    assert "no edge between 1 and 3" in capsys.readouterr().out


def test_rows_apply_in_order(graph, tmp_path):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "add_edge", "node_a": 1, "node_b": 3},
        {"action": "close_path", "node_a": 1, "node_b": 3},
    )

    result = street_graph.apply_overrides(graph, path)

    assert not result.has_edge(1, 3)


def test_unknown_action_raises(graph, tmp_path):
    path = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "reroute", "node_a": 1, "node_b": 2},
    )

    with pytest.raises(ValueError, match="Unknown override action 'reroute'"):
        street_graph.apply_overrides(graph, path)


# --- Pruning -----------------------------------------------------------------


def test_prune_keeps_the_largest_component(graph):
    graph.add_node(10, y=-37.70, x=145.00, street_count=1)
    graph.add_node(11, y=-37.72, x=145.02, street_count=1)
    graph.add_edge(10, 11)

    pruned, dropped = street_graph.prune_to_largest_component(graph)

    assert set(pruned.nodes) == {1, 2, 3}
    (pocket,) = dropped
    assert pocket["node_count"] == 2
    assert pocket["centroid_lat"] == pytest.approx(-37.71)
    assert pocket["centroid_lon"] == pytest.approx(145.01)
    assert pocket["sample_node"] in {10, 11}
    assert graph.has_node(10), "the input graph must not be modified"


def test_prune_of_a_connected_graph_drops_nothing(graph):
    pruned, dropped = street_graph.prune_to_largest_component(graph)

    assert nx.utils.graphs_equal(pruned, graph)
    assert dropped == []


def test_prune_of_an_empty_graph():
    pruned, dropped = street_graph.prune_to_largest_component(nx.MultiDiGraph())

    assert pruned.number_of_nodes() == 0
    assert dropped == []


# --- Cache and the combined build ------------------------------------------


@pytest.fixture
def cached_data_dir(graph, tmp_path):
    """A data dir whose cached graph was fetched for SOUTHBANK and MELBOURNE."""
    graph.graph["suburb_set"] = '["MELBOURNE", "SOUTHBANK"]'
    ox.save_graphml(graph, tmp_path / street_graph.GRAPHML_FILENAME)
    return tmp_path


def test_cached_suburb_set(graph):
    assert street_graph._cached_suburb_set(graph) == []
    graph.graph["suburb_set"] = '["SOUTHBANK", "MELBOURNE"]'
    assert street_graph._cached_suburb_set(graph) == ["MELBOURNE", "SOUTHBANK"]


def test_cache_hit_needs_no_network(cached_data_dir, no_network):
    # Case and order of the request do not matter.
    result = street_graph.fetch_base_graph(
        ["southbank", "Melbourne", "SOUTHBANK"], data_dir=cached_data_dir
    )

    assert set(result.nodes) == set(NODES)


def test_build_graph_applies_overrides_then_prunes(
    cached_data_dir, no_network, tmp_path, capsys
):
    overrides = write_overrides(
        tmp_path / "overrides.csv",
        {"action": "close_path", "node_a": 2, "node_b": 3},
    )

    result = street_graph.build_graph(
        ["SOUTHBANK", "MELBOURNE"], data_dir=cached_data_dir, overrides_path=overrides
    )

    assert set(result.nodes) == {1, 2}
    assert "Dropped 1 disconnected component(s)" in capsys.readouterr().out


def test_union_of_unknown_suburbs_raises(tmp_path):
    toy_suburbs().to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")

    with pytest.raises(ValueError, match="NOWHERE"):
        street_graph._union_suburb_polygon(["MCKINNON", "NOWHERE"], tmp_path)


def test_union_buffers_the_requested_suburbs(tmp_path):
    suburbs = toy_suburbs()
    suburbs.to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")

    polygon = street_graph._union_suburb_polygon(["mckinnon", "ST KILDA"], tmp_path)

    a, b, c = suburbs.geometry
    assert polygon.contains(a) and polygon.contains(b)
    assert not polygon.intersects(c)
    # The 75 m buffer reaches about 0.0007 degrees past each edge.
    west, _, _, north = polygon.bounds
    assert west == pytest.approx(144.90 - 0.00085, abs=1e-4)
    assert north == pytest.approx(-37.88 + 0.00068, abs=1e-4)


def test_the_report_lists_only_the_largest_dropped_components(capsys):
    dropped = [
        {
            "node_count": size,
            "centroid_lat": -37.7,
            "centroid_lon": 145.0,
            "sample_node": size,
            "sample_lat": -37.7,
            "sample_lon": 145.0,
        }
        for size in range(street_graph.REPORTED_COMPONENTS + 2, 0, -1)
    ]

    street_graph._report_dropped_components(dropped)

    out = capsys.readouterr().out
    assert out.count("  component ") == street_graph.REPORTED_COMPONENTS
    assert f"Dropped {len(dropped)} disconnected component(s)" in out
    assert out.endswith("  ...and 2 smaller one(s).\n")
