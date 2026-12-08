"""Small hand-built inputs for the tests: toy suburbs, GPX and FIT files.

They are built in code rather than checked in, because ``.gitignore`` ignores
``*.json``, ``data/`` and ``gpx/`` anywhere in the tree.
"""

import gzip
import math
import re
import struct
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import folium
import geopandas as gpd
import networkx as nx
from shapely.geometry import LineString, Polygon, box

REPO_ROOT = Path(__file__).resolve().parents[1]
TRACKED_DATA = REPO_ROOT / "tracked_data"
TRACKED_RUNS = TRACKED_DATA / "melbourne_runs.json"
TRACKED_SUBURBS = TRACKED_DATA / "suburbs_publish.geojson"
TRACKED_LOCALITIES = TRACKED_DATA / "melbourne_localities.csv"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Scalar great-circle distance, independent of progress._haversine_m."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((phi2 - phi1) / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6_371_000.0 * math.asin(math.sqrt(a))


# --- Toy suburbs -----------------------------------------------------------
# Three boxes inside the Melbourne bounding box, on one line of latitude with
# gaps between them, so a point lies in at most one and none lies on an edge
# (``within`` excludes boundary points). The names exercise
# publish.display_name's casing rules.

TOY_LAT = -37.89
SUBURB_A = "MCKINNON"
SUBURB_B = "ST KILDA"
SUBURB_C = "BELLFIELD (GREATER MELBOURNE)"
TOY_BOXES = {
    SUBURB_A: box(144.90, -37.90, 144.92, -37.88),
    SUBURB_B: box(144.95, -37.90, 144.97, -37.88),
    SUBURB_C: box(145.00, -37.90, 145.02, -37.88),
}
# Longitudes on TOY_LAT: strictly inside A or B, or in the gap between them.
IN_A = (144.905, 144.910, 144.915)
GAP = 144.935
IN_B = (144.955, 144.960)


def toy_suburbs() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {"LOCALITY_NAME": list(TOY_BOXES)},
        geometry=list(TOY_BOXES.values()),
        crs="EPSG:4326",
    )


def write_locality_list(path: Path, names=TOY_BOXES) -> Path:
    """A frozen locality list naming ``names``, by default the toy suburbs."""
    path.write_text("LOCALITY_NAME\n" + "".join(f"{name}\n" for name in names))
    return path


def on_toy_lat(*lons: float) -> list[tuple[float, float]]:
    return [(TOY_LAT, lon) for lon in lons]


# --- Lengths in metres -----------------------------------------------------
# The tracker measures every length in GDA2020 / MGA zone 55. These helpers
# project with geopandas directly, not through progress.

METRIC_CRS = "EPSG:7855"


