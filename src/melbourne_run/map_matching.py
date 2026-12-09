"""Where a run leaves the street graph.

A run is matched to the graph by geometry alone: every
:data:`SAMPLE_SPACING_M` metres along the run's line, the distance to the
nearest edge of the graph. Where that distance stays above
:data:`OFF_NETWORK_M` for at least :data:`MIN_STRETCH_M`, the run went
somewhere the graph has no way, and that part of the line is an
off-network :class:`Stretch`.

This replaces the nearest-node and shortest-path stitching of the old
``explore_map_matching`` notebook for finding gaps. Stitching asks a
different question - is the graph's route between two snapped nodes much
longer than the run? - which mixes GPS noise into every short hop and cannot
say where a missing way runs. Distance to the nearest edge answers "is there
a way here at all" directly, and a stretch traces the missing way's shape.

Everything is measured in metres in :data:`street_graph.PROJECTED_CRS`.

Known blind spots, inherent to measuring distance alone: a missing way
within :data:`OFF_NETWORK_M` of a mapped one (a footpath beside a road), and
a missing junction where two mapped ways pass close without meeting, are not
found.
"""

from __future__ import annotations

from dataclasses import dataclass

import geopandas as gpd
import networkx as nx
import numpy as np
import osmnx as ox
import shapely
from shapely.geometry import LineString, Point
from shapely.ops import substring

from .street_graph import PROJECTED_CRS

# How often the run's line is sampled. Stored runs are decimated to ~1 m, so
# a straight stretch can be one long segment; sampling along the line, not at
# its vertices, measures it evenly. Fine enough that a stretch's ends are
# placed to within a few metres, coarse enough to stay fast over every run.
SAMPLE_SPACING_M = 5.0

# Distance from the nearest graph edge beyond which a sample counts as off
# the network. Graph edges are street centrelines and paths, and a runner on
# a footpath is legitimately some way from the centreline: half a wide road's
# width, plus watch GPS error, which is a few metres in the open and well
# over 10 m between tall buildings. Below this, a sample is treated as on the
# network.
OFF_NETWORK_M = 30.0

# The shortest off-network stretch worth reporting, measured along the run.
# A single bad GPS fix makes a spike out and back that can cross the
# threshold for a few tens of metres; a missing path is longer than that.
MIN_STRETCH_M = 50.0

# Off-network stretches separated by less than this, measured along the
# run, are one stretch. Where a run hovers around OFF_NETWORK_M from the
# network, GPS noise flips samples back and forth across it, and each piece
# alone could be too short to report. Crossing a street is a longer return
# (about twice OFF_NETWORK_M), and does split a stretch: the missing ways on
# either side are separate corrections.
REJOIN_TOLERANCE_M = 25.0


@dataclass(frozen=True)
class Stretch:
    """A part of one run that is off the street graph.

    ``line`` is in :data:`PROJECTED_CRS`. ``max_offset_m`` is the furthest
    the stretch gets from the network: tens of metres can still be a wide
    road and GPS error; hundreds cannot.
    """

    run_id: str
    line: LineString
    max_offset_m: float

    @property
    def length_m(self) -> float:
        return self.line.length

    @property
    def midpoint(self) -> Point:
        return self.line.interpolate(0.5, normalized=True)


class NetworkIndex:
    """A spatial index of a graph's edges, for distance-to-network queries."""

    def __init__(self, graph: nx.MultiDiGraph):
        if graph.number_of_edges() == 0:
            raise ValueError("The street graph has no edges to match runs to.")
        edges = ox.convert.graph_to_gdfs(graph, nodes=False, fill_edge_geometry=True)
        self.geometries = edges.to_crs(PROJECTED_CRS).geometry.to_numpy()
        self.tree = shapely.STRtree(self.geometries)

    def distances(self, points) -> np.ndarray:
        """Distance from each of ``points`` to the nearest edge, in metres."""
        points = np.asarray(points)
        result = np.full(len(points), np.inf)
        if len(points) == 0:
            return result
        (inputs, _), found = self.tree.query_nearest(
            points, return_distance=True, all_matches=False
        )
        result[inputs] = found
        return result


def project_coords(coords) -> LineString:
    """A run's ``(lat, lon)`` trackpoints as a line in :data:`PROJECTED_CRS`."""
    lats, lons = zip(*coords, strict=True)
    points = gpd.GeoSeries(gpd.points_from_xy(lons, lats), crs="EPSG:4326")
    projected = points.to_crs(PROJECTED_CRS)
    return LineString(np.column_stack([projected.x, projected.y]))


def sample_positions(line: LineString, spacing: float = SAMPLE_SPACING_M):
    """Distances along ``line`` to sample at: every ``spacing``, and its end."""
    return np.append(np.arange(0.0, line.length, spacing), line.length)


def _spans(mask: np.ndarray) -> list[tuple[int, int]]:
    """``(first, last)`` index of each run of consecutive True values."""
    padded = np.concatenate([[False], mask, [False]]).astype(int)
    changes = np.flatnonzero(np.diff(padded))
    return [(int(start), int(end) - 1) for start, end in changes.reshape(-1, 2)]


def off_network_stretches(
    run_id: str,
    line: LineString,
    network: NetworkIndex,
    within=None,
) -> tuple[list[Stretch], float]:
    """The off-network stretches of one run's projected ``line``.

    ``within`` is the area, in :data:`PROJECTED_CRS`, over which the graph
    is complete: samples outside it are never off-network, since a graph
    that stops at its suburbs' edge says nothing about the streets beyond.
    ``None`` checks the whole line.

    Returns the stretches and the length of line checked, in metres.
    """
    if line.length == 0:
        return [], 0.0

    positions = sample_positions(line)
    points = shapely.line_interpolate_point(line, positions)
    distance = network.distances(points)
    inside = (
        np.ones(len(points), dtype=bool)
        if within is None
        else shapely.contains_xy(within, shapely.get_x(points), shapely.get_y(points))
    )
    checked_m = float(np.diff(positions)[inside[1:] & inside[:-1]].sum())

    spans = []
    for first, last in _spans(inside & (distance > OFF_NETWORK_M)):
        if spans:
            prev_first, prev_last = spans[-1]
            rejoin = slice(prev_last + 1, first)
            if (
                positions[first] - positions[prev_last] < REJOIN_TOLERANCE_M
                and inside[rejoin].all()
            ):
                spans[-1] = (prev_first, last)
                continue
        spans.append((first, last))

    stretches = []
    for first, last in spans:
        start, end = positions[first], positions[last]
        if end - start < MIN_STRETCH_M:
            continue
        stretches.append(
            Stretch(
                run_id=run_id,
                line=substring(line, start, end),
                max_offset_m=float(distance[first : last + 1].max()),
            )
        )
    return stretches, checked_m
