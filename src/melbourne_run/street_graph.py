"""Route-planning street graph for the suburbs explored so far.

The graph is OpenStreetMap's walk network, plus the shared paths and
pedestrian plazas osmnx's walk filter leaves out, and nothing else (see
ROADMAP.md Phase 2): pulled via osmnx as a single combined fetch over the
union of the requested suburbs' boundary polygons, cached to
``data/street_graph.graphml`` (gitignored, cheap to rebuild), then pruned to
its largest connected component. Caching is all-or-nothing on the exact
suburb list and filters: fetching a different list re-fetches the whole
combined area, since a per-suburb fetch is what caused disconnected
duplicate nodes at suburb seams.

There are no local corrections. Where the real world and OSM disagree, the
fix belongs in OpenStreetMap itself; ``melbourne-run osm-gaps``
(:mod:`melbourne_run.osm_gaps`) lists the places the runs suggest one, for
the owner to check and submit by hand.

:func:`build_graph` is what Phase 4 should use.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import networkx as nx
import osmnx as ox
from osmnx import _overpass

from . import boundaries, overpass, paths

# Set before any osmnx call, so the cache is shared whatever the current
# directory is, instead of landing in a new cache/ next to each caller.
ox.settings.cache_folder = paths.OSMNX_CACHE_DIR

# osmnx's "walk" network excludes motorways/trunk roads and keeps everything
# else a pedestrian can legally use - residential and tertiary streets,
# footways, paths, steps, living streets, service lanes, etc. That matches
# "run every street". The network type also makes osmnx add every edge in
# both directions, oneway tags or not, so it is kept alongside the filters.
NETWORK_TYPE = "walk"

# The graph's ways are what any one of these Overpass way filters selects,
# fetched over the same polygon and merged into one graph.
#
# The first is osmnx's own walk filter, read from osmnx so that it never
# drifts from it. It drops two kinds of way people do walk on, which the
# other two add back (the owner's call, 2026-12-08; see ROADMAP.md):
#
# * every highway=cycleway, including Victoria's shared paths, most of which
#   OSM already tags foot=designated or foot=yes. A cycleway is admitted
#   unless its tags keep walkers off it;
# * every way mapped with area=yes, including pedestrian plazas. A
#   highway=pedestrian area is admitted, as the ring of its outline, which
#   joins the streets and paths that meet the plaza's edge.
#
# Every other way the walk filter excludes stays excluded, area=yes footways
# and service areas included.
OSMNX_WALK_FILTER = _overpass._get_network_filter(NETWORK_TYPE)
# foot=* values that keep walkers off a way: use_sidepath means walkers must
# take a separate path beside it.
FOOT_PROHIBITED = "^(no|private|use_sidepath)$"
SHARED_PATH_FILTER = (
    '["highway"~"^cycleway$"]["area"!~"yes"]["access"!~"private"]'
    f'["foot"!~"{FOOT_PROHIBITED}"]'
)
PLAZA_FILTER = (
    '["highway"~"^pedestrian$"]["area"~"^yes$"]["access"!~"private"]'
    f'["foot"!~"{FOOT_PROHIBITED}"]'
)
WAY_FILTERS = (OSMNX_WALK_FILTER, SHARED_PATH_FILTER, PLAZA_FILTER)

# Metres to buffer the unioned suburb polygon by before fetching. Unioning
# suburb polygons removes the internal seams that used to fragment the graph
# (see ROADMAP.md), but the *outer* edge of the combined area is still a hard
# clip boundary like any single-place fetch - this buffer, plus
# truncate_by_edge=True below, keeps streets near that outer edge intact.
UNION_BUFFER_METERS = 75
PROJECTED_CRS = "EPSG:7855"  # GDA2020 / MGA zone 55 - metres, suits Melbourne.

GRAPHML_FILENAME = "street_graph.graphml"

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


def suburbs_polygon(suburbs: list[str], data_dir: Path | str = paths.DATA_DIR):
    """The union of ``suburbs``' boundary polygons, in EPSG:4326, unbuffered.

    This is the area the graph for ``suburbs`` is complete over: the fetch
    reaches :data:`UNION_BUFFER_METERS` beyond it.
    """
    all_suburbs = boundaries.load_suburbs(data_dir=Path(data_dir))
    requested = {suburb.upper() for suburb in suburbs}

    selected = all_suburbs[all_suburbs[boundaries.SUBURB_NAME_COLUMN].isin(requested)]
    missing = requested - set(selected[boundaries.SUBURB_NAME_COLUMN])
    if missing:
        raise ValueError(
            f"Unknown suburb(s), not found in boundaries data: {sorted(missing)}"
        )
    return selected.union_all()


def fetch_polygon(suburbs: list[str], data_dir: Path | str = paths.DATA_DIR):
    """The polygon the graph for ``suburbs`` is fetched over, in EPSG:4326.

    :func:`suburbs_polygon` buffered by :data:`UNION_BUFFER_METERS`.
    """
    return (
        gpd.GeoSeries([suburbs_polygon(suburbs, data_dir)], crs="EPSG:4326")
        .to_crs(PROJECTED_CRS)
        .buffer(UNION_BUFFER_METERS)
        .to_crs("EPSG:4326")
        .iloc[0]
    )


def _fetch_combined_graph(polygon) -> nx.MultiDiGraph:
    return overpass.fetch(
        lambda: ox.graph_from_polygon(
            polygon,
            network_type=NETWORK_TYPE,
            custom_filter=list(WAY_FILTERS),
            simplify=True,
            retain_all=True,
            truncate_by_edge=True,
        )
    )


def _cached_suburb_set(graph: nx.MultiDiGraph) -> list[str]:
    raw = graph.graph.get("suburb_set")
    return sorted(json.loads(raw)) if raw else []


def _cached_way_filters(graph: nx.MultiDiGraph) -> list[str]:
    """The filters ``graph`` was fetched with; none for a graph that predates them."""
    raw = graph.graph.get("way_filters")
    return json.loads(raw) if raw else []


def fetch_base_graph(
    suburbs: list[str],
    data_dir: Path | str = paths.DATA_DIR,
) -> nx.MultiDiGraph:
    """Return the walking graph covering ``suburbs`` as a single combined fetch.

    All of ``suburbs`` are unioned into one boundary polygon and fetched from
    OpenStreetMap in one call, so streets crossing a suburb line share a
    single node instead of fragmenting into disconnected duplicates. Caching
    is all-or-nothing on the exact suburb list and :data:`WAY_FILTERS`: when
    both are unchanged the cached graph at ``data_dir/street_graph.graphml``
    is returned, any change re-fetches the whole combined area.
    """
    data_dir = Path(data_dir)
    graphml_path = data_dir / GRAPHML_FILENAME
    requested = sorted({suburb.upper() for suburb in suburbs})

    if graphml_path.exists():
        cached = ox.load_graphml(graphml_path)
        if _cached_suburb_set(cached) == requested and _cached_way_filters(
            cached
        ) == list(WAY_FILTERS):
            return cached

    polygon = fetch_polygon(requested, data_dir=data_dir)
    print(f"Fetching combined walking graph for {len(requested)} suburb(s) from OSM...")
    graph = _fetch_combined_graph(polygon)
    graph.graph["suburb_set"] = json.dumps(requested)
    graph.graph["way_filters"] = json.dumps(list(WAY_FILTERS))
    graph.graph["crs"] = "epsg:4326"
    print(
        f"Fetched {graph.number_of_nodes():,} nodes, {graph.number_of_edges():,} edges."
    )

    data_dir.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(graph, graphml_path)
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
    genuine gap in OpenStreetMap (a missing footbridge, a path that never
    joins the street it meets) or just a real-world dead end.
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
        "kept only the largest for route planning. `melbourne-run osm-gaps` "
        "lists the ones the runs cross:"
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
) -> nx.MultiDiGraph:
    """The walking graph for ``suburbs`` - the graph Phase 4 routes on.

    Only the largest connected component is returned; smaller ones are
    dropped (and reported) since they can't be routed to/from anyway.
    """
    graph = fetch_base_graph(suburbs, data_dir=data_dir)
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
