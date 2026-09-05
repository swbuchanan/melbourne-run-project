from hashlib import sha256
from pathlib import Path

import folium
import pandas as pd

from .parsers import get_parser_for


DIR = Path('gpx')
HTML_FILE = 'all_routes.html'
CSV_FILE = 'all_routes.csv'
CSV_COLUMNS = ['name', 'id', 'coords']


def route_color(filename):
    """Return a stable, dark-enough colour for a route filename."""
    digest = sha256(filename.encode()).digest()
    return f'rgb({digest[0] % 96}, {digest[1] % 96}, {160 + digest[2] % 96})'


def main():
    if not DIR.is_dir():
        print(f"Could not find route directory: {DIR}")
        return

    routes = []
    for path in sorted(DIR.iterdir()):
        if not path.is_file():
            continue

        try:
            parser = get_parser_for(path)
        except ValueError:
            continue

        try:
            coords = parser.parse(path)
            if not coords:
                print(f'No coordinates found in {path}; skipping it.')
                continue
        except Exception as error:
            print(f'Could not parse {path}: {error}')
            continue

        routes.append({
            'name': path.name,
            'id': path.name,
            'coords': coords,
        })
        print(f'Parsed {path}')

    if not routes:
        print(f'No supported routes with coordinates found in {DIR}.')
        return

    point_count = sum(len(route['coords']) for route in routes)
    avg_lat = sum(
        lat for route in routes for lat, _ in route['coords']
    ) / point_count
    avg_lon = sum(
        lon for route in routes for _, lon in route['coords']
    ) / point_count
    route_map = folium.Map(location=(avg_lat, avg_lon), zoom_start=12)

    for route in routes:
        folium.PolyLine(
            route['coords'],
            color=route_color(route['id']),
            weight=3,
            opacity=0.7,
            tooltip=route['name'],
        ).add_to(route_map)

    route_map.save(HTML_FILE)
    pd.DataFrame(routes, columns=CSV_COLUMNS).drop_duplicates(
        subset='id', keep='last'
    ).to_csv(CSV_FILE, index=False)

    print(f'All routes plotted → {HTML_FILE}')
    print(f'All routes saved → {CSV_FILE}')


if __name__ == "__main__":
    main()
