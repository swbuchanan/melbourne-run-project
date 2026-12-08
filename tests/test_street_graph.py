"""Component pruning, the graph cache and the fetch polygon, on toy graphs.

Nothing here reaches OpenStreetMap: the fetch is replaced by a function that
fails the test if it is ever called.
"""

import json

import networkx as nx
import osmnx as ox
import pytest
from builders import toy_suburbs
from osmnx import _overpass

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
    graph.graph["way_filters"] = json.dumps(list(street_graph.WAY_FILTERS))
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


def test_build_graph_is_the_cached_fetch_pruned(cached_data_dir, no_network, capsys):
    base = street_graph.fetch_base_graph(
        ["SOUTHBANK", "MELBOURNE"], data_dir=cached_data_dir
    )
    base.add_node(10, y=-37.70, x=145.00, street_count=1)
    ox.save_graphml(base, cached_data_dir / street_graph.GRAPHML_FILENAME)

    result = street_graph.build_graph(
        ["SOUTHBANK", "MELBOURNE"], data_dir=cached_data_dir
    )

    assert set(result.nodes) == set(NODES)
    assert "Dropped 1 disconnected component(s)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "way_filters",
    [None, [street_graph.OSMNX_WALK_FILTER]],
    ids=["predates-filters", "other-filters"],
)
def test_a_graph_fetched_with_other_filters_is_refetched(
    graph, tmp_path, monkeypatch, way_filters
):
    toy_suburbs().to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")
    graph.graph["suburb_set"] = '["MCKINNON"]'
    if way_filters is not None:
        graph.graph["way_filters"] = json.dumps(way_filters)
    ox.save_graphml(graph, tmp_path / street_graph.GRAPHML_FILENAME)
    fetched = []

    def fetch(polygon):
        fetched.append(polygon)
        return graph.copy()

    monkeypatch.setattr(street_graph, "_fetch_combined_graph", fetch)

    street_graph.fetch_base_graph(["MCKINNON"], data_dir=tmp_path)
    street_graph.fetch_base_graph(["MCKINNON"], data_dir=tmp_path)

    assert len(fetched) == 1, "refetched once, then served from the new cache"
    cached = ox.load_graphml(tmp_path / street_graph.GRAPHML_FILENAME)
    assert street_graph._cached_way_filters(cached) == list(street_graph.WAY_FILTERS)


# --- What is fetched -------------------------------------------------------


def test_the_fetch_is_one_walking_graph_over_every_filter(monkeypatch):
    calls = []

    def graph_from_polygon(polygon, **kwargs):
        calls.append((polygon, kwargs))
        return nx.MultiDiGraph()

    monkeypatch.setattr(ox, "graph_from_polygon", graph_from_polygon)

    street_graph._fetch_combined_graph("the polygon")

    ((polygon, kwargs),) = calls
    assert polygon == "the polygon"
    assert kwargs["custom_filter"] == list(street_graph.WAY_FILTERS)
    # The walk network type keeps every edge two-way, oneway tags or not.
    assert kwargs["network_type"] == "walk"
    assert "walk" in ox.settings.bidirectional_network_types


def test_the_first_filter_is_osmnx_walk_filter_verbatim():
    assert street_graph.WAY_FILTERS[0] == _overpass._get_network_filter("walk")


def test_union_of_unknown_suburbs_raises(tmp_path):
    toy_suburbs().to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")

    with pytest.raises(ValueError, match="NOWHERE"):
        street_graph.suburbs_polygon(["MCKINNON", "NOWHERE"], tmp_path)


def test_suburbs_polygon_is_the_unbuffered_union(tmp_path):
    suburbs = toy_suburbs()
    suburbs.to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")

    polygon = street_graph.suburbs_polygon(["mckinnon", "ST KILDA"], tmp_path)

    a, b, _ = suburbs.geometry
    assert polygon.equals(a.union(b))


def test_fetch_polygon_buffers_the_requested_suburbs(tmp_path):
    suburbs = toy_suburbs()
    suburbs.to_file(tmp_path / "suburbs.geojson", driver="GeoJSON")

    polygon = street_graph.fetch_polygon(["mckinnon", "ST KILDA"], tmp_path)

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
