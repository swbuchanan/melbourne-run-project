"""Test-session setup: no test may read a real ``.env`` or real credentials.

Also the ``stub_strava`` fixture, which stands in for the Strava client.
"""

import os
from typing import ClassVar

import pytest

# This must run before any test module imports melbourne_run.config, which
# calls load_dotenv() at import time and searches upward from the package
# directory, so a developer's real .env would otherwise be read. Modules that
# read credentials at import time (all_activity_getter, strava_sync) also need
# non-empty values to import at all. The dummies overwrite any real values in
# the shell, so no test can ever authenticate as anyone.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _name in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "REFRESH_TOKEN"):
    os.environ[_name] = "test-dummy"


class StubStrava:
    """Just enough of Strava2GPX for strava_sync.sync(), with no HTTP at all.

    It lists one page of ``activities`` and then none, and serves each
    activity's ``latlng`` stream from ``streams_by_id``. Set ``rotated_token``
    to have connect() behave as if Strava issued a new refresh token, or
    ``connect_error`` to have it raise.
    """

    activities: ClassVar[list[dict]] = []
    streams_by_id: ClassVar[dict[int, list]] = {}
    instances: ClassVar[list["StubStrava"]] = []
    rotated_token: ClassVar[str | None] = None
    connect_error: ClassVar[Exception | None] = None

    def __init__(self, client_id, client_secret, refresh_token):
        self.refresh_token = refresh_token
        self.refresh_token_rotated = False
        self.streams = {"latlng": 1, "altitude": 1, "heartrate": 0}
        self.requested_after = []
        self.closed = False
        self.instances.append(self)

    async def connect(self):
        if self.connect_error is not None:
            raise self.connect_error
        if self.rotated_token is not None:
            self.refresh_token = self.rotated_token
            self.refresh_token_rotated = True

    async def get_strava_activities(self, page=1, after=None):
        self.requested_after.append(after)
        return list(self.activities) if page == 1 else []

    async def get_data_stream(self, activity_id):
        return {"latlng": {"data": self.streams_by_id.get(activity_id, [])}}

    async def close(self):
        self.closed = True


@pytest.fixture
def stub_strava(monkeypatch):
    """Replace strava_sync's Strava client with a fresh StubStrava subclass."""
    from melbourne_run import strava_sync

    # A fresh subclass per test, so no class-level state leaks between tests.
    class Stub(StubStrava):
        activities: ClassVar[list[dict]] = []
        streams_by_id: ClassVar[dict[int, list]] = {}
        instances: ClassVar[list[StubStrava]] = []

    monkeypatch.setattr(strava_sync, "Strava2GPX", Stub)
    return Stub
