"""Route-planning street graph for the suburbs explored so far.

Two layers, kept separate on purpose (see ROADMAP.md Phase 2):

- A regenerable **base graph** pulled from OpenStreetMap via osmnx as a
  single combined fetch over the union of the requested suburbs' boundary
  polygons, cached to ``data/street_graph.graphml`` (gitignored, cheap to
  rebuild). Caching is all-or-nothing on the exact suburb list: fetching a
  different list re-fetches the whole combined area, since a per-suburb
  fetch is what caused disconnected duplicate nodes at suburb seams.
- A small hand-maintained **overrides** CSV (``graph_overrides.csv`` at the
  repo root, git-tracked) for real-world corrections - closed paths, missing
  connections - that don't show up in OSM data.

:func:`build_graph` combines the two, keeps only the largest connected
component, and is what Phases 3-4 should use.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import networkx as nx
import osmnx as ox
import pandas as pd

from . import boundaries, paths

# Set before any osmnx call, so the cache is shared whatever the current
# directory is, instead of landing in a new cache/ next to each caller.
ox.settings.cache_folder = paths.OSMNX_CACHE_DIR

# osmnx's "walk" network already excludes motorways/trunk roads and keeps
# everything a pedestrian can legally use - residential and tertiary streets,
# footways, paths, steps, living streets, service lanes, etc. That matches
# "run every street," so no extra highway-type filtering is applied on top.
NETWORK_TYPE = "walk"

# Metres to buffer the unioned suburb polygon by before fetching. Unioning
# suburb polygons removes the internal seams that used to fragment the graph
# (see ROADMAP.md), but the *outer* edge of the combined area is still a hard
# clip boundary like any single-place fetch - this buffer, plus
# truncate_by_edge=True below, keeps streets near that outer edge intact.
UNION_BUFFER_METERS = 75
PROJECTED_CRS = "EPSG:7855"  # GDA2020 / MGA zone 55 - metres, suits Melbourne.

GRAPHML_FILENAME = "street_graph.graphml"
# The notebooks append rows through this name.
DEFAULT_OVERRIDES_PATH = paths.GRAPH_OVERRIDES_CSV

OVERRIDE_COLUMNS = ["action", "node_a", "node_b", "lat", "lon", "reason", "date"]
REMOVE_ACTIONS = {"remove_edge", "close_path"}
ADD_ACTIONS = {"add_edge"}
OVERRIDE_ACTIONS = REMOVE_ACTIONS | ADD_ACTIONS

# Every Vicmap locality whose polygon intersects a 10km circle centered on
# Southbank's centroid (see boundaries.load_suburbs), nearest first. A
# hardcoded starter list for exercising route-plotting and graph creation on
# a realistic chunk of the metro area - not the project's actual suburb
# scope, which is still the full README goal. Regenerate with:
#
#   suburbs_m = boundaries.load_suburbs().to_crs("EPSG:7855")
#   center = suburbs_m.loc[suburbs_m["LOCALITY_NAME"] == "SOUTHBANK", "geometry"].iloc[0].centroid
#   within = suburbs_m[suburbs_m.geometry.intersects(center.buffer(10_000))]
SUBURBS_WITHIN_10KM_OF_SOUTHBANK = [
    "SOUTHBANK",
    "SOUTH MELBOURNE",
    "SOUTH WHARF",
    "MELBOURNE",
    "DOCKLANDS",
    "ALBERT PARK",
    "PORT MELBOURNE",
    "EAST MELBOURNE",
    "SOUTH YARRA",
    "WEST MELBOURNE",
    "MIDDLE PARK",
    "CARLTON",
    "FITZROY",
    "NORTH MELBOURNE",
    "CREMORNE",
    "RICHMOND",
    "COLLINGWOOD",
    "PARKVILLE",
    "PRAHRAN",
    "ST KILDA",
    "ABBOTSFORD",
    "ST KILDA WEST",
    "WINDSOR",
    "KENSINGTON",
    "CARLTON NORTH",
    "FITZROY NORTH",
    "BURNLEY",
    "TOORAK",
    "KEW",
    "CLIFTON HILL",
    "ST KILDA EAST",
    "PRINCES HILL",
    "FLEMINGTON",
    "HAWTHORN",
    "TRAVANCORE",
    "FAIRFIELD",
    "YARRAVILLE",
    "SPOTSWOOD",
    "FOOTSCRAY",
    "BALACLAVA",
    "ARMADALE",
    "BRUNSWICK",
    "BRUNSWICK EAST",
    "ELWOOD",
    "NORTHCOTE",
    "BRUNSWICK WEST",
    "ASCOT VALE",
    "WILLIAMSTOWN",
    "CAULFIELD NORTH",
    "NEWPORT",
    "SEDDON",
    "RIPPONLEA",
    "MOONEE PONDS",
    "KOOYONG",
    "MALVERN",
    "ELSTERNWICK",
    "MARIBYRNONG",
    "ALPHINGTON",
    "BRIGHTON",
    "KINGSVILLE",
    "SOUTH KINGSVILLE",
    "HAWTHORN EAST",
    "WEST FOOTSCRAY",
    "WILLIAMSTOWN NORTH",
    "KEW EAST",
    "THORNBURY",
    "GLEN IRIS",
    "CAULFIELD",
    "COBURG",
    "ESSENDON",
    "MALVERN EAST",
    "MAIDSTONE",
    "CAULFIELD SOUTH",
    "IVANHOE",
    "PASCOE VALE SOUTH",
    "CAMBERWELL",
    "ALTONA NORTH",
    "CANTERBURY",
    "ABERFELDIE",
    "PRESTON",
    "CAULFIELD EAST",
    "GARDENVALE",
    "DEEPDENE",
    "BALWYN",
    "BRIGHTON EAST",
    "TOTTENHAM",
    "ALTONA",
    "BROOKLYN",
    "BALWYN NORTH",
    "BRAYBROOK",
    "STRATHMORE",
    "GLEN HUNTLY",
    "IVANHOE EAST",
    "ESSENDON WEST",
    "ASHBURTON",
    "CARNEGIE",
    "AVONDALE HEIGHTS",
    "BELLFIELD (GREATER MELBOURNE)",
]


def _union_suburb_polygon(suburbs: list[str], data_dir: Path):
    """Dissolve ``suburbs``' boundary polygons into one buffered polygon."""
    all_suburbs = boundaries.load_suburbs(data_dir=data_dir)
    requested = {suburb.upper() for suburb in suburbs}

    selected = all_suburbs[all_suburbs[boundaries.SUBURB_NAME_COLUMN].isin(requested)]
    missing = requested - set(selected[boundaries.SUBURB_NAME_COLUMN])
    if missing:
        raise ValueError(
            f"Unknown suburb(s), not found in boundaries data: {sorted(missing)}"
        )

    unioned = selected.union_all()
    buffered = (
        gpd.GeoSeries([unioned], crs="EPSG:4326")
        .to_crs(PROJECTED_CRS)
        .buffer(UNION_BUFFER_METERS)
        .to_crs("EPSG:4326")
        .iloc[0]
    )
    return buffered


