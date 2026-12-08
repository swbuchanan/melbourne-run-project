"""Default paths resolve against the repository root, not the current directory.

Each test runs in a subprocess from an empty scratch directory, which is where
the relative defaults used to break. Nothing here needs ``data/``, ``gpx/`` or
``.env``, and nothing touches the network.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from melbourne_run import paths, progress

# Cold imports of the geo stack are slow on a fresh CI runner.
TIMEOUT_SECONDS = 300

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def outside_env():
    """An environment that finds the repository only through the package."""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHON_DOTENV_DISABLED"] = "1"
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


def test_repo_root_is_the_checkout():
    assert paths.REPO_ROOT == REPO_ROOT


def test_status_from_outside_the_repo(outside_env, tmp_path):
    script = Path(sys.executable).parent / "melbourne-run"
    assert script.is_file(), f"console script not installed at {script}"

    result = _run([str(script), "status"], outside_env, tmp_path)

    assert result.returncode == 0, result.stderr
    # The figures for the run store as tracked in tracked_data/, which the
    # daily sync keeps adding to; test_tracked_data pins the numbers.
    assert result.stdout == progress.compute().summary() + "\n"
    assert "Suburbs:   " in result.stdout, result.stdout
    assert list(tmp_path.iterdir()) == []


def test_osmnx_cache_folder_is_anchored(outside_env, tmp_path):
    code = (
        "import osmnx as ox\n"
        "from melbourne_run import street_graph\n"
        "print(ox.settings.cache_folder)\n"
    )

    result = _run([sys.executable, "-c", code], outside_env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(REPO_ROOT / "cache")
    assert list(tmp_path.iterdir()) == []
