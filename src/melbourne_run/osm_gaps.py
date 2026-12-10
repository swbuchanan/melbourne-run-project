"""Places where the runs suggest OpenStreetMap needs a correction.

``uv run melbourne-run osm-gaps`` matches every stored run to the street
graph (:mod:`melbourne_run.map_matching`), keeps the stretches where a run
left the network, merges the ones from different runs that cover the same
place, and checks each place against OpenStreetMap data for the area:

* **no OSM way** - nothing mapped there that anyone could walk on;
* **excluded by tags** - a way is mapped there, but its tags keep it out of
  the walking graph; the way and the tags that exclude it are named;
* **disconnected** - a way the walking graph includes is mapped there, but it
  sits in a piece of the network that never joins the rest, so pruning to
  the largest component dropped it;
* **not in graph** - a way the walking graph includes is mapped there and the
  cached graph lacks it, usually because the graph predates an OSM edit.

It writes a GeoJSON of the places, a CSV list and an HTML map under
``data/osm_gaps/``, ranked by how many runs and how much distance each
affects, with openstreetmap.org links to view and edit each one. They are
for the owner to review; this module only ever reads from OpenStreetMap,
and submitting a correction is the owner's manual step. Nothing here is
tracked or published.

The OSM ways are fetched once over the same polygon the graph is fetched
over, not around each place: queries centred on where the runs went would
send the run locations, home included, to a public server.
"""

from __future__ import annotations

import csv
import html
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import folium
import geopandas as gpd
import networkx as nx
import numpy as np
import osmnx as ox
import pandas as pd
import shapely
from osmnx._errors import InsufficientResponseError
from pyproj import Transformer
from shapely.geometry import MultiLineString, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from . import overpass, paths, run_store, street_graph
from .map_matching import (
    SAMPLE_SPACING_M,
    NetworkIndex,
    Stretch,
    off_network_stretches,
    project_coords,
)
from .past_route_plotter import add_basemap
from .publish import finalise_html
from .street_graph import PROJECTED_CRS

OUTPUT_DIRNAME = "osm_gaps"
DEFAULT_OUTPUT_DIR = paths.DATA_DIR / OUTPUT_DIRNAME
GEOJSON_FILENAME = "osm_gaps.geojson"
CSV_FILENAME = "osm_gaps.csv"
MAP_FILENAME = "osm_gaps.html"
PAGE_TITLE = "Possible OpenStreetMap corrections"

# What is fetched from OSM to explain a stretch: every highway=* way, which
# is all the walking graph chooses from, plus the few other ways people walk
# or run on that carry no highway tag at all.
OSM_TAGS = {
    "highway": True,
    "leisure": ["track"],
    "man_made": ["pier"],
    "public_transport": ["platform"],
    "railway": ["platform"],
}
SEARCHED = "highway=*, leisure=track, man_made=pier or a platform"

# osmnx repeats the query polygon once per tag and element type, so the
# graph's full-resolution suburb outline (some 13,000 vertices for the
# default suburbs) makes a request body Overpass servers refuse (HTTP 413).
# The ways are fetched over an outline simplified by this much, buffered
# first by twice as much so it still contains the original: a little extra
# around the edge does no harm.
QUERY_SIMPLIFY_M = 50.0

# A mapped way within this distance of a stretch is taken to be what the run
# was on there: watch GPS error plus the width of a path or plaza. It is
# below OFF_NETWORK_M, so a way the routable graph has can never explain a
# stretch, which by definition stays further than that from all of them.
# Each part of a stretch is credited to the nearest way only, so a freeway
# beside a shared path does not claim the running done on the path.
WAY_MATCH_M = 20.0

# A place counts as explained by mapped ways when at least this share of its
# length is within WAY_MATCH_M of one; otherwise it has no OSM way.
MIN_EXPLAINED_SHARE = 0.5

# A way is listed as evidence only if it is the nearest way for at least
# this much of the place, so a street merely crossed at one end is not named.
MIN_EVIDENCE_M = 15.0

# How many ways the evidence text names, most of the place first; a long
# stretch can pass dozens. The GeoJSON lists them all.
EVIDENCE_WAYS_SHOWN = 3

# OSM ways meet at shared nodes, so a way joined to a disconnected piece
# passes through one of the piece's nodes: within this distance of it,
# allowing for rounding in the coordinates.
JOIN_TOLERANCE_M = 0.5

# Stretches from different runs, or from one run passing twice, are the same
# place when at least MERGE_MIN_SHARE of the shorter one lies within
# MERGE_DISTANCE_M of the longer: two GPS traces of the same path differ by
# about the GPS error, and partial overlap still means the same missing way.
MERGE_DISTANCE_M = 30.0
MERGE_MIN_SHARE = 0.5

# Tags quoted in the evidence text; the GeoJSON carries every tag.
EVIDENCE_TAGS = (
    "highway",
    "footway",
    "foot",
    "access",
    "bicycle",
    "area",
    "service",
    "sidewalk",
    "sidewalk:both",
    "sidewalk:left",
    "sidewalk:right",
    "leisure",
    "man_made",
    "railway",
    "public_transport",
    "name",
)

OSM_URL = "https://www.openstreetmap.org"
VIEW_ZOOM = 18
EDIT_ZOOM = 19
COORD_DECIMALS = 6

