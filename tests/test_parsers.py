"""GPX and FIT route parsers, and choosing a parser by filename."""

from pathlib import Path

import pytest
from builders import (
    FIT_SINT32_INVALID,
    degrees_to_semicircles,
    fit_bytes,
    write_fit,
    write_gpx,
)
from fitparse import FitFile

from melbourne_run.parsers import get_parser_for
from melbourne_run.parsers.fit import FitParser
from melbourne_run.parsers.fit_gz import FitGzParser
from melbourne_run.parsers.gpx import GPXParser

# Not symmetric in lat/lon, so a swapped axis cannot pass.
POINTS = [(-37.8226, 144.9648), (-37.8231, 144.9655), (-37.8240, 144.9671)]


@pytest.mark.parametrize(
    ("name", "parser_type"),
    [
        ("run_2026-11-05T19:30:00Z.gpx", GPXParser),
        ("RUN.GPX", GPXParser),
        ("activity.fit", FitParser),
        ("ACTIVITY.FIT", FitParser),
        ("activity.fit.gz", FitGzParser),
    ],
)
def test_parser_is_chosen_by_extension(name, parser_type):
    assert isinstance(get_parser_for(Path(name)), parser_type)


@pytest.mark.parametrize("name", ["notes.txt", "activity.tcx", "gpx"])
def test_unsupported_extension_raises(name):
    with pytest.raises(ValueError, match="No parser found"):
        get_parser_for(Path(name))


def test_gpx_returns_lat_lon_pairs_in_track_order(tmp_path):
    path = write_gpx(tmp_path / "run.gpx", POINTS[:2], POINTS[2:])

    assert GPXParser().parse(path) == POINTS


def test_gpx_without_trackpoints_is_empty(tmp_path):
    path = write_gpx(tmp_path / "run.gpx")

    assert GPXParser().parse(path) == []


def test_gpx_garbage_raises(tmp_path):
    path = tmp_path / "run.gpx"
    path.write_text("<gpx><trk><trkseg><trkpt lat=")

    with pytest.raises(Exception):  # noqa: B017
        # gpxpy's error type varies with the XML backend; any error will do.
        GPXParser().parse(path)


def test_handmade_fit_file_is_valid():
    # Guards the fixture itself: fitparse checks the CRCs and the layout.
    records = list(
        FitFile(fit_bytes([(1, 2)])).get_messages("record"),
    )

    assert [r.get_value("position_lat") for r in records] == [1]


def _semicircles(points):
    return [
        (degrees_to_semicircles(lat), degrees_to_semicircles(lon))
        for lat, lon in points
    ]


def _approx(points):
    """Within 1e-7 degrees (about 1 cm): the semicircle rounding error."""
    return [pytest.approx(point, abs=1e-7) for point in points]


def _parse_fit_handle(path):
    with path.open("rb") as handle:
        return FitParser().parse(handle)


def test_fit_converts_semicircles_to_degrees(tmp_path):
    path = write_fit(tmp_path / "activity.fit", _semicircles(POINTS))

    assert _parse_fit_handle(path) == _approx(POINTS)


def test_fit_skips_records_without_a_position(tmp_path):
    lat, lon = _semicircles(POINTS[:1])[0]
    records = [
        (FIT_SINT32_INVALID, FIT_SINT32_INVALID),
        (lat, lon),
        (lat, FIT_SINT32_INVALID),
    ]
    path = write_fit(tmp_path / "activity.fit", records)

    assert _parse_fit_handle(path) == _approx(POINTS[:1])


@pytest.mark.xfail(
    strict=True,
    raises=TypeError,
    reason=(
        "Bug: FitParser.parse passes the Path straight to fitparse.FitFile, which "
        "accepts a str or a file object but not a pathlib.Path, so every .fit file "
        "found by get_parser_for (e.g. in past_route_plotter) fails to parse."
    ),
)
def test_fit_parses_a_path(tmp_path):
    path = write_fit(tmp_path / "activity.fit", _semicircles(POINTS))

    assert FitParser().parse(path) == _approx(POINTS)


def test_fit_gz_parses_a_path(tmp_path):
    path = write_fit(tmp_path / "activity.fit.gz", _semicircles(POINTS))

    assert FitGzParser().parse(path) == _approx(POINTS)
