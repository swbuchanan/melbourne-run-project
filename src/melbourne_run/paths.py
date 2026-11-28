"""Where the project's files live, all anchored to the repository root.

Every default path in the package comes from here, so the code reads and
writes the same files whatever directory it is run from. Functions that take
an explicit path still accept one; only their defaults are defined here.

The root is the checkout this package is installed from: ``uv sync`` installs
the project in editable mode, so this file sits at
``<root>/src/melbourne_run/paths.py``. Set ``MELBOURNE_RUN_ROOT`` to use a
different checkout, for example from a non-editable install.
"""

import os
from pathlib import Path

ROOT_ENV_VAR = "MELBOURNE_RUN_ROOT"


def _find_repo_root() -> Path:
    override = os.environ.get(ROOT_ENV_VAR)
    if override:
        root = Path(override).expanduser().resolve()
        reason = f"{ROOT_ENV_VAR} is set to {override!r}"
    else:
        root = Path(__file__).resolve().parents[2]
        reason = "this package is not installed in editable mode from it"
    if not (root / "pyproject.toml").is_file():
        raise RuntimeError(
            f"Could not find the melbourne-run-project checkout: no "
            f"{root / 'pyproject.toml'}, because {reason}. Set {ROOT_ENV_VAR} "
            "to the repository root."
        )
    return root


REPO_ROOT = _find_repo_root()

# Gitignored: raw GIS source data and the caches derived from it.
DATA_DIR = REPO_ROOT / "data"
# Gitignored: the personal GPX archive, the only copy of every run.
GPX_DIR = REPO_ROOT / "gpx"
# Tracked: the small inputs the published tracker is built from.
TRACKED_DATA_DIR = REPO_ROOT / "tracked_data"
# Gitignored: the generated artefacts handed to the website.
PUBLISH_DIR = REPO_ROOT / "publish"
# Gitignored: osmnx's cache of Overpass responses.
OSMNX_CACHE_DIR = REPO_ROOT / "cache"

# Tracked and hand-edited: corrections to the OpenStreetMap street graph.
GRAPH_OVERRIDES_CSV = REPO_ROOT / "graph_overrides.csv"
# Gitignored: the every-route map and its route list.
ALL_ROUTES_CSV = REPO_ROOT / "all_routes.csv"
ALL_ROUTES_HTML = REPO_ROOT / "all_routes.html"
