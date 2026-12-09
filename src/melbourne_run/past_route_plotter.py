from hashlib import sha256
from pathlib import Path

import folium
import pandas as pd

from . import paths
from .parsers import get_parser_for

# The notebooks open the map through this name.
HTML_FILE = paths.ALL_ROUTES_HTML
CSV_COLUMNS = ["name", "id", "coords"]

# OpenStreetMap now refuses tile requests that carry no Referer header (the
# block image says so: "No referer sent. Access denied."). A browser never
# sends one for a page opened straight from disk, so all_routes.html has to be
# viewed over HTTP for the tiles to load - see serve_hint() below. The referrer
# policy is the one OSM's tile usage policy asks for; it makes sure the Referer
# is actually sent once the page *is* served from a URL.
TILES = "OpenStreetMap"
TILES_REFERRER_POLICY = "strict-origin-when-cross-origin"
SERVE_PORT = 8000


def add_basemap(route_map, **options):
    """Add the project's OSM basemap to a folium map built with ``tiles=None``.

    ``options`` go to :class:`folium.TileLayer`.
    """
    folium.TileLayer(TILES, referrerPolicy=TILES_REFERRER_POLICY, **options).add_to(
        route_map
    )
    return route_map


def serve_hint(html_file=HTML_FILE):
    html_file = Path(html_file).resolve()
    return (
        f"OSM tiles need a Referer, so open the map over HTTP, not from disk:\n"
        f"  uv run python -m http.server {SERVE_PORT} --directory {html_file.parent}\n"
        f"  then open http://localhost:{SERVE_PORT}/{html_file.name}"
    )


def route_color(filename):
    """Return a stable, dark-enough colour for a route filename."""
    digest = sha256(filename.encode()).digest()
    return f"rgb({digest[0] % 96}, {digest[1] % 96}, {160 + digest[2] % 96})"


def main():
    if not paths.GPX_DIR.is_dir():
        print(f"Could not find route directory: {paths.GPX_DIR}")
        return

    routes = []
    for path in sorted(paths.GPX_DIR.iterdir()):
        if not path.is_file():
            continue

        try:
            parser = get_parser_for(path)
        except ValueError:
            continue

        try:
            coords = parser.parse(path)
            if not coords:
                print(f"No coordinates found in {path}; skipping it.")
                continue
        except Exception as error:  # noqa: BLE001
            # Deliberately broad: skip an unreadable file, keep going.
            print(f"Could not parse {path}: {error}")
            continue

        routes.append(
            {
                "name": path.name,
                "id": path.name,
                "coords": coords,
            }
        )
        print(f"Parsed {path}")

    if not routes:
        print(f"No supported routes with coordinates found in {paths.GPX_DIR}.")
        return

    point_count = sum(len(route["coords"]) for route in routes)
    avg_lat = sum(lat for route in routes for lat, _ in route["coords"]) / point_count
    avg_lon = sum(lon for route in routes for _, lon in route["coords"]) / point_count
    route_map = add_basemap(
        folium.Map(location=(avg_lat, avg_lon), zoom_start=12, tiles=None)
    )

    for route in routes:
        folium.PolyLine(
            route["coords"],
            color=route_color(route["id"]),
            weight=3,
            opacity=0.7,
            tooltip=route["name"],
        ).add_to(route_map)

    route_map.save(HTML_FILE)
    pd.DataFrame(routes, columns=CSV_COLUMNS).drop_duplicates(
        subset="id", keep="last"
    ).to_csv(paths.ALL_ROUTES_CSV, index=False)

    print(f"All routes plotted → {HTML_FILE}")
    print(serve_hint())
    print(f"All routes saved → {paths.ALL_ROUTES_CSV}")


if __name__ == "__main__":
    main()
