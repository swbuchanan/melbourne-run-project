"""Phase 4 v1: the shortest street route from home into each unvisited suburb.

:func:`plan` ranks the suburbs not yet run by how far they are from home along
the streets of the Phase 2 graph, and :meth:`Plan.route` gives the shortest
route from home into any of them. The run it suggests is out and back: along
the route and home the same way, so twice the route's length.

Reaching a suburb
-----------------
The tracker counts a suburb as run when a run's line goes inside its polygon
for any positive length (README, "How a suburb counts as run"). A route that
turned round on the boundary would meet that rule only on paper: GPS records a
trace a few metres to either side of where it was run, so a run that only just
crosses the line can be recorded as never crossing it.

So the planner aims :data:`ENTRY_DEPTH_M` metres in. A route reaches a suburb at
the first point along it that is at least that far inside the polygon. Every
point closer than that to such a point is inside the polygon too, so the last
:data:`ENTRY_DEPTH_M` metres of the route all lie inside it: by the tracker's
rule the route visits the suburb, with that much to spare. The depth is a
planning margin only; what the tracker counts is unchanged. A suburb too narrow
to hold a point that deep is aimed at half its greatest depth instead (half the
radius of the largest circle it holds).

The reach point is usually part-way along a street, and the route ends there
rather than at the next intersection. Every edge is considered, including
streets that cross a suburb without an intersection inside it.

The polygons are the tracked ones the tracker counts with
(:func:`progress.load_publish_suburbs`), and every length is measured in
:data:`progress.METRIC_CRS`, as the tracker measures runs, so a planned route
measures the same here as it would in the tracker.

Where routes start
------------------
At the street graph's node nearest :data:`boundaries.HOME_LATLON`; the distances
are measured from there.

The graph and how far the ranking holds
---------------------------------------
:func:`load_graph` builds the street graph over every suburb that comes within
a radius of home, as one combined-polygon fetch (:mod:`street_graph`), and
:func:`plan` ranks only the unvisited suburbs within that radius. The area
depends only on home and the radius, never on progress, so the cached graph
stays valid as runs are added.

No point of a route is further from home than the route's length plus the
start's own distance from home. When that sum is within the radius, the same
holds for any shorter route, and the graph has every street such a route could
use, so the distance is the true shortest one. A longer route may have a
shorter rival through streets beyond the graph: :meth:`Plan.proven` tells the
two apart.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import geopandas as gpd
import gpxpy.gpx
import networkx as nx
import numpy as np
import osmnx as ox
import pandas as pd
import shapely
from shapely.ops import substring

from . import boundaries, paths, progress, run_store, street_graph

NAME = boundaries.SUBURB_NAME_COLUMN
METRIC_CRS = progress.METRIC_CRS

#: How far inside a suburb's boundary a route goes before it turns for home,
#: in metres. A GPS trace wanders a few metres from the street, and tens of
#: metres among tall buildings; this much keeps a run that follows the route
#: from being recorded as stopping short of the suburb.
ENTRY_DEPTH_M = 50.0

#: The street graph covers every suburb within this distance of home, which is
#: how far from home a route is known to be the shortest. 8 km is enough for
#: out-and-back runs of up to 16 km; README.md, "Planning routes", gives what
#: the graph costs to fetch and load.
DEFAULT_RADIUS_M = 8_000.0

#: Where ``melbourne-run plan`` writes routes, under the data directory.
ROUTES_DIRNAME = "routes"
ROUTE_FORMATS = ("gpx", "geojson")

# GPX and GeoJSON coordinates are written to six decimal places, about 0.1 m.
_COORD_DECIMALS = 6


@dataclass(frozen=True)
class Reach:
    """The shortest way from home into one suburb.

    ``metres`` is the length of street from the route's start to the point
    ``depth_m`` metres inside the suburb, which is the point ``offset_m``
    metres along the edge ``edge`` (``u``, ``v``, ``key``).
    """

    suburb: str
    metres: float
    depth_m: float
    edge: tuple
    offset_m: float

    @property
    def out_and_back_m(self) -> float:
        return 2 * self.metres


@dataclass(frozen=True)
class Route:
    """A route from home into ``suburb``: ``coords`` are (lat, lon) points."""

    suburb: str
    metres: float
    coords: list[tuple[float, float]]

    @property
    def out_and_back_m(self) -> float:
        return 2 * self.metres

    @property
    def out_and_back(self) -> list[tuple[float, float]]:
        """There along the route and back the same way to its start."""
        return self.coords + self.coords[-2::-1]


class Plan:
    """The unvisited suburbs ranked by street distance from home.

    ``in_range`` counts the unvisited suburbs within the graph's radius of
    home, the ones planned for. ``ranked`` holds a :class:`Reach` for each of
    them that the graph's streets go far enough into, nearest first, and
    ``unreachable`` names the others. ``start_offset_m`` is how far the
    routes' start, the node nearest home, is from home itself.
    """

    def __init__(
        self,
        in_range: int,
        ranked: list[Reach],
        unreachable: list[str],
        start_offset_m: float,
        radius_m: float,
        streets: _Streets,
    ):
        self.in_range = in_range
        self.ranked = ranked
        self.unreachable = unreachable
        self.start_offset_m = start_offset_m
        self.radius_m = radius_m
        self._streets = streets

    def reach(self, suburb: str) -> Reach | None:
        """The ranked entry for ``suburb``, in any case, or None."""
        wanted = suburb.upper()
        return next((reach for reach in self.ranked if reach.suburb == wanted), None)

    def proven(self, reach: Reach) -> bool:
        """Whether no shorter route can exist through streets beyond the graph.

        True when every point of the route lies within the graph's radius of
        home: then so does every point of any shorter route.
        """
        return reach.metres + self.start_offset_m <= self.radius_m

    def route(self, reach: Reach) -> Route:
        """The route that ``reach`` describes, as (lat, lon) points."""
        return self._streets.route(reach)


class _Streets:
    """The street graph in metres, with the shortest paths from one start node."""

    def __init__(self, graph: nx.MultiDiGraph, home: tuple[float, float]):
        if graph.number_of_edges() == 0:
            raise ValueError("The street graph has no streets to plan along.")
        nodes, edges = ox.convert.graph_to_gdfs(graph, fill_edge_geometry=True)
        node_points = nodes.geometry.to_crs(METRIC_CRS)
        lines = _oriented(
            edges.geometry.to_crs(METRIC_CRS).to_numpy(),
            node_points.loc[edges.index.get_level_values(0)].to_numpy(),
            node_points.loc[edges.index.get_level_values(1)].to_numpy(),
        )
        self.edge_ids = list(edges.index)
        self.lines = lines
        self.position = {edge: i for i, edge in enumerate(self.edge_ids)}
        self.tree = shapely.STRtree(lines)

        to_home = shapely.distance(node_points.to_numpy(), _to_metric([home])[0])
        nearest = int(np.argmin(to_home))
        self.start = node_points.index[nearest]
        self.start_offset_m = float(to_home[nearest])

        # For routing, the shortest of any parallel edges between two nodes.
        frame = pd.DataFrame(self.edge_ids, columns=["u", "v", "key"])
        frame["metres"] = shapely.length(lines)
        frame = frame.sort_values("metres", kind="stable").drop_duplicates(["u", "v"])
        routing = nx.DiGraph()
        routing.add_nodes_from(graph.nodes)
        routing.add_edges_from(
            (u, v, {"metres": metres, "key": key})
            for u, v, key, metres in frame.itertuples(index=False)
        )
        self.routing = routing
        self.predecessors, self.distance = nx.dijkstra_predecessor_and_distance(
            routing, self.start, weight="metres"
        )

    def reach(self, suburb: str, polygon, depth_m: float) -> Reach | None:
        """The shortest way into ``polygon``, ``depth_m`` deep, if there is one."""
        target, depth = _inner_area(polygon, depth_m)
        if target.is_empty:
            return None
        hits = self.tree.query(target, predicate="intersects")
        if len(hits) == 0:
            return None
        offsets = _entry_offsets(self.lines[hits], target)
        to_start = np.array(
            [self.distance.get(self.edge_ids[i][0], math.inf) for i in hits]
        )
        totals = to_start + offsets
        best = int(np.argmin(totals))
        if not math.isfinite(totals[best]):
            return None
        return Reach(
            suburb=suburb,
            metres=float(totals[best]),
            depth_m=depth,
            edge=self.edge_ids[hits[best]],
            offset_m=float(offsets[best]),
        )

    def route(self, reach: Reach) -> Route:
        u, _, _ = reach.edge
        nodes = [u]
        while nodes[-1] != self.start:
            nodes.append(self.predecessors[nodes[-1]][0])
        nodes.reverse()

        pieces = [
            self.lines[self.position[(a, b, self.routing[a][b]["key"])]]
            for a, b in pairwise(nodes)
        ]
        if reach.offset_m > 0:
            pieces.append(
                substring(self.lines[self.position[reach.edge]], 0, reach.offset_m)
            )

        start = shapely.get_coordinates(self.lines[self.position[reach.edge]])[0]
        if pieces:
            start = shapely.get_coordinates(pieces[0])[0]
        xy = [tuple(start)]
        for piece in pieces:
            for point in shapely.get_coordinates(piece):
                if not np.allclose(point, xy[-1]):
                    xy.append(tuple(point))
        return Route(suburb=reach.suburb, metres=reach.metres, coords=_to_latlon(xy))


def _oriented(lines: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """``lines`` turned where needed so that each one runs from ``u`` to ``v``.

    osmnx stores an edge's geometry in the direction of travel, but a graph
    edited by hand need not, and measuring along a line from the wrong end
    would put every point on it in the wrong place.
    """
    first = shapely.get_point(lines, 0)
    backwards = shapely.distance(first, v) < shapely.distance(first, u)
    lines = lines.copy()
    lines[backwards] = shapely.reverse(lines[backwards])
    return lines


def _inner_area(polygon, depth_m: float):
    """The part of ``polygon`` at least ``depth_m`` inside it, and that depth.

    A polygon too narrow to hold a point that deep gives the part at least
    half its greatest depth inside instead.
    """
    inner = polygon.buffer(-depth_m)
    if not inner.is_empty:
        return inner, depth_m
    depth = shapely.maximum_inscribed_circle(polygon).length / 2
    if depth <= 0:
        return inner, 0.0
    return polygon.buffer(-depth), depth


def _entry_offsets(lines: np.ndarray, area) -> np.ndarray:
    """How far along each of ``lines`` it first touches ``area``, in metres.

    Most lines that touch a suburb start inside it, at offset 0; only the
    others need the (much slower) intersection.
    """
    offsets = np.full(len(lines), math.inf)
    shapely.prepare(area)
    starts_inside = shapely.intersects(shapely.get_point(lines, 0), area)
    offsets[starts_inside] = 0.0

    rest = np.flatnonzero(~starts_inside)
    pieces = shapely.intersection(lines[rest], area)
    coords, which = shapely.get_coordinates(pieces, return_index=True)
    positions = shapely.line_locate_point(lines[rest[which]], shapely.points(coords))
    np.minimum.at(offsets, rest[which], positions)
    return offsets


def _to_metric(latlon: list[tuple[float, float]]) -> np.ndarray:
    lats, lons = zip(*latlon, strict=True)
    return (
        gpd.GeoSeries(gpd.points_from_xy(lons, lats), crs="EPSG:4326")
        .to_crs(METRIC_CRS)
        .to_numpy()
    )


def _to_latlon(xy: list[tuple[float, float]]) -> list[tuple[float, float]]:
    xs, ys = zip(*xy, strict=True)
    points = gpd.GeoSeries(gpd.points_from_xy(xs, ys), crs=METRIC_CRS).to_crs(
        "EPSG:4326"
    )
    return list(zip(points.y.tolist(), points.x.tolist(), strict=True))


def suburbs_within(
    suburbs: gpd.GeoDataFrame,
    radius_m: float,
    home: tuple[float, float] = boundaries.HOME_LATLON,
) -> list[str]:
    """Every suburb whose polygon comes within ``radius_m`` of ``home``, sorted.

    These are the suburbs :func:`load_graph` fetches streets for. Visited and
    unvisited alike: the list, and with it the cached graph, does not change
    as runs are added.
    """
    projected = suburbs.to_crs(METRIC_CRS)
    near = projected[projected.distance(_to_metric([home])[0]) <= radius_m]
    return sorted(near[NAME])


def load_graph(
    radius_m: float = DEFAULT_RADIUS_M,
    suburbs: gpd.GeoDataFrame | None = None,
    data_dir: Path | str = paths.DATA_DIR,
    home: tuple[float, float] = boundaries.HOME_LATLON,
) -> nx.MultiDiGraph:
    """The street graph over every suburb within ``radius_m`` of home.

    One combined-polygon fetch through :func:`street_graph.build_graph`, cached
    in ``data_dir`` like any other suburb list.
    """
    if suburbs is None:
        suburbs = progress.load_publish_suburbs()
    names = suburbs_within(suburbs, radius_m, home)
    return street_graph.build_graph(names, data_dir=data_dir)


def visited_suburbs(current: progress.Progress) -> set[str]:
    """The suburbs any tracked run has gone inside."""
    per_suburb = current.per_suburb
    return set(per_suburb.index[per_suburb["runs"] > 0])


def plan(
    graph: nx.MultiDiGraph,
    suburbs: gpd.GeoDataFrame,
    visited: set[str],
    home: tuple[float, float] = boundaries.HOME_LATLON,
    depth_m: float = ENTRY_DEPTH_M,
    radius_m: float = math.inf,
) -> Plan:
    """Rank the suburbs not in ``visited`` by street distance from ``home``.

    ``suburbs`` are the polygons the tracker counts with. ``radius_m`` is how
    far from home the graph is known to hold every street, as
    :func:`load_graph` builds it; the default says it holds all of them. Only
    the suburbs that come within it are planned for: a street of the graph
    can poke into a suburb further out, whose own streets were not fetched.
    """
    if depth_m <= 0:
        raise ValueError(f"depth_m must be positive, not {depth_m}")
    streets = _Streets(graph, home)
    unvisited = suburbs[~suburbs[NAME].isin(visited)].to_crs(METRIC_CRS)
    unvisited = unvisited[unvisited.distance(_to_metric([home])[0]) <= radius_m]

    ranked, unreachable = [], []
    for name, polygon in zip(unvisited[NAME], unvisited.geometry, strict=True):
        reach = streets.reach(name, polygon, depth_m)
        if reach is None:
            unreachable.append(name)
        else:
            ranked.append(reach)

    ranked.sort(key=lambda reach: (reach.metres, reach.suburb))
    return Plan(
        in_range=len(unvisited),
        ranked=ranked,
        unreachable=sorted(unreachable),
        start_offset_m=streets.start_offset_m,
        radius_m=radius_m,
        streets=streets,
    )


def suburbs_entered(routes: list[Route], suburbs: gpd.GeoDataFrame) -> list[list[str]]:
    """The suburbs each route goes inside, in order, by the tracker's own rule.

    Each route is counted by :func:`progress.compute` as if it had been run.
    """
    if not routes:
        return []
    start = datetime(2000, 1, 1, tzinfo=UTC)
    runs = [
        run_store.Run(id=f"route_{i}", start=start, coords=route.coords)
        for i, route in enumerate(routes)
    ]
    per_run = progress.compute(runs, suburbs).per_run.set_index("run")
    return [list(per_run.loc[run.id, "suburbs"]) for run in runs]


def route_filename(suburb: str, route_format: str) -> str:
    """``east-melbourne.gpx`` for ``EAST MELBOURNE``."""
    if route_format not in ROUTE_FORMATS:
        raise ValueError(f"Unknown route format {route_format!r}")
    slug = re.sub(r"[^a-z0-9]+", "-", suburb.lower()).strip("-")
    return f"{slug}.{route_format}"


def default_route_path(
    suburb: str, route_format: str, data_dir: Path | str = paths.DATA_DIR
) -> Path:
    """Where ``melbourne-run plan`` writes a route by default: never published."""
    return Path(data_dir) / ROUTES_DIRNAME / route_filename(suburb, route_format)


def _rounded(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return [
        (round(lat, _COORD_DECIMALS), round(lon, _COORD_DECIMALS))
        for lat, lon in coords
    ]


def write_gpx(route: Route, path: Path | str, name: str) -> Path:
    """Write the out-and-back run as a one-track GPX file, for a watch."""
    gpx = gpxpy.gpx.GPX()
    track = gpxpy.gpx.GPXTrack(name=name)
    segment = gpxpy.gpx.GPXTrackSegment(
        [gpxpy.gpx.GPXTrackPoint(lat, lon) for lat, lon in _rounded(route.out_and_back)]
    )
    track.segments.append(segment)
    gpx.tracks.append(track)
    return _write(path, gpx.to_xml())


def write_geojson(route: Route, path: Path | str, name: str) -> Path:
    """Write the out-and-back run as one GeoJSON LineString feature."""
    feature = {
        "type": "Feature",
        "properties": {
            "name": name,
            "suburb": route.suburb,
            "km_one_way": round(route.metres / 1000, 3),
            "km_out_and_back": round(route.out_and_back_m / 1000, 3),
        },
        "geometry": {
            "type": "LineString",
            "coordinates": [[lon, lat] for lat, lon in _rounded(route.out_and_back)],
        },
    }
    collection = {"type": "FeatureCollection", "features": [feature]}
    return _write(path, json.dumps(collection) + "\n")


WRITERS = {"gpx": write_gpx, "geojson": write_geojson}


def _write(path: Path | str, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
