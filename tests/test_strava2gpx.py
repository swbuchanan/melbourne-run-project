"""The vendored Strava client's token refresh, against a fake token endpoint.

The client's HTTP session is replaced before any request, so nothing goes
over the network. These pin what the unattended workflow relies on: a refused
token is told apart from a network failure, a rotated refresh token is kept,
and no token value reaches the log.
"""

import asyncio
import logging

import aiohttp
import pytest
from yarl import URL

from melbourne_run.strava2gpx import Strava2GPX, Strava2GPXError, StravaAuthError

OLD = "old-dummy-refresh"
NEW = "new-dummy-refresh"
ACCESS = "dummy-access"
TOKEN_URL = URL("https://www.strava.com/api/v3/oauth/token")


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self.payload = payload

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=aiohttp.RequestInfo(TOKEN_URL, "POST", {}, TOKEN_URL),
                history=(),
                status=self.status,
                message="error",
            )

    async def json(self):
        return self.payload


class FakeSession:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.posted = []

    async def post(self, url, data):
        self.posted.append((url, data))
        return self.response

    async def close(self):
        pass


def refresh(status: int, payload: dict) -> Strava2GPX:
    """Run refresh_access_token against one canned response; the client."""

    async def go():
        client = Strava2GPX("dummy-id", "dummy-secret", OLD)
        await client.session.close()
        client.session = FakeSession(FakeResponse(status, payload))
        try:
            await client.refresh_access_token()
        finally:
            await client.close()
        return client

    return asyncio.run(go())


def test_refresh_keeps_a_rotated_refresh_token():
    client = refresh(200, {"access_token": ACCESS, "refresh_token": NEW})

    assert client.access_token == ACCESS
    assert client.refresh_token == NEW
    assert client.refresh_token_rotated


def test_refresh_with_the_same_refresh_token_is_not_a_rotation():
    client = refresh(200, {"access_token": ACCESS, "refresh_token": OLD})

    assert client.refresh_token == OLD
    assert not client.refresh_token_rotated


@pytest.mark.parametrize("status", [400, 401])
def test_a_refused_token_raises_strava_auth_error(status):
    with pytest.raises(StravaAuthError, match=f"HTTP {status}"):
        refresh(status, {"message": "Bad Request"})


@pytest.mark.parametrize("status", [429, 500, 503])
def test_other_http_failures_are_not_auth_errors(status):
    with pytest.raises(Strava2GPXError) as raised:
        refresh(status, {})

    assert not isinstance(raised.value, StravaAuthError)


def test_no_token_value_reaches_the_log(caplog):
    caplog.set_level(logging.DEBUG, logger="melbourne_run.strava2gpx")

    refresh(200, {"access_token": ACCESS, "refresh_token": NEW})
    with pytest.raises(Strava2GPXError, match="missing access_token"):
        # A malformed reply that still carries a token value.
        refresh(200, {"refresh_token": NEW, "errors": []})

    assert "refresh_token" in caplog.text  # the field names are logged...
    for value in (OLD, NEW, ACCESS, "dummy-secret"):
        assert value not in caplog.text  # ...never the values
