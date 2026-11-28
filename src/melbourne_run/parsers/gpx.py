from pathlib import Path

import gpxpy

from .base import Coords, RouteParser


class GPXParser(RouteParser):
    def can_parse(self, path: Path) -> bool:
        return path.suffix.lower() == ".gpx"

    def parse(self, source: Path) -> Coords:
        with open(source) as gpx_file:
            gpx = gpxpy.parse(gpx_file)

        coords = []
        for track in gpx.tracks:
            for segment in track.segments:
                for point in segment.points:
                    coords.append((point.latitude, point.longitude))

        return coords
