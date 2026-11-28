"""The Strava code paths import from an installed environment.

The console script does not put the repository root on ``sys.path``, so these
tests run everything in a subprocess from a scratch directory. That is the
layout a fresh ``uv sync`` gives you, and the one that once broke with
``ModuleNotFoundError: No module named 'strava2gpx.src'``.

Nothing here touches the network, ``data/`` or a real ``.env``: dotenv loading
is disabled and every Strava variable is set to an empty string.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

# Cold imports of the geo stack are slow on a fresh CI runner.
TIMEOUT_SECONDS = 300

STRAVA_VARIABLES = (
    "STRAVA_CLIENT_ID",
    "STRAVA_CLIENT_SECRET",
    "STRAVA_VERIFY_TOKEN",
    "AUTH_CODE",
    "ACCESS_TOKEN",
    "REFRESH_TOKEN",
)


@pytest.fixture
def isolated_env():
    """An environment that cannot reach a real ``.env`` or real credentials."""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    # config.py's load_dotenv() searches upward from its own directory, not
    # from the working directory, so a repo-root .env would still be found.
    env["PYTHON_DOTENV_DISABLED"] = "1"
    # Empty rather than absent: with override=False an existing variable also
    # wins over anything dotenv might load, and config treats "" as unset.
    for name in STRAVA_VARIABLES:
        env[name] = ""
    return env


def _run(command, env, cwd):
    return subprocess.run(
        command,
        env=env,
        cwd=cwd,
        capture_output=True,
        check=False,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )


def test_update_console_script_reaches_missing_credentials(isolated_env, tmp_path):
    script = Path(sys.executable).parent / "melbourne-run"
    assert script.is_file(), f"console script not installed at {script}"
    # config raises on the first empty name an import statement reads, so
    # leave exactly one empty to make the message independent of import order.
    isolated_env["STRAVA_CLIENT_SECRET"] = "dummy"
    isolated_env["REFRESH_TOKEN"] = "dummy"

    result = _run([str(script), "update"], isolated_env, tmp_path)

    assert "ModuleNotFoundError" not in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Required environment variable STRAVA_CLIENT_ID is not set." in (
        result.stderr
    ), result.stderr
    assert result.returncode == 1


@pytest.mark.parametrize(
    "module", ["melbourne_run.all_activity_getter", "melbourne_run.strava_sync"]
)
def test_strava_modules_import(module, isolated_env, tmp_path):
    # Both modules read their credentials at import time, so give them
    # dummies; importing does not contact Strava.
    for name in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "REFRESH_TOKEN"):
        isolated_env[name] = "dummy"

    result = _run([sys.executable, "-c", f"import {module}"], isolated_env, tmp_path)

    assert result.returncode == 0, result.stderr
