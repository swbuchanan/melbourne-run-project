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

from . import boundaries, run_store
from . import progress as progress_module

DEFAULT_OUTPUT_DIR = Path("publish")
MAP_FILENAME = "melbourne_progress.html"
DATA_FILENAME = "melbourne_progress.json"

PAGE_TITLE = "Running every suburb in Melbourne"

LOCAL_TZ = ZoneInfo("Australia/Melbourne")
NAME = boundaries.SUBURB_NAME_COLUMN

# Display-only simplification, on top of the 20 m already baked into the
# tracked polygons. At metro zoom the extra detail is invisible and only makes
# the page heavier.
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
HOME_COLOR = "#0d366b"
INK = "#0b0b0b"
INK_MUTED = "#52514e"
SURFACE = "#fcfcfb"

# How many of the most recent runs the published data file carries.
RECENT_RUNS = 8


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
        f'<span>{label}</span></div>'
        for low, _, color, label in RUN_BINS
        if max_runs >= low
    ]
    rows.append(
        f'<div style="display:flex;align-items:center;gap:.5rem;margin:.15rem 0">'
        f'<span style="width:1rem;height:.75rem;background:{UNVISITED_FILL};'
        f'border:1px solid {UNVISITED_LINE};border-radius:2px"></span>'
        f'<span>not yet run</span></div>'
    )
    return (
        f'<div style="position:fixed;bottom:1.25rem;left:1.25rem;z-index:9999;'
        f'background:{SURFACE};color:{INK};border:1px solid {UNVISITED_LINE};'
        f'border-radius:.3rem;padding:.6rem .75rem;'
        f'font:13px/1.35 system-ui,-apple-system,sans-serif;'
        f'box-shadow:0 1px 4px rgba(0,0,0,.18)">'
        f'<div style="font-weight:600;margin-bottom:.35rem">Runs through suburb</div>'
        f"{''.join(rows)}"
        f'<div style="margin-top:.4rem;color:{INK_MUTED}">'
        f'Orange lines are the runs themselves.</div>'
        f"</div>"
    )


def build_map(
    progress: progress_module.Progress,
    runs: list[run_store.Run],
    suburbs,
) -> folium.Map:
    """The published map: suburb coverage underneath, routes on top."""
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

    route_map = folium.Map(
        location=boundaries.HOME_LATLON, zoom_start=12, tiles=None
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

    km_by_run = dict(zip(progress.per_run["run"], progress.per_run["km"], strict=True))
    routes = folium.FeatureGroup(name="Runs", show=True).add_to(route_map)
    for run in runs:
        local = run.start.astimezone(LOCAL_TZ)
        folium.PolyLine(
            run.coords,
            color=ROUTE_COLOR,
            weight=2.5,
            opacity=0.85,
            tooltip=f"{local:%a %d %b %Y} - {km_by_run.get(run.id, 0):.1f} km",
        ).add_to(routes)

    folium.CircleMarker(
        boundaries.HOME_LATLON,
        radius=5,
        color=SURFACE,
        weight=2,
        fill=True,
        fill_color=HOME_COLOR,
        fill_opacity=1,
        tooltip="Home (Southbank)",
    ).add_to(route_map)

    folium.LayerControl(collapsed=True).add_to(route_map)
    route_map.get_root().html.add_child(folium.Element(_legend_html(max_runs)))

    visited = display[display["runs"] > 0]
    if not visited.empty:
        west, south, east, north = visited.total_bounds
        route_map.fit_bounds([[south, west], [north, east]])

    return route_map


def _finalise_html(path: Path) -> None:
    """Make folium's export a valid standalone document.

    Folium emits no ``<title>`` or ``lang``, and closes ``</body>`` before the
    script it appends. The site's own ``scripts/update-runs.sh`` patches the
    Canberra map the same way after the fact; doing it here keeps the site
    repo's copy step a plain file copy.
    """
    html = path.read_text()
    html = html.replace("<html>", '<html lang="en">', 1)
    if "<title>" not in html:
        html = html.replace("<head>", f"<head>\n    <title>{PAGE_TITLE}</title>", 1)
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
        "min_points": progress.min_points,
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
    _finalise_html(map_path)

    data_path = output_dir / DATA_FILENAME
    data_path.write_text(json.dumps(build_data(progress), indent=2) + "\n")

    print(f"\nWrote {map_path} ({map_path.stat().st_size / 1e6:.1f} MB)")
    print(f"Wrote {data_path}")
    return map_path, data_path


if __name__ == "__main__":
    main()
