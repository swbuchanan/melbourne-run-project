import os
from pathlib import Path
from typing import BinaryIO

from fitparse import FitFile

from .base import Coords, RouteParser


class FitParser(RouteParser):
    def can_parse(self, path: Path) -> bool:
        return path.suffix.lower() == ".fit"

    def parse(self, source: Path | BinaryIO) -> Coords:
        # fitparse takes a str or a file object, not a pathlib.Path.
        if isinstance(source, os.PathLike):
            source = os.fspath(source)
        fitfile = FitFile(source)
        coords = []

        for record in fitfile.get_messages("record"):
            lat = record.get_value("position_lat")
            lon = record.get_value("position_long")
            if lat is not None and abs(lat) > 2**10:
                lat = lat * 180 / 2**31
            if lon is not None and abs(lon) > 2**10:
                lon = lon * 180 / 2**31
            if lat is not None and lon is not None:
                coords.append((lat, lon))  # Convert to degrees

        return coords