def _fetch_combined_graph(polygon) -> nx.MultiDiGraph:
    return ox.graph_from_polygon(
        polygon,
        network_type=NETWORK_TYPE,
        simplify=True,
        retain_all=True,
        truncate_by_edge=True,
    )


def _cached_suburb_set(graph: nx.MultiDiGraph) -> list[str]:
    raw = graph.graph.get("suburb_set")
    return sorted(json.loads(raw)) if raw else []


def fetch_base_graph(
    suburbs: list[str],
    data_dir: Path | str = paths.DATA_DIR,
) -> nx.MultiDiGraph:
    """Return the walk network covering ``suburbs`` as a single combined fetch.

    All of ``suburbs`` are unioned into one boundary polygon and fetched from
    OpenStreetMap in one call, so streets crossing a suburb line share a
    single node instead of fragmenting into disconnected duplicates. Caching
    is all-or-nothing on the exact suburb list: an unchanged list returns the
    cached graph at ``data_dir/street_graph.graphml``, any change re-fetches
    the whole combined area.
    """
    data_dir = Path(data_dir)
    graphml_path = data_dir / GRAPHML_FILENAME
    requested = sorted({suburb.upper() for suburb in suburbs})

    if graphml_path.exists():
        cached = ox.load_graphml(graphml_path)
        if _cached_suburb_set(cached) == requested:
            return cached

    polygon = _union_suburb_polygon(requested, data_dir=data_dir)
    print(f"Fetching combined walk network for {len(requested)} suburb(s) from OSM...")
    graph = _fetch_combined_graph(polygon)
    graph.graph["suburb_set"] = json.dumps(requested)
    graph.graph["crs"] = "epsg:4326"
    print(
        f"Fetched {graph.number_of_nodes():,} nodes, {graph.number_of_edges():,} edges."
    )

    data_dir.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(graph, graphml_path)
    return graph