_TO_WGS84 = Transformer.from_crs(PROJECTED_CRS, "EPSG:4326", always_xy=True)
_TO_PROJECTED = Transformer.from_crs("EPSG:4326", PROJECTED_CRS, always_xy=True)


class GapClass(StrEnum):
    NO_WAY = "no-osm-way"
    EXCLUDED = "excluded-by-tags"
    DISCONNECTED = "disconnected"
    NOT_IN_GRAPH = "not-in-graph"

    @property
    def label(self) -> str:
        return CLASS_LABELS[self]


CLASS_LABELS = {
    GapClass.NO_WAY: "No OSM way",
    GapClass.EXCLUDED: "Excluded by tags",
    GapClass.DISCONNECTED: "Disconnected",
    GapClass.NOT_IN_GRAPH: "Not in graph",
}

# Map colours: the first three categorical slots of the dataviz reference
# palette, which stay distinguishable for every pair under colour-vision
# deficiency, and neutral grey for the rare "not in graph" bucket. Every
# place also carries its rank and class in text, so colour is never the only
# cue.
CLASS_COLORS = {
    GapClass.NO_WAY: "#f47230",
    GapClass.EXCLUDED: "#257de0",
    GapClass.DISCONNECTED: "#00b894",
    GapClass.NOT_IN_GRAPH: "#6b6b6b",
}
INK = "#0b0b0b"
INK_MUTED = "#52514e"
SURFACE = "#fcfcfb"
RULE = "#b5b3ad"
RUN_TRACE_COLOR = "#52514e"


# --- The way filters ---------------------------------------------------------

_CLAUSE = r'\["(?P<key>[^"]+)"(?:(?P<op>!?~)"(?P<pattern>[^"]*)")?\]'


@dataclass(frozen=True)
class FilterClause:
    """One ``["key"]``, ``["key"~"re"]`` or ``["key"!~"re"]`` Overpass filter.

    As in Overpass, a pattern matches anywhere in the value, and ``!~`` also
    admits a way without the key.
    """

    key: str
    op: str | None = None
    pattern: str | None = None

    def admits(self, tags: dict[str, str]) -> bool:
        value = tags.get(self.key)
        if self.op is None:
            return value is not None
        matches = value is not None and re.search(self.pattern, value) is not None
        return matches if self.op == "~" else not matches

    def describe_failure(self, tags: dict[str, str]) -> str:
        value = tags.get(self.key)
        return f"no {self.key} tag" if value is None else f"{self.key}={value}"


def parse_filter(text: str) -> list[FilterClause]:
    """Parse an osmnx/Overpass way filter into its clauses."""
    if not re.fullmatch(f"(?:{_CLAUSE})+", text):
        raise ValueError(f"Not a filter of the form osmnx writes: {text!r}")
    return [
        FilterClause(m["key"], m["op"], m["pattern"])
        for m in re.finditer(_CLAUSE, text)
    ]


@dataclass(frozen=True)
class WayFilter:
    """One Overpass way filter: a way it admits passes all of its clauses."""

    clauses: tuple[FilterClause, ...]

    @property
    def specificity(self) -> int:
        """How many clauses pick a value, such as ``["highway"~"^cycleway$"]``.

        osmnx's walk filter picks none: it takes every ``highway=*`` way and
        then excludes some.
        """
        return sum(c.op == "~" for c in self.clauses)

    def applies_to(self, tags: dict[str, str]) -> bool:
        """Whether ``tags`` are of the kind of way this filter is for."""
        return all(c.admits(tags) for c in self.clauses if c.op != "!~")

    def failures(self, tags: dict[str, str]) -> list[str]:
        return [c.describe_failure(tags) for c in self.clauses if not c.admits(tags)]


def way_filters(
    texts: tuple[str, ...] | list[str] = street_graph.WAY_FILTERS,
) -> list[WayFilter]:
    """The filters the graph's ways are selected with.

    Read from :mod:`melbourne_run.street_graph`, which reads the first from
    osmnx itself, so the classification follows the graph's own rules rather
    than a copy of them that could drift.
    """
    return [WayFilter(tuple(parse_filter(text))) for text in texts]


def excluded_by(tags: dict[str, str], filters: list[WayFilter]) -> list[str]:
    """Each tag of ``tags`` that keeps the way out of the network, if any.

    A way is in the network when any filter admits it. When none does, the
    reasons are those of the most specific filter meant for its kind of way:
    a cycleway's are its shared-path filter's, so ``foot=no`` and not
    ``highway=cycleway``; any other way's are osmnx's walk filter's.
    """
    if any(not f.failures(tags) for f in filters):
        return []
    applicable = [f for f in filters if f.applies_to(tags)] or filters[:1]
    return max(applicable, key=lambda f: f.specificity).failures(tags)


def filter_is_strict(tags: dict[str, str], reasons: list[str]) -> bool:
    """Whether OSM's tags let people walk the way and only osmnx excludes it.

    osmnx's walk filter drops every way mapped as an area. The graph adds
    back pedestrian plazas, but an area=yes footway, say, is still left out.
    That is not an OSM error.
    """
    return bool(reasons) and bool(tags.get("highway")) and set(reasons) == {"area=yes"}


