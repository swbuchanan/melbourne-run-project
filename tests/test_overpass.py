"""Waiting out busy Overpass servers, without the network.

Requests never leave the process: :func:`serve` replaces requests' HTTP
adapter with canned answers per server, so the busy-status hook and osmnx's
own request code run for real. Waits go to a list instead of sleeping.
"""

import io
import itertools
import random
import sys
from http import HTTPStatus

import osmnx as ox
import pytest
import requests
import shapely
import urllib3
from osmnx import _http
from osmnx._errors import ResponseStatusCodeError

from melbourne_run import main, overpass

MAIN = "https://overpass-api.de/api"
BACKUP = "https://backup.example/api"
OTHER = "https://spare.example/api"

CAFE = {
    "elements": [
        {
            "type": "node",
            "id": 1,
            "lat": -37.82,
            "lon": 144.96,
            "tags": {"amenity": "cafe"},
        }
    ]
}
AREA = shapely.box(144.95, -37.83, 144.97, -37.81)

# An answer that starts a 200 reply, then drops the connection mid-body.
CUT_OFF = "cut off"


def serve(monkeypatch, answers):
    """Answer requests from ``answers``: host -> list of statuses or errors.

    Each request to a host takes the next answer in its list; the last one
    repeats. A status answers with :data:`CAFE` when 200, else with a plain
    text body. An exception instance is raised instead. :data:`CUT_OFF`
    answers 200 with a body that stops partway, so requests itself fails while
    reading it, as it does when a server drops the connection. Returns the
    hosts asked, in order.
    """
    asked = []

    def send(adapter, request, **kwargs):
        host = requests.utils.urlparse(request.url).netloc
        asked.append(host)
        queue = answers[host]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        if answer == CUT_OFF:
            body = requests.compat.json.dumps(CAFE).encode()
            raw = urllib3.HTTPResponse(
                body=io.BytesIO(body[: len(body) // 2]),
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                },
                status=200,
                preload_content=False,
                enforce_content_length=True,
            )
            return adapter.build_response(request, raw)
        response = requests.Response()
        response.status_code = answer
        response.reason = HTTPStatus(answer).phrase
        response.url = request.url
        response.request = request
        if answer == 200:
            response._content = requests.compat.json.dumps(CAFE).encode()
            response.headers["Content-Type"] = "application/json"
        else:
            response._content = b"This Overpass API server is currently at capacity."
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return asked


@pytest.fixture
def offline_osmnx(monkeypatch):
    """osmnx with no cache, no DNS pinning and no /status check."""
    monkeypatch.setattr(ox.settings, "overpass_url", MAIN)
    monkeypatch.setattr(ox.settings, "use_cache", False)
    monkeypatch.setattr(ox.settings, "overpass_rate_limit", False)
    monkeypatch.setattr(_http, "_config_dns", lambda url: None)


def osmnx_cafes():
    """A real osmnx Overpass download, as the graph and osm-gaps make."""
    return ox.features_from_polygon(AREA, {"amenity": True})


def fetch(call, waits, lines, backups=(BACKUP,)):
    return overpass.fetch(
        call,
        backups=backups,
        backoff=overpass.Backoff(attempts=3, first_wait_s=10, jitter=0.25),
        sleep=waits.append,
        rng=random.Random(0),
        report=lines.append,
    )


def test_a_busy_server_is_retried_with_growing_waits(monkeypatch, offline_osmnx):
    asked = serve(monkeypatch, {"overpass-api.de": [502, 504, 200]})
    waits, lines = [], []

    features = fetch(osmnx_cafes, waits, lines)

    assert features["amenity"].tolist() == ["cafe"]
    assert asked == ["overpass-api.de"] * 3
    first, second = waits
    assert 7.5 <= first <= 12.5
    assert 15 <= second <= 25
    assert lines == [
        (
            "Map server overpass-api.de is busy (502 Bad Gateway); retrying in "
            f"{first:.0f} s (attempt 2 of 3)..."
        ),
        (
            "Map server overpass-api.de is busy (504 Gateway Timeout); retrying in "
            f"{second:.0f} s (attempt 3 of 3)..."
        ),
    ]


def test_osmnx_own_endless_retry_on_429_is_bypassed(monkeypatch, offline_osmnx):
    # osmnx alone would sleep 55 s and retry 429 forever, silently.
    serve(monkeypatch, {"overpass-api.de": [429, 200]})
    waits, lines = [], []

    fetch(osmnx_cafes, waits, lines)

    assert len(waits) == 1
    assert "429 Too Many Requests" in lines[0]


def test_unreachable_and_slow_servers_are_retried(monkeypatch, offline_osmnx):
    serve(
        monkeypatch,
        {"overpass-api.de": [requests.ConnectionError(), requests.ReadTimeout(), 200]},
    )
    waits, lines = [], []

    fetch(osmnx_cafes, waits, lines)

    assert len(waits) == 2
    assert "(could not connect)" in lines[0]
    assert "(no answer in time)" in lines[1]


def test_a_reply_cut_off_mid_stream_is_retried(monkeypatch, offline_osmnx):
    asked = serve(monkeypatch, {"overpass-api.de": [CUT_OFF, 200]})
    waits, lines = [], []

    features = fetch(osmnx_cafes, waits, lines)

    assert features["amenity"].tolist() == ["cafe"]
    assert asked == ["overpass-api.de"] * 2
    assert len(waits) == 1
    assert "(reply cut off)" in lines[0]


def test_replies_that_keep_being_cut_off_end_as_busy(monkeypatch, offline_osmnx):
    asked = serve(
        monkeypatch, {"overpass-api.de": [CUT_OFF], "backup.example": [CUT_OFF]}
    )
    waits, lines = [], []

    with pytest.raises(overpass.OverpassBusyError) as raised:
        fetch(osmnx_cafes, waits, lines)

    assert asked == ["overpass-api.de"] * 3 + ["backup.example"] * 3
    assert len(waits) == 4
    assert raised.value.hosts == ["overpass-api.de", "backup.example"]


def test_a_server_that_stays_busy_gives_way_to_a_backup(monkeypatch, offline_osmnx):
    asked = serve(monkeypatch, {"overpass-api.de": [503], "backup.example": [200]})
    waits, lines = [], []

    features = fetch(osmnx_cafes, waits, lines)

    assert features["amenity"].tolist() == ["cafe"]
    assert asked == ["overpass-api.de"] * 3 + ["backup.example"]
    # No wait before trying another server, only between tries of one.
    assert len(waits) == 2
    assert lines[-1] == (
        "overpass-api.de is still busy; trying the backup map server backup.example."
    )


def test_when_every_server_stays_busy_it_names_them_all(monkeypatch, offline_osmnx):
    asked = serve(
        monkeypatch,
        {"overpass-api.de": [502], "backup.example": [503], "spare.example": [429]},
    )
    waits, lines = [], []

    with pytest.raises(overpass.OverpassBusyError) as raised:
        fetch(osmnx_cafes, waits, lines, backups=(BACKUP, OTHER))

    assert asked == (
        ["overpass-api.de"] * 3 + ["backup.example"] * 3 + ["spare.example"] * 3
    )
    assert len(waits) == 6
    assert str(raised.value) == (
        "The OpenStreetMap map server is busy (tried overpass-api.de, "
        "backup.example, spare.example); try again in a few minutes."
    )


def test_slow_failures_spend_the_budget_but_every_server_is_tried(
    monkeypatch, offline_osmnx
):
    asked = serve(monkeypatch, {"overpass-api.de": [504], "backup.example": [504]})
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    def slow_call():
        now[0] += 150  # each failure takes minutes, like a request timing out
        return osmnx_cafes()

    with pytest.raises(overpass.OverpassBusyError):
        overpass.fetch(
            slow_call,
            backups=(BACKUP,),
            backoff=overpass.Backoff(attempts=3, first_wait_s=10, budget_s=240),
            sleep=sleep,
            clock=lambda: now[0],
            rng=random.Random(0),
            report=lambda line: None,
        )

    # 150 s, a wait of about 10 s, 150 s: a further wait would end past the
    # 240 s budget, so the main server gets two tries and the backup one.
    assert asked == ["overpass-api.de"] * 2 + ["backup.example"]


def test_an_error_that_will_not_clear_is_not_retried(monkeypatch, offline_osmnx):
    asked = serve(monkeypatch, {"overpass-api.de": [400]})
    waits, lines = [], []

    with pytest.raises(ResponseStatusCodeError, match="400"):
        fetch(osmnx_cafes, waits, lines)

    assert asked == ["overpass-api.de"]
    assert waits == []
    assert lines == []


def test_the_configured_server_is_tried_first_and_only_once(monkeypatch, offline_osmnx):
    monkeypatch.setattr(ox.settings, "overpass_url", BACKUP)
    asked = serve(monkeypatch, {"backup.example": [503], "spare.example": [200]})

    fetch(osmnx_cafes, [], [], backups=(BACKUP, OTHER))

    assert asked == ["backup.example"] * 3 + ["spare.example"]


@pytest.mark.parametrize("answers", [[200], [503]])
def test_osmnx_settings_are_restored(monkeypatch, offline_osmnx, answers):
    def keep(response, *args, **kwargs):
        pass

    original_kwargs = {"verify": True, "hooks": {"response": keep}}
    monkeypatch.setattr(ox.settings, "requests_kwargs", original_kwargs)
    serve(monkeypatch, {"overpass-api.de": answers, "backup.example": answers})
    seen = []

    def call():
        seen.append((ox.settings.overpass_url, ox.settings.requests_kwargs))
        return osmnx_cafes()

    try:
        fetch(call, [], [])
    except overpass.OverpassBusyError:
        pass

    assert ox.settings.overpass_url == MAIN
    assert ox.settings.requests_kwargs is original_kwargs
    url, kwargs = seen[0]
    assert url == MAIN
    # The caller's own hooks and settings still apply during the fetch.
    assert kwargs["verify"] is True
    assert kwargs["hooks"]["response"][0] is keep


class _ExtremeRng(random.Random):
    """Always picks the given end of the jitter range."""

    def __init__(self, end: int):
        super().__init__(0)
        self.end = end

    def uniform(self, a, b):
        return b if self.end > 0 else a


@pytest.mark.parametrize("end", [-1, 1])
def test_the_default_backoff_waits_under_a_minute_per_server(end):
    waits = overpass.DEFAULT_BACKOFF.waits(_ExtremeRng(end))

    assert waits
    assert sum(waits) < 60
    # The server asks to double the wait after each failed retry.
    for earlier, later in itertools.pairwise(waits):
        assert later == pytest.approx(2 * earlier)
    assert overpass.DEFAULT_BACKOFF.budget_s <= 5 * 60


def test_the_cli_reports_busy_servers_in_one_line(monkeypatch, capsys):
    def plan(args):
        raise overpass.OverpassBusyError(["overpass-api.de", "backup.example"])

    monkeypatch.setattr(main, "plan", plan)
    monkeypatch.setattr(sys, "argv", ["melbourne-run", "plan"])

    status = main.main()

    assert status == 1
    out, err = capsys.readouterr()
    assert err == (
        "The OpenStreetMap map server is busy (tried overpass-api.de, "
        "backup.example); try again in a few minutes.\n"
    )
    assert "Traceback" not in out + err