def to_metric(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """(lat, lon) points as (x, y) metres in :data:`METRIC_CRS`."""
    lats, lons = zip(*coords, strict=True)
    points = gpd.GeoSeries(gpd.points_from_xy(lons, lats), crs="EPSG:4326")
    return list(points.to_crs(METRIC_CRS).get_coordinates().itertuples(index=False))


def metric_segments(coords: list[tuple[float, float]]) -> list[LineString]:
    """The straight segments between consecutive (lat, lon) points, in metres."""
    return [LineString(pair) for pair in pairwise(to_metric(coords))]


def metric_km(coords: list[tuple[float, float]]) -> float:
    """Length of the polyline through ``coords`` (lat, lon), in kilometres."""
    return sum(segment.length for segment in metric_segments(coords)) / 1000


# Shapes laid out in metres, east and north of a point in the south-east of
# the Melbourne box, well away from home and from the toy boxes above.
METRIC_ORIGIN_LATLON = (-37.95, 145.10)


def from_metres(*xy: tuple[float, float]) -> list[tuple[float, float]]:
    """(lat, lon) of points given in metres east and north of the origin."""
    origin = to_metric([METRIC_ORIGIN_LATLON])[0]
    points = gpd.GeoSeries(
        gpd.points_from_xy(
            [origin[0] + x for x, _ in xy], [origin[1] + y for _, y in xy]
        ),
        crs=METRIC_CRS,
    ).to_crs("EPSG:4326")
    return list(zip(points.y, points.x, strict=True))


def metre_boxes(**corners: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    """Suburbs given as ``NAME=(west, south, east, north)`` boxes in metres.

    Corners are converted with :func:`from_metres`, as runs are, so a run
    given the same corner in metres lands exactly on it.
    """
    polygons = []
    for west, south, east, north in corners.values():
        ring = from_metres((west, south), (east, south), (east, north), (west, north))
        polygons.append(Polygon([(lon, lat) for lat, lon in ring]))
    return gpd.GeoDataFrame(
        {"LOCALITY_NAME": list(corners)}, geometry=polygons, crs="EPSG:4326"
    )


def metre_graph(
    nodes: dict[int, tuple[float, float]], ways: dict[int, list[int]]
) -> nx.MultiDiGraph:
    """A walk graph shaped like osmnx's, laid out in metres from the origin.

    ``nodes`` maps a node id to (east, north) metres; each of ``ways`` is an
    OSM way id and the nodes it runs through, added in both directions with
    that id as the edges' ``osmid``, as osmnx does for a two-way street.
    """
    graph = nx.MultiDiGraph(crs="epsg:4326")
    ids = list(nodes)
    for node, (lat, lon) in zip(ids, from_metres(*nodes.values()), strict=True):
        graph.add_node(node, y=lat, x=lon, street_count=2)
    for way_id, way_nodes in ways.items():
        for u, v in pairwise(way_nodes):
            length = math.dist(nodes[u], nodes[v])
            graph.add_edge(u, v, osmid=way_id, length=length, highway="footway")
            graph.add_edge(v, u, osmid=way_id, length=length, highway="footway")
    return graph


def elements_of(route_map: folium.Map, kind: type) -> list:
    """Every element of type ``kind`` on ``route_map``, however deeply nested."""
    found, stack = [], [route_map]
    while stack:
        element = stack.pop()
        if isinstance(element, kind):
            found.append(element)
        stack.extend(element._children.values())
    return found


def route_lines(route_map: folium.Map) -> list[folium.PolyLine]:
    """Every PolyLine on ``route_map``, however deeply it is nested."""
    return elements_of(route_map, folium.PolyLine)


def route_points(route_map: folium.Map) -> list[tuple[float, float]]:
    """Every (lat, lon) drawn as a route: each PolyLine holds a list of pieces."""
    return [
        point
        for line in route_lines(route_map)
        for piece in line.locations
        for point in piece
    ]


# Two numbers separated by a comma, as a coordinate pair is written in JSON and
# JavaScript. The lookahead finds overlapping pairs, so every adjacent two in a
# list of coordinates is tried.
_NUMBER_PAIR = re.compile(r"(?=(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+))")


def home_leaks(text: str, home: tuple[float, float]) -> list[str]:
    """Ways ``text``, a published artefact, gives away ``home``.

    The coordinates written as a pair in any number format (``-37.8226``,
    ``-37.82260``) and either order, (lat, lon) as folium writes them or
    (lon, lat) as GeoJSON does; or the word "Home" from a marker's label.
    A lone coordinate is not a leak: real traces can share home's latitude
    kilometres away.
    """
    lat, lon = home
    pairs = {(float(a), float(b)) for a, b in _NUMBER_PAIR.findall(text)}
    leaks = [
        f"coordinates {pair}" for pair in [(lat, lon), (lon, lat)] if pair in pairs
    ]
    if "Home" in text:
        leaks.append('the word "Home"')
    return leaks


# --- GPX -------------------------------------------------------------------


def gpx_document(*segments: list[tuple[float, float]]) -> str:
    """A GPX 1.1 document with one track holding ``segments`` of (lat, lon)."""
    body = "".join(
        "<trkseg>"
        + "".join(f'<trkpt lat="{lat}" lon="{lon}"></trkpt>' for lat, lon in segment)
        + "</trkseg>"
        for segment in segments
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="tests" '
        'xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><name>test</name>{body}</trk></gpx>\n"
    )


def write_gpx(path: Path, *segments: list[tuple[float, float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(gpx_document(*segments))
    return path


# --- FIT -------------------------------------------------------------------
# fitparse only reads FIT files, so the minimal file is assembled by hand: a
# 14-byte header, one definition message for the global "record" message
# (number 20) with position_lat and position_long as little-endian sint32
# semicircles, one data message per point, and the trailing file CRC.

FIT_RECORD_MESSAGE = 20
FIT_SINT32 = 0x85
FIT_SINT32_INVALID = 0x7FFFFFFF
_FIT_PROTOCOL_VERSION = 0x10
_FIT_PROFILE_VERSION = 2132
_FIT_CRC_TABLE = (
    0x0000,
    0xCC01,
    0xD801,
    0x1400,
    0xF001,
    0x3C00,
    0x2800,
    0xE401,
    0xA001,
    0x6C00,
    0x7800,
    0xB401,
    0x5000,
    0x9C01,
    0x8801,
    0x4400,
)


def _fit_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        for nibble in (byte & 0xF, byte >> 4):
            tmp = _FIT_CRC_TABLE[crc & 0xF]
            crc = (crc >> 4) & 0x0FFF
            crc ^= tmp ^ _FIT_CRC_TABLE[nibble]
    return crc


def degrees_to_semicircles(degrees: float) -> int:
    return round(degrees * 2**31 / 180)


def fit_bytes(points: list[tuple[int, int]]) -> bytes:
    """A FIT file of ``record`` messages from raw (lat, lon) semicircle pairs."""
    # Definition: header byte (definition, local type 0), reserved,
    # architecture (0 = little-endian), global message number, field count,
    # then (field number, size, base type) per field.
    definition = bytes([0x40, 0, 0]) + struct.pack("<HB", FIT_RECORD_MESSAGE, 2)
    definition += bytes([0, 4, FIT_SINT32, 1, 4, FIT_SINT32])
    records = b"".join(struct.pack("<Bii", 0x00, lat, lon) for lat, lon in points)
    data = definition + records

    header = struct.pack(
        "<BBHI4s",
        14,
        _FIT_PROTOCOL_VERSION,
        _FIT_PROFILE_VERSION,
        len(data),
        b".FIT",
    )
    header += struct.pack("<H", _fit_crc(header))
    body = header + data
    return body + struct.pack("<H", _fit_crc(body))


def write_fit(path: Path, points: list[tuple[int, int]]) -> Path:
    payload = fit_bytes(points)
    if path.suffix == ".gz":
        payload = gzip.compress(payload)
    path.write_bytes(payload)
    return path
