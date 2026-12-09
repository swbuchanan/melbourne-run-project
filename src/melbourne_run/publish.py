"""Generate the published progress tracker for swbuchanan.github.io.

Two artefacts, both written to ``publish/``:

``melbourne_progress.html``
    A standalone folium map: suburb polygons shaded by how many runs have
    passed through them, with the routes themselves drawn on top. The site
    serves it both as a full page and inside an iframe in the project post.

``melbourne_progress.json``
    The headline numbers and tables, for Hugo to render as page content via
    ``site.Data``. Keeping the prose in the post and the numbers in a data
    file means a refresh touches only generated files.

The routes are trimmed around home before they are drawn
(:func:`trim_around`): every stretch of a trace within
:data:`PRIVACY_RADIUS_METRES` of :data:`boundaries.HOME_LATLON` is cut out,
because most runs start and finish there. Only the drawing is trimmed; the
stored runs and every number on the page still use the full traces. For the
same reason nothing else on the page is placed by home: there is no home
marker, and the map opens fitted to the drawn routes (:func:`_view_bounds`).

Colour follows the project's published palette: run count is a magnitude, so
it gets one blue hue stepped light-to-dark, with unvisited suburbs in a
neutral grey that is deliberately outside the ramp. Routes take the adjacent
orange so they stay legible over any blue step.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import folium
import numpy as np

from . import boundaries, paths, run_store
from . import progress as progress_module

DEFAULT_OUTPUT_DIR = paths.PUBLISH_DIR
MAP_FILENAME = "melbourne_progress.html"
DATA_FILENAME = "melbourne_progress.json"

PAGE_TITLE = "Running every suburb in Melbourne"

# The published data keeps its ``min_points`` key, from when a visit took this
# many trackpoints inside a suburb, so the file's shape does not change. The
# site does not read it. Visits now come from the route's line
# (progress.compute), where any length inside counts: the line's counterpart of
# the old loosest threshold, one point.
LEGACY_MIN_POINTS = 1

LOCAL_TZ = ZoneInfo("Australia/Melbourne")
NAME = boundaries.SUBURB_NAME_COLUMN

# Display-only simplification, on top of the simplification already baked
# into the tracked polygons (progress.SIMPLIFY_TOLERANCE). At metro zoom the
# extra detail is invisible and only makes the page heavier. It is applied to
# each polygon on its own, so neighbours on the map no longer meet exactly;
# the numbers never use these shapes.
DISPLAY_SIMPLIFY_METRES = 50

# Sequential blue ramp, light -> dark, from the published palette. Bins are
# chosen for the shape of the data rather than evenly: run counts are heavily
# skewed, with most suburbs visited once and home visited on nearly every run.
RUN_BINS = [
    (1, 1, "#b7d3f6", "1 run"),
    (2, 3, "#86b6ef", "2-3 runs"),
    (4, 9, "#3987e5", "4-9 runs"),
    (10, None, "#184f95", "10+ runs"),
]
UNVISITED_FILL = "#d7d5cf"
UNVISITED_LINE = "#b5b3ad"
ROUTE_COLOR = "#eb6834"
INK = "#0b0b0b"
INK_MUTED = "#52514e"
SURFACE = "#fcfcfb"

# Screen pixels kept clear around the routes when the map opens, so no route
# runs right up to the frame.
VIEW_PADDING_PX = 24

# How many of the most recent runs the published data file carries.
RECENT_RUNS = 8

# Published routes leave out everything within this distance of home. Most
# runs start and finish at home, so full traces would point straight at it:
# when this was set, 25 of the 30 tracked runs started within 500 m of
# HOME_LATLON, and that is the distance used here.
PRIVACY_RADIUS_METRES = 500


def display_name(suburb: str) -> str:
    """Vicmap stores locality names uppercase; the website shows them in prose."""
    pretty = suburb.title()
    # `str.title` lowercases the letter after "Mc"/"Mac" in Scottish names.
    return re.sub(r"\bMc([a-z])", lambda m: "Mc" + m.group(1).upper(), pretty)


def _bin_for(runs: int):
    for low, high, color, label in RUN_BINS:
        if runs >= low and (high is None or runs <= high):
            return color, label
    return UNVISITED_FILL, "not yet run"


def _legend_html(max_runs: int) -> str:
    """A fixed legend for the choropleth; folium has no built-in one.

    Only bins that actually occur are listed, so the legend never promises a
    shade the map does not contain.
    """
    rows = [
        f'<div style="display:flex;align-items:center;gap:.5rem;margin:.15rem 0">'
        f'<span style="width:1rem;height:.75rem;background:{color};'
        f'border:1px solid rgba(0,0,0,.25);border-radius:2px"></span>'
        f"<span>{label}</span></div>"
        for low, _, color, label in RUN_BINS
        if max_runs >= low
    ]
    rows.append(
        f'<div style="display:flex;align-items:center;gap:.5rem;margin:.15rem 0">'
        f'<span style="width:1rem;height:.75rem;background:{UNVISITED_FILL};'
        f'border:1px solid {UNVISITED_LINE};border-radius:2px"></span>'
        f"<span>not yet run</span></div>"
    )
    return (
        f'<div style="position:fixed;bottom:1.25rem;left:1.25rem;z-index:9999;'
        f"background:{SURFACE};color:{INK};border:1px solid {UNVISITED_LINE};"
        f"border-radius:.3rem;padding:.6rem .75rem;"
        f"font:13px/1.35 system-ui,-apple-system,sans-serif;"
        f'box-shadow:0 1px 4px rgba(0,0,0,.18)">'
        f'<div style="font-weight:600;margin-bottom:.35rem">Runs through suburb</div>'
        f"{''.join(rows)}"
        f'<div style="margin-top:.4rem;color:{INK_MUTED}">'
        f"Orange lines are the runs themselves.</div>"
        f"</div>"
    )


def _local_plane_m(coords, centre) -> np.ndarray:
    """(lat, lon) points as (east, north) metres from ``centre``.

    An equirectangular projection on the same sphere as
    :func:`progress._haversine_m`. Within a few kilometres of ``centre`` it
    agrees with the haversine distance to centimetres, which is all a
    straight segment's closest approach needs.
    """
    points = np.radians(np.asarray(coords, dtype=float))
    lat0, lon0 = np.radians(centre)
    east = (points[:, 1] - lon0) * np.cos(lat0)
    north = points[:, 0] - lat0
    return progress_module.EARTH_RADIUS_M * np.column_stack([east, north])


def _closest_approach_m(starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """Distance from the origin to each straight segment ``starts -> ends``."""
    direction = ends - starts
    length_sq = (direction**2).sum(axis=1)
    along = np.divide(
        -(starts * direction).sum(axis=1),
        length_sq,
        out=np.zeros_like(length_sq),
        where=length_sq > 0,
    )
    nearest = starts + np.clip(along, 0.0, 1.0)[:, None] * direction
    return np.hypot(nearest[:, 0], nearest[:, 1])


def trim_around(
    coords,
    centre: tuple[float, float] = boundaries.HOME_LATLON,
    radius_m: float = PRIVACY_RADIUS_METRES,
) -> list[list[tuple[float, float]]]:
    """The parts of a trace that stay at least ``radius_m`` from ``centre``.

    Every trackpoint closer than ``radius_m`` (haversine, in metres) is
    dropped, and so is every segment whose straight line passes closer than
    that, even when both of its ends are outside: decimated traces have
    segments hundreds of metres long, which could otherwise cut across the
    circle. What is left is returned as separate pieces, in trace order,
    because a gap is never bridged. That removes a run's start and finish
    near home, and also any stretch in the middle that passes back by it.

    Cuts fall on existing trackpoints rather than being interpolated onto
    the circle, so the published ends sit at varying distances beyond
    ``radius_m`` instead of on a crisp ring around ``centre``.
    Pieces of a single point draw nothing and are left out, so a run that
    never leaves the circle comes back as an empty list.
    """
    if len(coords) < 2:
        return []

    lats, lons = np.asarray(coords, dtype=float).T
    outside = progress_module._haversine_m(centre[0], centre[1], lats, lons) >= radius_m
    plane = _local_plane_m(coords, centre)
    keep_segment = (
        outside[:-1]
        & outside[1:]
        & (_closest_approach_m(plane[:-1], plane[1:]) >= radius_m)
    )

    pieces: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for index, keep in enumerate(keep_segment):
        if keep:
            if not current:
                current = [tuple(coords[index])]
            current.append(tuple(coords[index + 1]))
        elif current:
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return pieces


def _view_bounds(routes, visited, suburbs) -> list[list[float]]:
    """The ``[[south, west], [north, east]]`` box the published map opens on.

    The drawn route pieces when there are any, so the view frames what is on
    the map; otherwise the visited suburbs; otherwise every suburb. Never home
    itself, which the routes are trimmed to keep off the page.
    """
    points = [point for piece in routes for point in piece]
    if points:
        lats, lons = np.asarray(points, dtype=float).T
        south, west, north, east = lats.min(), lons.min(), lats.max(), lons.max()
    else:
        frame = visited if not visited.empty else suburbs
        west, south, east, north = frame.total_bounds
    return [[float(south), float(west)], [float(north), float(east)]]


def build_map(
    progress: progress_module.Progress,
    runs: list[run_store.Run],
    suburbs,
) -> folium.Map:
    """The published map: suburb coverage underneath, routes on top.

    Routes are drawn trimmed around home (:func:`trim_around`); their
    tooltips still give each run's full distance. The view is fitted to what
    is drawn (:func:`_view_bounds`), so home appears nowhere in the output.
    """
    display = suburbs[[NAME, "geometry"]].to_crs("EPSG:7855")
    display.geometry = display.geometry.simplify(
        DISPLAY_SIMPLIFY_METRES, preserve_topology=True
    )
    display = display.to_crs("EPSG:4326")

    tally = progress.per_suburb
    display = display.merge(
        tally[["runs", "km"]], left_on=NAME, right_index=True, how="left"
    )
    display["runs"] = display["runs"].fillna(0).astype(int)
    display["km"] = display["km"].fillna(0.0).round(1)
    display["Suburb"] = display[NAME].map(display_name)
    max_runs = int(display["runs"].max() or 0)

    km_by_run = dict(zip(progress.per_run["run"], progress.per_run["km"], strict=True))
    trimmed = [(run, trim_around(run.coords)) for run in runs]
    trimmed = [(run, pieces) for run, pieces in trimmed if pieces]
    bounds = _view_bounds(
        [piece for _, pieces in trimmed for piece in pieces],
        display[display["runs"] > 0],
        display,
    )
    (south, west), (north, east) = bounds

    # Folium needs an initial centre; fit_bounds below sets the real view.
    route_map = folium.Map(
        location=((south + north) / 2, (west + east) / 2), zoom_start=12, tiles=None
    )
    from .past_route_plotter import add_basemap

    add_basemap(route_map)

    def style(feature):
        count = feature["properties"]["runs"]
        if count == 0:
            return {
                "color": UNVISITED_LINE,
                "weight": 0.7,
                "fillColor": UNVISITED_FILL,
                "fillOpacity": 0.3,
            }
        color, _ = _bin_for(count)
        return {
            "color": color,
            "weight": 1.2,
            "fillColor": color,
            "fillOpacity": 0.65,
        }

    folium.GeoJson(
        display[["Suburb", "runs", "km", "geometry"]],
        name="Suburbs",
        style_function=style,
        highlight_function=lambda feature: {"weight": 3, "fillOpacity": 0.8},
        tooltip=folium.GeoJsonTooltip(
            fields=["Suburb", "runs", "km"],
            aliases=["Suburb", "Runs through it", "Kilometres inside"],
            sticky=True,
        ),
        smooth_factor=0.5,
    ).add_to(route_map)

    routes = folium.FeatureGroup(name="Runs", show=True).add_to(route_map)
    for run, pieces in trimmed:
        local = run.start.astimezone(LOCAL_TZ)
        folium.PolyLine(
            pieces,
            color=ROUTE_COLOR,
            weight=2.5,
            opacity=0.85,
            tooltip=f"{local:%a %d %b %Y} - {km_by_run.get(run.id, 0):.1f} km",
        ).add_to(routes)

    folium.LayerControl(collapsed=True).add_to(route_map)
    route_map.get_root().html.add_child(folium.Element(_legend_html(max_runs)))

    route_map.fit_bounds(bounds, padding=(VIEW_PADDING_PX, VIEW_PADDING_PX))

    return route_map


def finalise_html(path: Path, title: str = PAGE_TITLE) -> None:
    """Make folium's export a valid standalone document titled ``title``.

    Folium emits no ``<title>`` or ``lang``, and closes ``</body>`` before the
    script it appends. The site's own ``scripts/update-runs.sh`` patches the
    Canberra map the same way after the fact; doing it here keeps the site
    repo's copy step a plain file copy.
    """
    html = path.read_text()
    html = html.replace("<html>", '<html lang="en">', 1)
    if "<title>" not in html:
        html = html.replace("<head>", f"<head>\n    <title>{title}</title>", 1)
    # Move the single stray </body> to just before </html>.
    html = re.sub(r"\n\s*</body>\s*\n", "\n", html, count=1)
    html = html.replace("</html>", "</body>\n</html>", 1)
    path.write_text(html)


def _run_rows(progress: progress_module.Progress):
    """The most recent runs, newest first, noting which suburbs each unlocked."""
    seen: set[str] = set()
    rows = []
    for record in progress.per_run.itertuples():
        fresh = [suburb for suburb in record.suburbs if suburb not in seen]
        seen.update(record.suburbs)
        rows.append(
            {
                "date": record.start.astimezone(LOCAL_TZ).date().isoformat(),
                "km": round(float(record.km), 1),
                "suburbs": [display_name(name) for name in record.suburbs],
                "new_suburbs": [display_name(name) for name in fresh],
            }
        )
    return list(reversed(rows))[:RECENT_RUNS]


def build_data(progress: progress_module.Progress) -> dict:
    """The numbers the published page renders, as plain JSON-ready values."""
    per_run = progress.per_run
    visited = progress.per_suburb[progress.per_suburb["runs"] > 0]

    return {
        "generated": datetime.now(UTC).isoformat(timespec="seconds"),
        "runs": len(per_run),
        "distance_km": round(progress.total_km, 1),
        "suburbs_total": progress.suburbs_total,
        "suburbs_visited": progress.suburbs_visited,
        "suburbs_remaining": progress.suburbs_remaining,
        "percent_visited": round(
            100 * progress.suburbs_visited / max(progress.suburbs_total, 1), 1
        ),
        "first_run": (
            per_run["start"].min().astimezone(LOCAL_TZ).date().isoformat()
            if not per_run.empty
            else None
        ),
        "latest_run": (
            per_run["start"].max().astimezone(LOCAL_TZ).date().isoformat()
            if not per_run.empty
            else None
        ),
        "min_points": LEGACY_MIN_POINTS,
        "visited": [
            {
                "suburb": display_name(str(suburb)),
                "runs": int(row.runs),
                "km": round(float(row.km), 1),
                "first_run": row.first_run.astimezone(LOCAL_TZ).date().isoformat(),
            }
            for suburb, row in visited.iterrows()
        ],
        "recent_runs": _run_rows(progress),
    }


def main(output_dir: Path | str = DEFAULT_OUTPUT_DIR) -> tuple[Path, Path]:
    """Regenerate both published artefacts from the tracked run store."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    runs = run_store.load()
    suburbs = progress_module.load_publish_suburbs()
    progress = progress_module.compute(runs, suburbs)
    print(progress.summary())

    map_path = output_dir / MAP_FILENAME
    build_map(progress, runs, suburbs).save(str(map_path))
    finalise_html(map_path)

    data_path = output_dir / DATA_FILENAME
    data_path.write_text(json.dumps(build_data(progress), indent=2) + "\n")

    print(f"\nWrote {map_path} ({map_path.stat().st_size / 1e6:.1f} MB)")
    print(f"Wrote {data_path}")
    return map_path, data_path


if __name__ == "__main__":
    main()
