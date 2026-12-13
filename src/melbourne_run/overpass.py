"""Overpass API calls that wait out a busy server, then try a backup one.

Every OpenStreetMap download goes through osmnx to an Overpass API server,
and the public ones are often at capacity: they answer 429, 502, 503 or 504
and ask clients to retry with exponential backoff. :func:`fetch` runs an
osmnx call that way. It retries the whole call on the configured server a few
times with growing, jittered waits, then moves on to a backup public server,
one server at a time, and raises :class:`OverpassBusyError` when none of them
answered. A server that cannot be reached, does not answer in time or cuts its
reply off mid-stream is retried the same way. Any other failure, such as a
malformed query, is raised at once.

Retrying the whole call is cheap: osmnx caches every successful sub-request
in ``cache/``, keyed by its URL, so a retry on the same server re-sends only
what failed.

This module imports osmnx only inside :func:`fetch`, so the CLI can catch
:class:`OverpassBusyError` without loading osmnx for every command.
"""

from __future__ import annotations

import random
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

# Public Overpass servers with worldwide data, tried in order after the one
# osmnx is configured with (by default the main instance, overpass-api.de).
# From "Public Overpass API instances" on the OpenStreetMap wiki,
# https://wiki.openstreetmap.org/wiki/Overpass_API#Public_Overpass_API_instances,
# which says VK Maps' instance may be used in any project.
BACKUP_ENDPOINTS = ("https://maps.vk.com/osm/tools/overpass/api",)

# The statuses an Overpass server answers with when it is at capacity or
# briefly down; worth waiting out. Any other error status will not clear.
BUSY_STATUS_CODES = frozenset({429, 502, 503, 504})


@dataclass(frozen=True)
class Backoff:
    """How many times to try each server, and how long to wait in between.

    The waits double from ``first_wait_s``, each shifted by up to ``jitter``
    of itself either way, so clients that failed together do not retry
    together. The defaults wait under a minute per server.

    ``budget_s`` caps the whole fetch, counting the time requests take as
    well as the waits: a slow server can take minutes to fail, and osmnx
    itself may pause before each request. Once it is spent, no server is
    retried, though each one not yet tried still gets one try.
    """

    attempts: int = 3
    first_wait_s: float = 15.0
    jitter: float = 0.25
    budget_s: float = 4 * 60

    def waits(self, rng: random.Random) -> list[float]:
        """The waits between this many attempts on one server."""
        return [
            self.first_wait_s * 2**retry * (1 + rng.uniform(-self.jitter, self.jitter))
            for retry in range(self.attempts - 1)
        ]


DEFAULT_BACKOFF = Backoff()


class OverpassBusyError(Exception):
    """Every Overpass server tried stayed busy or out of reach."""

    def __init__(self, hosts: Sequence[str]):
        super().__init__(hosts)
        self.hosts = list(hosts)

    def __str__(self) -> str:
        return (
            "The OpenStreetMap map server is busy (tried "
            f"{', '.join(self.hosts)}); try again in a few minutes."
        )


class _BusyResponse(Exception):
    """A server answered with one of :data:`BUSY_STATUS_CODES`."""

    def __init__(self, response: requests.Response):
        super().__init__(f"{response.status_code} {response.reason}")


def _raise_if_busy(response: requests.Response, *args, **kwargs) -> None:
    # A requests response hook, so the status is seen before osmnx handles
    # it: osmnx itself waits out 429 and 504 by retrying forever, silently.
    if response.status_code in BUSY_STATUS_CODES:
        raise _BusyResponse(response)


# A busy answer, a server that could not be reached or did not answer in
# time, or a reply cut off mid-stream. requests raises the middle two for the
# request and for osmnx's check of the server's /status before it, and
# ChunkedEncodingError when the connection drops while it reads a reply's body
# (urllib3's IncompleteRead), after the response hooks have run.
TRANSIENT_ERRORS = (
    _BusyResponse,
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


def _describe(error: Exception) -> str:
    """Why a server counts as busy, in a few words."""
    # ConnectTimeout is both a Timeout and a ConnectionError.
    if isinstance(error, requests.Timeout):
        return "no answer in time"
    if isinstance(error, requests.ConnectionError):
        return "could not connect"
    if isinstance(error, requests.exceptions.ChunkedEncodingError):
        return "reply cut off"
    return str(error)


def _host(url: str) -> str:
    return urlparse(url).netloc


def _report(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _with_busy_hook(requests_kwargs: dict) -> dict:
    """``requests_kwargs`` with :func:`_raise_if_busy` added to its hooks."""
    hooks = dict(requests_kwargs.get("hooks") or {})
    existing = hooks.get("response") or []
    if callable(existing):
        existing = [existing]
    hooks["response"] = [*existing, _raise_if_busy]
    return {**requests_kwargs, "hooks": hooks}


def fetch[T](
    call: Callable[[], T],
    *,
    backups: Sequence[str] = BACKUP_ENDPOINTS,
    backoff: Backoff = DEFAULT_BACKOFF,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    rng: random.Random | None = None,
    report: Callable[[str], None] = _report,
) -> T:
    """Return ``call()``, an osmnx Overpass download, waiting out busy servers.

    ``call`` is tried on osmnx's configured server, then on each of
    ``backups`` in turn, up to ``backoff.attempts`` times each within
    ``backoff.budget_s`` by ``clock``, with a line through ``report`` before
    every wait or switch. Servers are tried one at a time,
    never in parallel. osmnx's settings are restored afterwards, however it
    ends.

    Raises :class:`OverpassBusyError` naming every server tried when none
    answered; any error other than :data:`TRANSIENT_ERRORS` is raised as is.
    """
    import osmnx as ox

    settings = ox.settings
    rng = rng or random.Random()
    original_url = settings.overpass_url
    original_kwargs = settings.requests_kwargs
    endpoints = [original_url, *(url for url in backups if url != original_url)]
    hosts = [_host(url) for url in endpoints]

    deadline = clock() + backoff.budget_s
    settings.requests_kwargs = _with_busy_hook(original_kwargs)
    try:
        for index, endpoint in enumerate(endpoints):
            settings.overpass_url = endpoint
            if index:
                report(
                    f"{hosts[index - 1]} is still busy; trying the backup map "
                    f"server {hosts[index]}."
                )
            waits = backoff.waits(rng)
            for attempt in range(backoff.attempts):
                try:
                    return call()
                except TRANSIENT_ERRORS as error:
                    if attempt == len(waits):
                        break
                    wait = waits[attempt]
                    if clock() + wait > deadline:
                        break
                    report(
                        f"Map server {hosts[index]} is busy ({_describe(error)}); retrying "
                        f"in {wait:.0f} s (attempt {attempt + 2} of "
                        f"{backoff.attempts})..."
                    )
                    sleep(wait)
        raise OverpassBusyError(hosts)
    finally:
        settings.overpass_url = original_url
        settings.requests_kwargs = original_kwargs