def exclusion_hint(tags: dict[str, str], reasons: list[str]) -> str:
    """What an exclusion means: osmnx being strict, or what to check in OSM.

    Worded about the tags, not one way, so a place with several such ways
    gives it once.
    """
    highway = tags.get("highway")
    if filter_is_strict(tags, reasons):
        return (
            "A way mapped with area=yes is an area; the walking graph follows "
            "linear ways, and the outlines of highway=pedestrian plazas, only."
        )
    if "no highway tag" in reasons:
        return (
            "A way with no highway=* tag is in no walk network; a path along "
            "it would be its own highway=* way."
        )
    if any(r.startswith("sidewalk") for r in reasons):
        return (
            "A road tagged sidewalk=separate has its footpaths mapped as "
            "separate ways; check those instead."
        )
    if highway in {"construction", "proposed", "planned", "abandoned", "razed"}:
        return (
            f"A highway={highway} way is not in use; check whether it is open "
            "on the ground now."
        )
    if any(r.split("=")[0] in {"access", "foot", "service"} for r in reasons):
        return (
            "Access tags that keep walkers out are right unless signs on the "
            "ground say otherwise."
        )
    return ""


# --- OSM ways ----------------------------------------------------------------


@dataclass(frozen=True)
class OsmWay:
    id: int
    tags: dict[str, str]
    geometry: BaseGeometry  # in PROJECTED_CRS

    @property
    def url(self) -> str:
        return f"{OSM_URL}/way/{self.id}"

    @property
    def edit_url(self) -> str:
        return f"{OSM_URL}/edit?editor=id&way={self.id}"

    def summary(self) -> str:
        shown = [f"{k}={self.tags[k]}" for k in EVIDENCE_TAGS if k in self.tags]
        return f"way {self.id} ({', '.join(shown) or 'no tags'})"


def query_polygon(polygon):
    """``polygon`` (EPSG:4326) simplified for a query, still containing it."""
    projected = gpd.GeoSeries([polygon], crs="EPSG:4326").to_crs(PROJECTED_CRS)
    outline = projected.buffer(2 * QUERY_SIMPLIFY_M).simplify(QUERY_SIMPLIFY_M)
    return outline.to_crs("EPSG:4326").iloc[0]


def fetch_osm_ways(polygon) -> gpd.GeoDataFrame:
    """Every way matching :data:`OSM_TAGS` within ``polygon`` (EPSG:4326).

    Read-only Overpass queries through osmnx, cached in ``cache/``, that
    wait out a busy server (see :mod:`melbourne_run.overpass`).
    The graph's area always holds mapped ways, so an empty answer is a
    failed request and raises rather than reporting every place as unmapped.
    """
    print("Fetching the mapped ways for the graph's area from OSM...")
    try:
        return overpass.fetch(
            lambda: ox.features_from_polygon(query_polygon(polygon), OSM_TAGS)
        )
    except InsufficientResponseError as err:
        raise RuntimeError(
            "No mapped OSM ways came back for the graph's area. That means the "
            "Overpass request failed, not that OSM is empty there; try again later."
        ) from err


def _no_features() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")


class OsmWays:
    """Ways from an osmnx features frame, indexed for nearby lookups.

    Tags are only gathered for the ways a place actually asks about.
    """

    NON_TAG_COLUMNS = frozenset({"geometry", "nodes", "ways"})

    def __init__(self, features: gpd.GeoDataFrame):
        if len(features):
            features = features[features.index.get_level_values(0) == "way"]
        if len(features):
            self.features = features.to_crs(PROJECTED_CRS)
        else:
            self.features = gpd.GeoDataFrame(geometry=[], crs=PROJECTED_CRS)
        self.tag_columns = [
            c for c in self.features.columns if c not in self.NON_TAG_COLUMNS
        ]
        self.tree = shapely.STRtree(self.features.geometry.to_numpy())

    def __len__(self) -> int:
        return len(self.features)

    def near(self, geometry: BaseGeometry, distance: float) -> list[OsmWay]:
        found = self.tree.query(geometry, predicate="dwithin", distance=distance)
        ways = []
        for i in sorted(found):
            row = self.features.iloc[i]
            tags = {
                k: str(row[k])
                for k in self.tag_columns
                if not isinstance(row[k], list) and pd.notna(row[k])
            }
            ways.append(OsmWay(int(self.features.index[i][1]), tags, row.geometry))
        return ways


# --- The graph's ways --------------------------------------------------------


class GraphWays:
    """Which OSM ways the fetched graph has, and which component each is in.

    ``base`` is the graph as fetched; ``network`` indexes its largest
    component, ``routable``, the graph a route can use.
    """

    def __init__(
        self,
        base: nx.MultiDiGraph,
        routable: nx.MultiDiGraph,
        network: NetworkIndex,
    ):
        self.base = base
        self.network = network
        self.routable_nodes = set(routable.nodes)
        self.way_nodes: dict[int, set] = defaultdict(set)
        for u, v, osmid in base.edges(data="osmid"):
            for way_id in osmid if isinstance(osmid, list) else [osmid]:
                self.way_nodes[int(way_id)].update((u, v))
        self.component_of = {}
        self.components = []
        for i, component in enumerate(nx.weakly_connected_components(base)):
            self.components.append(component)
            self.component_of.update(dict.fromkeys(component, i))

    def is_routable(self, way_id: int) -> bool:
        """Whether the routable graph has an edge of ``way_id``."""
        return bool(self.way_nodes.get(way_id, set()) & self.routable_nodes)

    def dropped_component(self, way_id: int) -> set | None:
        """The pruned-away component holding ``way_id``, if it is in one."""
        nodes = self.way_nodes.get(way_id)
        if not nodes or nodes & self.routable_nodes:
            return None
        return self.components[self.component_of[next(iter(nodes))]]

    def points(self, component: set) -> np.ndarray:
        """``component``'s nodes as points in :data:`PROJECTED_CRS`."""
        nodes = list(component)
        lons = [self.base.nodes[n]["x"] for n in nodes]
        lats = [self.base.nodes[n]["y"] for n in nodes]
        return shapely.points(np.column_stack(_TO_PROJECTED.transform(lons, lats)))

    def gap_to_routable_m(self, component: set) -> float:
        """How close ``component``'s nodes come to a routable edge, in metres.

        A few metres usually means a junction is missing in OSM; tens or
        hundreds, that the piece is genuinely cut off by something else.
        """
        return float(self.network.distances(self.points(component)).min())


