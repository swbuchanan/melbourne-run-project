"""Publish helpers: names, colour bins, the legend, the data file's shape and the
standalone HTML."""

import json
from datetime import datetime

import pytest
from builders import (
    IN_A,
    IN_B,
    on_toy_lat,
    toy_suburbs,
    utc,
    write_locality_list,
)

from melbourne_run import progress, publish, run_store
from melbourne_run.run_store import Run


def make_run(start, coords):
    return Run(id=run_store.run_id_for(start), start=start, coords=coords)


# 20:00 UTC is 07:00 the next morning in Melbourne (AEDT, UTC+11).
RUNS = [
    make_run(utc(2026, 11, 1, 20), on_toy_lat(*IN_A)),
    make_run(utc(2026, 11, 3, 20), on_toy_lat(*IN_A, *IN_B)),
    make_run(utc(2026, 11, 5, 20), on_toy_lat(*IN_B)),
]


@pytest.fixture
def computed():
    return progress.compute(RUNS, toy_suburbs())


@pytest.mark.parametrize(
    ("vicmap", "shown"),
    [
        ("MCKINNON", "McKinnon"),
        ("ST KILDA EAST", "St Kilda East"),
        ("BELLFIELD (GREATER MELBOURNE)", "Bellfield (Greater Melbourne)"),
        ("MACLEOD", "Macleod"),
        ("TEMPLESTOWE LOWER", "Templestowe Lower"),
    ],
)
def test_display_name(vicmap, shown):
    assert publish.display_name(vicmap) == shown


@pytest.mark.parametrize(
    ("runs", "label"),
    [
        (0, "not yet run"),
        (1, "1 run"),
        (2, "2-3 runs"),
        (3, "2-3 runs"),
        (4, "4-9 runs"),
        (9, "4-9 runs"),
        (10, "10+ runs"),
        (250, "10+ runs"),
    ],
)
def test_bin_for(runs, label):
    color, bin_label = publish._bin_for(runs)

    assert bin_label == label
    expected = {row[3]: row[2] for row in publish.RUN_BINS}
    assert color == expected.get(label, publish.UNVISITED_FILL)


def test_run_bins_are_contiguous():
    lows = [low for low, *_ in publish.RUN_BINS]
    highs = [high for _, high, *_ in publish.RUN_BINS]

    assert lows[0] == 1
    assert highs[-1] is None
    assert all(high + 1 == low for high, low in zip(highs, lows[1:], strict=False))


def test_legend_lists_only_bins_that_occur():
    legend = publish._legend_html(max_runs=3)

    assert "1 run" in legend
    assert "2-3 runs" in legend
    assert "4-9 runs" not in legend
    assert "10+ runs" not in legend
    assert "not yet run" in legend


def test_legend_with_nothing_run_still_explains_grey():
    legend = publish._legend_html(max_runs=0)

    assert "not yet run" in legend
    assert "1 run" not in legend


def test_build_data_shape(computed):
    data = publish.build_data(computed)

    assert set(data) == {
        "generated",
        "runs",
        "distance_km",
        "suburbs_total",
        "suburbs_visited",
        "suburbs_remaining",
        "percent_visited",
        "first_run",
        "latest_run",
        "min_points",
        "visited",
        "recent_runs",
    }
    assert json.loads(json.dumps(data)) == data, "must be plain JSON values"
    assert datetime.fromisoformat(data["generated"]).tzinfo is not None
    assert data["runs"] == 3
    assert data["distance_km"] == round(computed.total_km, 1)
    assert (data["suburbs_total"], data["suburbs_visited"]) == (3, 2)
    assert data["suburbs_remaining"] == 1
    assert data["percent_visited"] == 66.7
    assert data["min_points"] == 1


def test_build_data_dates_are_melbourne_dates(computed):
    data = publish.build_data(computed)

    assert data["first_run"] == "2026-11-02"
    assert data["latest_run"] == "2026-11-06"
    first_runs = {row["suburb"]: row["first_run"] for row in data["visited"]}
    assert first_runs == {"McKinnon": "2026-11-02", "St Kilda": "2026-11-04"}