def _parse_node_id(value):
    """OSM node ids are ints; hand-added nodes may use a plain string label."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value)


def load_overrides(overrides_path: Path | str = DEFAULT_OVERRIDES_PATH) -> pd.DataFrame:
    overrides_path = Path(overrides_path)
    if not overrides_path.exists():
        return pd.DataFrame(columns=OVERRIDE_COLUMNS)
    return pd.read_csv(overrides_path)


def _remove_edges(graph: nx.MultiDiGraph, node_a, node_b, overrides_path) -> None:
    removed_any = False
    for u, v in ((node_a, node_b), (node_b, node_a)):
        if not graph.has_edge(u, v):
            continue
        for key in list(graph[u][v]):
            graph.remove_edge(u, v, key)
            removed_any = True

    if not removed_any:
        print(
            f"Override in {overrides_path}: no edge between {node_a} and {node_b} "
            "to remove - skipping."
        )


def _add_edge(graph: nx.MultiDiGraph, row, overrides_path) -> None:
    node_a, node_b = _parse_node_id(row["node_a"]), _parse_node_id(row["node_b"])
    lat, lon = row.get("lat"), row.get("lon")
    has_coords = pd.notna(lat) and pd.notna(lon)

    for node in (node_a, node_b):
        if node in graph:
            continue
        if not has_coords:
            print(
                f"Override in {overrides_path}: node {node} isn't in the graph and "
                "no lat/lon was given to create it - skipping this row."
            )
            return
        graph.add_node(
            node, y=float(lat), x=float(lon), street_count=1, highway="user_added"
        )

    length_m = ox.distance.great_circle(
        graph.nodes[node_a]["y"],
        graph.nodes[node_a]["x"],
        graph.nodes[node_b]["y"],
        graph.nodes[node_b]["x"],
    )
    edge_data = {
        "highway": "user_added",
        "oneway": False,
        "length": length_m,
        "reason": row.get("reason"),
    }
    graph.add_edge(node_a, node_b, **edge_data)
    graph.add_edge(node_b, node_a, **edge_data)


def apply_overrides(
    graph: nx.MultiDiGraph,
    overrides_path: Path | str = DEFAULT_OVERRIDES_PATH,
) -> nx.MultiDiGraph:
    """Apply hand-maintained corrections from ``overrides_path`` to ``graph``.

    Reads a CSV of ``action`` (``add_edge`` / ``remove_edge`` / ``close_path``),
    ``node_a``, ``node_b``, optional ``lat``/``lon`` (to create a node that
    isn't in the OSM data yet), ``reason`` and ``date``. A missing file means
    no overrides have been recorded yet, so ``graph`` is returned unmodified.
    Edges are treated as bidirectional, matching how a runner can use a path
    in either direction. Rows referencing nodes that can't be resolved are
    skipped with a printed warning rather than failing the whole build.
    """
    overrides_path = Path(overrides_path)
    overrides = load_overrides(overrides_path)
    graph = graph.copy()

    for _, row in overrides.iterrows():
        action = row["action"]
        if action not in OVERRIDE_ACTIONS:
            raise ValueError(
                f"Unknown override action {action!r} in {overrides_path}. "
                f"Expected one of {sorted(OVERRIDE_ACTIONS)}."
            )

        if action in REMOVE_ACTIONS:
            _remove_edges(
                graph,
                _parse_node_id(row["node_a"]),
                _parse_node_id(row["node_b"]),
                overrides_path,
            )
        else:
            _add_edge(graph, row, overrides_path)

    return graph


# How many dropped components build_graph lists, largest first. A metro-sized
# graph drops over a thousand, almost all a few nodes each.
REPORTED_COMPONENTS = 10


def _summarize_component(graph: nx.MultiDiGraph, component: set) -> dict:
    lats = [graph.nodes[n]["y"] for n in component]
    lons = [graph.nodes[n]["x"] for n in component]
    sample_node = next(iter(component))
    return {
        "node_count": len(component),
        "centroid_lat": sum(lats) / len(lats),
        "centroid_lon": sum(lons) / len(lons),
        "sample_node": sample_node,
        "sample_lat": graph.nodes[sample_node]["y"],
        "sample_lon": graph.nodes[sample_node]["x"],
    }


def prune_to_largest_component(
    graph: nx.MultiDiGraph,
) -> tuple[nx.MultiDiGraph, list[dict]]:
    """Keep only the largest weakly-connected component of ``graph``.

    Returns ``(pruned_graph, dropped)`` where ``dropped`` summarizes every
    other component (node count, centroid, a sample node) - a node you can't
    route to or from is useless for route planning anyway, but the summaries
    are enough to look a dropped pocket up on a map and decide whether it's a
    genuine gap worth a ``graph_overrides.csv`` row (a missing footbridge, a
    closed-off shortcut) or just a real-world dead end.
    """
    components = sorted(nx.weakly_connected_components(graph), key=len, reverse=True)
    if not components:
        return graph.copy(), []

    largest, *rest = components
    dropped = [_summarize_component(graph, component) for component in rest]
    pruned = graph.subgraph(largest).copy()
    return pruned, dropped


def _report_dropped_components(dropped: list[dict]) -> None:
    if not dropped:
        print("Graph is fully connected - no components dropped.")
        return
    total = sum(d["node_count"] for d in dropped)
    print(
        f"Dropped {len(dropped)} disconnected component(s) ({total:,} node(s) total) - "
        "kept only the largest for route planning. Inspect these and add "
        "graph_overrides.csv rows for genuine gaps:"
    )
    for i, d in enumerate(dropped[:REPORTED_COMPONENTS]):
        print(
            f"  component {i}: {d['node_count']:,} node(s), centroid "
            f"({d['centroid_lat']:.5f}, {d['centroid_lon']:.5f}), sample node "
            f"{d['sample_node']} at ({d['sample_lat']:.5f}, {d['sample_lon']:.5f})"
        )
    if len(dropped) > REPORTED_COMPONENTS:
        print(f"  ...and {len(dropped) - REPORTED_COMPONENTS:,} smaller one(s).")


def build_graph(
    suburbs: list[str],
    data_dir: Path | str = paths.DATA_DIR,
    overrides_path: Path | str = DEFAULT_OVERRIDES_PATH,
) -> nx.MultiDiGraph:
    """Base OSM graph for ``suburbs`` plus hand-edited overrides - the graph Phases 3-4 use.

    Only the largest connected component is returned; smaller ones are
    dropped (and reported) since they can't be routed to/from anyway.
    """
    graph = fetch_base_graph(suburbs, data_dir=data_dir)
    graph = apply_overrides(graph, overrides_path=overrides_path)
    graph, dropped = prune_to_largest_component(graph)
    _report_dropped_components(dropped)
    return graph


if __name__ == "__main__":
    import sys

    suburb_args = sys.argv[1:]
    if not suburb_args:
        raise SystemExit(
            "Usage: python -m melbourne_run.street_graph SUBURB [SUBURB ...]\n"
            "Example: python -m melbourne_run.street_graph Southbank 'South Yarra'"
        )

    built_graph = build_graph(suburb_args)
    print(
        f"{built_graph.number_of_nodes():,} nodes, {built_graph.number_of_edges():,} edges."
    )