# --- Places ------------------------------------------------------------------


@dataclass
class WayEvidence:
    way: OsmWay
    status: GapClass
    explained_m: float
    excluded_by: list[str] = field(default_factory=list)
    component_nodes: int | None = None
    gap_to_routable_m: float | None = None
    joined_via: list[OsmWay] = field(default_factory=list)

    def describe(self) -> str:
        """What the way is and why the graph lacks it, without advice."""
        text = self.way.summary()
        if self.status is GapClass.EXCLUDED:
            return f"{text}: excluded by {', '.join(self.excluded_by)}"
        if self.status is GapClass.DISCONNECTED:
            text = (
                f"{text}: walkable, but in a separate piece of "
                f"{self.component_nodes:,} node(s) that comes within "
                f"{self.gap_to_routable_m:.0f} m of the routable network "
                "without joining it"
            )
            if self.joined_via:
                ways = ", ".join(w.summary() for w in self.joined_via)
                text += f"; it is joined to {ways}, excluded from the walking graph"
            return text
        return f"{text}: walkable, but the cached graph has no edge of it here"

    def hint(self) -> str:
        """What that probably means, and what to check."""
        if self.status is GapClass.EXCLUDED:
            return exclusion_hint(self.way.tags, self.excluded_by)
        if self.status is GapClass.DISCONNECTED:
            if self.joined_via:
                return (
                    "Joined to a way OSM marks walkable but the walking graph "
                    "excludes, the piece probably reaches the rest through it."
                )
            return "Check whether a junction or a connecting path is missing in OSM."
        return "The graph probably predates an OSM edit; rebuild it."


@dataclass
class Candidate:
    """One place, seen off-network in one or more runs."""

    stretches: list[Stretch]
    gap_class: GapClass = GapClass.NO_WAY
    explained_share: float = 0.0
    ways: list[WayEvidence] = field(default_factory=list)
    rank: int = 0
    # The share of the place inside an area whose outline is routable.
    routable_area_share: float = 0.0

    @property
    def run_ids(self) -> list[str]:
        return sorted({s.run_id for s in self.stretches})

    @property
    def run_count(self) -> int:
        return len(self.run_ids)

    @property
    def total_m(self) -> float:
        return sum(s.length_m for s in self.stretches)

    @property
    def longest(self) -> Stretch:
        return max(self.stretches, key=lambda s: s.length_m)

    @property
    def max_offset_m(self) -> float:
        return max(s.max_offset_m for s in self.stretches)

    @property
    def geometry(self) -> MultiLineString:
        return MultiLineString([s.line for s in self.stretches])

    @property
    def latlon(self) -> tuple[float, float]:
        midpoint = self.longest.midpoint
        lon, lat = _TO_WGS84.transform(midpoint.x, midpoint.y)
        return round(lat, 5), round(lon, 5)

    @property
    def view_url(self) -> str:
        lat, lon = self.latlon
        return f"{OSM_URL}/?mlat={lat}&mlon={lon}#map={VIEW_ZOOM}/{lat}/{lon}"

    @property
    def edit_url(self) -> str:
        lat, lon = self.latlon
        return f"{OSM_URL}/edit?editor=id#map={EDIT_ZOOM}/{lat}/{lon}"

    @property
    def worth_checking(self) -> bool:
        """Whether the evidence leaves a possible OSM error to check.

        Not when the main way is walkable in OSM and only osmnx's strict walk
        filter keeps it, or the piece it is in, out of the graph; nor when
        the cached graph is merely older than OSM.
        """
        if self.gap_class is GapClass.NO_WAY:
            return True
        if self.gap_class is GapClass.NOT_IN_GRAPH:
            return False
        main = next(w for w in self.ways if w.status is self.gap_class)
        if self.gap_class is GapClass.EXCLUDED:
            return not filter_is_strict(main.way.tags, main.excluded_by)
        return not main.joined_via

    def evidence(self) -> str:
        if self.gap_class is GapClass.NO_WAY:
            return (
                f"No mapped way ({SEARCHED}) within {WAY_MATCH_M:.0f} m of "
                f"{1 - self.explained_share:.0%} of it"
            )
        shown = [w.describe() for w in self.ways[:EVIDENCE_WAYS_SHOWN]]
        hidden = len(self.ways) - len(shown)
        if hidden:
            shown.append(f"and {hidden} more way(s)")
        return " ".join(["; ".join(shown) + ".", *self.hints()])

    def hints(self) -> list[str]:
        """The distinct hints for the ways the evidence names, in its order."""
        hints = (w.hint() for w in self.ways[:EVIDENCE_WAYS_SHOWN])
        return [h for h in dict.fromkeys(hints) if h]