def test_build_data_visited_suburbs(computed):
    visited = publish.build_data(computed)["visited"]

    # Same order as per_suburb: runs, then km, descending. Both have 2 runs,
    # and run 2 covers more ground in St Kilda.
    assert [row["suburb"] for row in visited] == ["St Kilda", "McKinnon"]
    assert [row["runs"] for row in visited] == [2, 2]
    assert visited[0]["km"] > visited[1]["km"]
    for row in visited:
        assert set(row) == {"suburb", "runs", "km", "first_run"}
        assert row["km"] == round(row["km"], 1)


def test_recent_runs_are_newest_first_with_new_suburbs(computed):
    recent = publish.build_data(computed)["recent_runs"]

    assert [row["date"] for row in recent] == ["2026-11-06", "2026-11-04", "2026-11-02"]
    assert [row["suburbs"] for row in recent] == [
        ["St Kilda"],
        ["McKinnon", "St Kilda"],
        ["McKinnon"],
    ]
    assert [row["new_suburbs"] for row in recent] == [[], ["St Kilda"], ["McKinnon"]]


def test_recent_runs_are_capped():
    many = [make_run(utc(2026, 10, day, 20), on_toy_lat(*IN_A)) for day in range(1, 13)]

    recent = publish.build_data(progress.compute(many, toy_suburbs()))["recent_runs"]

    assert len(recent) == publish.RECENT_RUNS
    assert recent[0]["date"] == "2026-10-13"


def test_finalise_html(tmp_path):
    path = tmp_path / "map.html"
    path.write_text(
        "<!DOCTYPE html>\n<html>\n<head>\n</head>\n<body>\n<div></div>\n"
        "</body>\n<script>\nmap();\n</script>\n</html>"
    )

    publish._finalise_html(path)
    html = path.read_text()

    assert html.startswith('<!DOCTYPE html>\n<html lang="en">')
    assert f"<title>{publish.PAGE_TITLE}</title>" in html
    assert html.count("</body>") == 1
    assert html.index("map();") < html.index("</body>")
    assert html.endswith("</body>\n</html>")


def test_finalise_html_keeps_an_existing_title(tmp_path):
    path = tmp_path / "map.html"
    path.write_text(
        "<html>\n<head><title>Mine</title></head>\n<body>\n</body>\n</html>"
    )

    publish._finalise_html(path)

    assert "<title>Mine</title>" in path.read_text()
    assert publish.PAGE_TITLE not in path.read_text()


def test_build_map_renders_offline(computed, tmp_path):
    route_map = publish.build_map(computed, RUNS, toy_suburbs())
    path = tmp_path / "map.html"
    route_map.save(str(path))
    publish._finalise_html(path)
    html = path.read_text()

    assert "Mckinnon" not in html and "McKinnon" in html
    assert publish.ROUTE_COLOR in html
    assert "Home (Southbank)" in html
    assert html.rstrip().endswith("</body>\n</html>")


def test_main_writes_both_artefacts(tmp_path, monkeypatch):
    # main() loads the tracked inputs through the loaders' default paths. Those
    # defaults are bound when run_store and progress are imported, so patching
    # melbourne_run.paths cannot reach them: swap in zero-argument loaders that
    # read scratch copies instead, which also fail if main() passes a path.
    tracked = tmp_path / "tracked_data"
    tracked.mkdir()
    store_path = tracked / "melbourne_runs.json"
    suburbs_path = tracked / "suburbs_publish.geojson"
    run_store.save(RUNS, store_path)
    toy_suburbs().to_file(suburbs_path, driver="GeoJSON")
    localities_path = write_locality_list(tracked / "melbourne_localities.csv")
    load_runs = run_store.load
    load_suburbs = progress.load_publish_suburbs
    monkeypatch.setattr(run_store, "load", lambda: load_runs(store_path))
    monkeypatch.setattr(
        progress,
        "load_publish_suburbs",
        lambda: load_suburbs(suburbs_path, localities_path=localities_path),
    )

    map_path, data_path = publish.main(tmp_path / "out")

    assert map_path == tmp_path / "out" / publish.MAP_FILENAME
    assert data_path == tmp_path / "out" / publish.DATA_FILENAME
    assert "<title>" in map_path.read_text()
    data = json.loads(data_path.read_text())
    assert (data["runs"], data["suburbs_visited"], data["suburbs_total"]) == (3, 2, 3)
