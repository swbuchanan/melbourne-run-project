"""Test-session setup: no test may read a real ``.env`` or real credentials."""

import os

# This must run before any test module imports melbourne_run.config, which
# calls load_dotenv() at import time and searches upward from the package
# directory, so a developer's real .env would otherwise be read. Modules that
# read credentials at import time (all_activity_getter, strava_sync) also need
# non-empty values to import at all. The dummies overwrite any real values in
# the shell, so no test can ever authenticate as anyone.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _name in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "REFRESH_TOKEN"):
    os.environ[_name] = "test-dummy"