def merge_stretches(stretches: list[Stretch]) -> list[Candidate]:
    """Group stretches that cover the same place into candidates."""
    if not stretches:
        return []
    parent = list(range(len(stretches)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    tree = shapely.STRtree([s.line for s in stretches])
    for i, stretch in enumerate(stretches):
        nearby = tree.query(
            stretch.line, predicate="dwithin", distance=MERGE_DISTANCE_M
        )
        for j in nearby:
            if j > i and _same_place(stretch, stretches[j]):
                parent[root(j)] = root(i)

    groups = defaultdict(list)
    for i, stretch in enumerate(stretches):
        groups[root(i)].append(stretch)
    return [Candidate(stretches=group) for group in groups.values()]


def _same_place(a: Stretch, b: Stretch) -> bool:
    shorter, longer = sorted((a, b), key=lambda s: s.length_m)
    near = shorter.line.intersection(longer.line.buffer(MERGE_DISTANCE_M)).length
    return near >= MERGE_MIN_SHARE * shorter.length_m


def _samples(candidate: Candidate) -> tuple[np.ndarray, np.ndarray]:
    """Points along ``candidate``'s stretches, and the length each stands for."""
    points, weights = [], []
    for stretch in candidate.stretches:
        line = stretch.line
        count = max(1, int(np.ceil(line.length / SAMPLE_SPACING_M)))
        step = line.length / count
        positions = (np.arange(count) + 0.5) * step
        points.append(shapely.line_interpolate_point(line, positions))
        weights.append(np.full(count, step))
    return np.concatenate(points), np.concatenate(weights)


def attribute(candidate: Candidate, ways: list[OsmWay]) -> tuple[np.ndarray, float]:
    """Credit each part of ``candidate`` to the nearest of ``ways``.

    Returns the length credited to each way, in metres, and the share of
    the candidate within :data:`WAY_MATCH_M` of any of them.
    """
    points, weights = _samples(candidate)
    if not ways:
        return np.zeros(0), 0.0
    distances = np.stack([shapely.distance(points, way.geometry) for way in ways])
    nearest = distances.argmin(axis=0)
    matched = distances.min(axis=0) <= WAY_MATCH_M
    credited = np.bincount(
        nearest[matched], weights=weights[matched], minlength=len(ways)
    )
    return credited, float(weights[matched].sum() / weights.sum())


def _joined_via(
    component: set, graph_ways: GraphWays, osm_ways: OsmWays, filters
) -> list[OsmWay]:
    """The walkable ways osmnx excludes that pass through ``component``'s nodes."""
    nodes = shapely.multipoints(graph_ways.points(component))
    return [
        way
        for way in osm_ways.near(nodes, JOIN_TOLERANCE_M)
        if filter_is_strict(way.tags, excluded_by(way.tags, filters))
    ]


def classify(
    candidate: Candidate,
    osm_ways: OsmWays,
    graph_ways: GraphWays,
    filters: list[WayFilter],
) -> Candidate:
    """Set ``candidate``'s class and evidence from the mapped ways near it."""
    nearby = osm_ways.near(candidate.geometry, WAY_MATCH_M)
    credited, candidate.explained_share = attribute(candidate, nearby)

    evidence, routable_m = [], 0.0
    for way, explained in zip(nearby, credited, strict=True):
        if explained < MIN_EVIDENCE_M:
            continue
        reasons = excluded_by(way.tags, filters)
        # Every point of a stretch is further than WAY_MATCH_M from each
        # routable edge, so a routable area can only be credited with part of
        # it from inside: across a plaza the graph follows by its outline.
        # That part is on the network. A routable line credited here runs
        # past the graph's edges of it, so it stays evidence.
        if (
            not reasons
            and isinstance(way.geometry, Polygon | MultiPolygon)
            and graph_ways.is_routable(way.id)
        ):
            routable_m += float(explained)
            continue
        component = None if reasons else graph_ways.dropped_component(way.id)
        if reasons:
            status = GapClass.EXCLUDED
        else:
            status = GapClass.DISCONNECTED if component else GapClass.NOT_IN_GRAPH
        evidence.append(
            WayEvidence(
                way=way,
                status=status,
                explained_m=float(explained),
                excluded_by=reasons,
                component_nodes=len(component) if component else None,
                gap_to_routable_m=(
                    graph_ways.gap_to_routable_m(component) if component else None
                ),
                joined_via=(
                    _joined_via(component, graph_ways, osm_ways, filters)
                    if component
                    else []
                ),
            )
        )

    candidate.routable_area_share = routable_m / candidate.total_m
    if not evidence or candidate.explained_share < MIN_EXPLAINED_SHARE:
        candidate.gap_class = GapClass.NO_WAY
        candidate.ways = []
        return candidate

    by_status: dict[GapClass, float] = defaultdict(float)
    for item in evidence:
        by_status[item.status] += item.explained_m
    candidate.gap_class = max(by_status, key=by_status.get)
    candidate.ways = sorted(evidence, key=lambda e: -e.explained_m)
    return candidate


def rank(candidates: list[Candidate]) -> list[Candidate]:
    """Most runs first, then most distance off the network across them."""
    ordered = sorted(candidates, key=lambda c: (-c.run_count, -c.total_m))
    for i, candidate in enumerate(ordered, start=1):
        candidate.rank = i
    return ordered


@dataclass
class Report:
    candidates: list[Candidate]
    runs_checked: int
    checked_km: float
    total_km: float
    graph_created: str | None
    osm_way_count: int
    # Places left out because most of each lies inside a routable area.
    across_areas: int = 0

    def counts(self) -> dict[GapClass, int]:
        return {g: sum(c.gap_class is g for c in self.candidates) for g in GapClass}

    def exclusion_counts(self) -> dict[str, int]:
        """Excluded-by-tags places by what excludes their main way.

        The main way is the excluded way the most of the place is credited
        to; a place counts once for each of its main way's excluding tags.
        """
        counts: dict[str, int] = defaultdict(int)
        for candidate in self.candidates:
            if candidate.gap_class is not GapClass.EXCLUDED:
                continue
            main = next(e for e in candidate.ways if e.status is GapClass.EXCLUDED)
            for reason in main.excluded_by:
                counts[reason] += 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def find_gaps(
    runs: list[run_store.Run],
    base: nx.MultiDiGraph,
    coverage,
    fetch_area,
    fetch_ways: Callable[[object], gpd.GeoDataFrame] = fetch_osm_ways,
    filters: tuple[str, ...] | list[str] = street_graph.WAY_FILTERS,
) -> Report:
    """Find, merge, classify and rank the places ``runs`` leave ``base``.

    ``coverage`` (EPSG:4326) is where ``base`` is complete, the requested
    suburbs; ``fetch_area`` (EPSG:4326) is the polygon the OSM ways are
    fetched over, the same one the graph was fetched over.
    """
    routable, _ = street_graph.prune_to_largest_component(base)
    network = NetworkIndex(routable)
    within = gpd.GeoSeries([coverage], crs="EPSG:4326").to_crs(PROJECTED_CRS).iloc[0]
    shapely.prepare(within)

    stretches, runs_checked, checked_m, total_m = [], 0, 0.0, 0.0
    for run in runs:
        if len(run.coords) < 2:
            continue
        line = project_coords(run.coords)
        found, checked = off_network_stretches(run.id, line, network, within)
        stretches.extend(found)
        runs_checked += checked > 0
        checked_m += checked
        total_m += line.length

    candidates = merge_stretches(stretches)
    osm_ways = OsmWays(fetch_ways(fetch_area) if candidates else _no_features())
    if candidates:
        graph_ways = GraphWays(base, routable, network)
        parsed = way_filters(filters)
        for candidate in candidates:
            classify(candidate, osm_ways, graph_ways, parsed)
    gaps = [c for c in candidates if c.routable_area_share < MIN_EXPLAINED_SHARE]

    return Report(
        candidates=rank(gaps),
        runs_checked=runs_checked,
        checked_km=checked_m / 1000,
        total_km=total_m / 1000,
        graph_created=base.graph.get("created_date"),
        osm_way_count=len(osm_ways),
        across_areas=len(candidates) - len(gaps),
    )


# --- Output ------------------------------------------------------------------


def _to_wgs84(geometry: BaseGeometry) -> BaseGeometry:
    return shapely.transform(
        geometry,
        lambda xy: np.round(
            np.column_stack(_TO_WGS84.transform(xy[:, 0], xy[:, 1])), COORD_DECIMALS
        ),
    )


def _way_properties(evidence: WayEvidence) -> dict:
    return {
        "id": evidence.way.id,
        "url": evidence.way.url,
        "edit_url": evidence.way.edit_url,
        "status": str(evidence.status),
        "explained_m": round(evidence.explained_m),
        "excluded_by": evidence.excluded_by,
        "hint": evidence.hint(),
        "component_nodes": evidence.component_nodes,
        "gap_to_routable_m": None
        if evidence.gap_to_routable_m is None
        else round(evidence.gap_to_routable_m, 1),
        "joined_via": [way.id for way in evidence.joined_via],
        "tags": evidence.way.tags,
    }


def candidate_properties(candidate: Candidate) -> dict:
    lat, lon = candidate.latlon
    return {
        "rank": candidate.rank,
        "class": str(candidate.gap_class),
        "class_label": candidate.gap_class.label,
        "worth_checking": candidate.worth_checking,
        "runs": candidate.run_count,
        "stretches": len(candidate.stretches),
        "off_network_m": round(candidate.total_m),
        "longest_m": round(candidate.longest.length_m),
        "max_offset_m": round(candidate.max_offset_m),
        "explained_share": round(candidate.explained_share, 2),
        "lat": lat,
        "lon": lon,
        "osm_view": candidate.view_url,
        "osm_edit": candidate.edit_url,
        "evidence": candidate.evidence(),
        "ways": [_way_properties(e) for e in candidate.ways],
        "run_ids": candidate.run_ids,
    }


def write_geojson(report: Report, path: Path) -> Path:
    features = [
        {
            "type": "Feature",
            "geometry": shapely.geometry.mapping(_to_wgs84(c.geometry)),
            "properties": candidate_properties(c),
        }
        for c in report.candidates
    ]
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, indent=1) + "\n"
    )
    return path


CSV_COLUMNS = [
    "rank",
    "class",
    "worth_checking",
    "runs",
    "off_network_m",
    "longest_m",
    "max_offset_m",
    "evidence",
    "osm_view",
    "osm_edit",
    "way_ids",
    "lat",
    "lon",
]


def write_csv(report: Report, path: Path) -> Path:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for candidate in report.candidates:
            row = candidate_properties(candidate)
            row["way_ids"] = " ".join(str(w["id"]) for w in row["ways"])
            writer.writerow({k: row[k] for k in CSV_COLUMNS})
    return path


def _link(url: str, text: str) -> str:
    return (
        f'<a href="{html.escape(url)}" target="_blank" rel="noopener">'
        f"{html.escape(text)}</a>"
    )


def _popup_html(candidate: Candidate) -> str:
    verdict = (
        "Worth checking in OSM"
        if candidate.worth_checking
        else "Probably not an OSM error"
    )
    lines = [
        (
            f'<div style="font:13px/1.4 system-ui,-apple-system,sans-serif;'
            f'color:{INK};max-width:22rem">'
        ),
        (
            f'<div style="font-weight:600;margin-bottom:.25rem">'
            f"#{candidate.rank} {html.escape(candidate.gap_class.label)}</div>"
        ),
        f'<div style="margin-bottom:.25rem">{verdict}</div>',
        (
            f'<div style="color:{INK_MUTED};margin-bottom:.4rem">'
            f"{candidate.run_count} run(s), {candidate.total_m:,.0f} m off the network "
            f"(longest {candidate.longest.length_m:,.0f} m, up to "
            f"{candidate.max_offset_m:,.0f} m from it)</div>"
        ),
    ]
    if candidate.gap_class is GapClass.NO_WAY:
        lines.append(f"<div>{html.escape(candidate.evidence())}</div>")
    else:
        for item in candidate.ways[:EVIDENCE_WAYS_SHOWN]:
            lines.append(
                f'<div style="margin:.3rem 0">'
                f"{html.escape(item.describe())}<br>"
                f"{_link(item.way.url, 'way')} · "
                f"{_link(item.way.edit_url, 'edit way in iD')}</div>"
            )
        hidden = len(candidate.ways) - EVIDENCE_WAYS_SHOWN
        if hidden > 0:
            lines.append(
                f'<div style="color:{INK_MUTED}">and {hidden} more way(s), '
                f"listed in {GEOJSON_FILENAME}</div>"
            )
        lines += [
            f'<div style="margin-top:.4rem;color:{INK_MUTED}">{html.escape(h)}</div>'
            for h in candidate.hints()
        ]
    lines.append(
        f'<div style="margin-top:.4rem">{_link(candidate.view_url, "View on OSM")}'
        f" · {_link(candidate.edit_url, 'Edit in iD')}</div></div>"
    )
    return "".join(lines)


def _legend_html(report: Report) -> str:
    counts = report.counts()
    rows = "".join(
        f'<div style="display:flex;align-items:center;gap:.5rem;margin:.15rem 0">'
        f'<span style="width:1.1rem;height:.3rem;background:{CLASS_COLORS[g]};'
        f'border-radius:2px"></span>'
        f"<span>{html.escape(g.label)} ({counts[g]})</span></div>"
        for g in GapClass
    )
    created = (
        f"Graph fetched {html.escape(report.graph_created[:10])}. "
        if report.graph_created
        else ""
    )
    return (
        f'<div style="position:fixed;bottom:1.25rem;left:1.25rem;z-index:9999;'
        f"background:{SURFACE};color:{INK};border:1px solid {RULE};"
        f"border-radius:.3rem;padding:.6rem .75rem;max-width:17rem;"
        f"font:13px/1.35 system-ui,-apple-system,sans-serif;"
        f'box-shadow:0 1px 4px rgba(0,0,0,.18)">'
        f'<div style="font-weight:600;margin-bottom:.35rem">'
        f"Possible OSM corrections</div>{rows}"
        f'<div style="margin-top:.4rem;color:{INK_MUTED}">'
        f"Numbers are ranks: most runs first. Click a place for its evidence "
        f"and links. Grey lines are the runs. {created}Nothing here is sent to "
        f"OSM.</div></div>"
    )


def _rank_icon(candidate: Candidate) -> folium.DivIcon:
    color = CLASS_COLORS[candidate.gap_class]
    return folium.DivIcon(
        icon_size=(22, 22),
        icon_anchor=(11, 11),
        html=(
            f'<div style="width:22px;height:22px;border-radius:50%;'
            f"background:{color};border:2px solid {SURFACE};color:#fff;"
            f"font:600 11px/18px system-ui,-apple-system,sans-serif;"
            f'text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.35)">'
            f"{candidate.rank}</div>"
        ),
    )


def _latlon_parts(geometry: BaseGeometry) -> list[list[tuple[float, float]]]:
    """A projected way or stretch as (lat, lon) lines; an area as its outline."""
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        geometry = geometry.boundary
    return [
        [(lat, lon) for lon, lat in part.coords]
        for part in shapely.get_parts(_to_wgs84(geometry))
    ]


def build_map(report: Report, runs: list[run_store.Run]) -> folium.Map:
    """The places on an OSM basemap, over faint run traces, for review."""
    route_map = folium.Map(location=(-37.81, 144.96), zoom_start=13, tiles=None)
    # The only basemap, so the layer control lists just the overlays.
    add_basemap(route_map, control=False)

    traces = folium.FeatureGroup(name="Runs").add_to(route_map)
    for run in runs:
        if len(run.coords) >= 2:
            folium.PolyLine(
                run.coords, color=RUN_TRACE_COLOR, weight=1.5, opacity=0.35
            ).add_to(traces)

    groups = {g: folium.FeatureGroup(name=g.label).add_to(route_map) for g in GapClass}
    bounds = []
    # Lowest rank drawn last, so the most important places sit on top.
    for candidate in reversed(report.candidates):
        group = groups[candidate.gap_class]
        color = CLASS_COLORS[candidate.gap_class]
        label = f"#{candidate.rank} {candidate.gap_class.label}"
        content = _popup_html(candidate)

        for item in candidate.ways:
            for part in _latlon_parts(item.way.geometry):
                folium.PolyLine(
                    part,
                    color=color,
                    weight=3,
                    opacity=0.9,
                    dash_array="6 6",
                    tooltip=html.escape(f"{label}: {item.way.summary()}"),
                ).add_to(group)
        for stretch in candidate.stretches:
            for part in _latlon_parts(stretch.line):
                bounds.extend(part)
                # A surface-coloured casing keeps the line legible on any tile.
                folium.PolyLine(part, color=SURFACE, weight=8, opacity=0.9).add_to(
                    group
                )
                folium.PolyLine(
                    part,
                    color=color,
                    weight=4,
                    opacity=1,
                    tooltip=label,
                    popup=folium.Popup(content, max_width=380),
                ).add_to(group)
        folium.Marker(
            candidate.latlon,
            icon=_rank_icon(candidate),
            tooltip=label,
            popup=folium.Popup(content, max_width=380),
        ).add_to(group)

    folium.LayerControl(collapsed=False).add_to(route_map)
    route_map.get_root().html.add_child(folium.Element(_legend_html(report)))
    if not bounds:
        bounds = [point for run in runs for point in run.coords]
    if bounds:
        lats, lons = zip(*bounds, strict=True)
        route_map.fit_bounds([(min(lats), min(lons)), (max(lats), max(lons))])
    return route_map


def write_map(report: Report, runs: list[run_store.Run], path: Path) -> Path:
    build_map(report, runs).save(path)
    finalise_html(path, PAGE_TITLE)
    return path


def summary(report: Report) -> str:
    """The headline counts, as the CLI prints them."""
    counts = report.counts()
    lines = [
        (
            f"{report.checked_km:.1f} km of {report.total_km:.1f} km run lies inside "
            f"the graph's area and was checked, from {report.runs_checked} run(s)."
        ),
        f"{len(report.candidates)} place(s) where runs leave the network:",
    ]
    lines += [f"  {g.label}: {counts[g]}" for g in GapClass]
    worth = sum(c.worth_checking for c in report.candidates)
    lines.append(
        f"{worth} of them worth checking in OSM; the evidence puts the rest "
        "down to osmnx's walk filter or an old cache."
    )
    if report.across_areas:
        lines.append(
            f"{report.across_areas} more cross(es) the middle of a plaza the "
            "graph follows by its outline; that is on the network, so not listed."
        )
    exclusions = report.exclusion_counts()
    if exclusions:
        lines.append("What excludes the main way of each excluded-by-tags place:")
        lines += [f"  {reason}: {n}" for reason, n in exclusions.items()]
    if report.candidates:
        lines.append(
            f"They were checked against {report.osm_way_count} mapped OSM way(s) "
            "fetched for the graph's area."
        )
    if report.graph_created:
        lines.append(f"The graph was fetched from OSM on {report.graph_created}.")
    return "\n".join(lines)


def main(
    suburbs: list[str] | None = None,
    data_dir: Path | str = paths.DATA_DIR,
    store: Path | str = run_store.DEFAULT_STORE_PATH,
    output_dir: Path | str | None = None,
) -> tuple[Report, list[Path]]:
    """Check every stored run and write the three files under ``output_dir``.

    ``suburbs`` defaults to :data:`street_graph.SUBURBS_WITHIN_10KM_OF_SOUTHBANK`,
    which covers every run from home so far; ``output_dir`` defaults to
    ``data_dir/osm_gaps``. Returns the report and the paths written.
    """
    suburbs = suburbs or street_graph.SUBURBS_WITHIN_10KM_OF_SOUTHBANK
    data_dir = Path(data_dir)
    output_dir = Path(output_dir) if output_dir else data_dir / OUTPUT_DIRNAME
    runs = run_store.load(store)
    base = street_graph.fetch_base_graph(suburbs, data_dir=data_dir)
    report = find_gaps(
        runs,
        base,
        coverage=street_graph.suburbs_polygon(suburbs, data_dir),
        fetch_area=street_graph.fetch_polygon(suburbs, data_dir),
        fetch_ways=fetch_osm_ways,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    written = [
        write_geojson(report, output_dir / GEOJSON_FILENAME),
        write_csv(report, output_dir / CSV_FILENAME),
        write_map(report, runs, output_dir / MAP_FILENAME),
    ]
    return report, written
