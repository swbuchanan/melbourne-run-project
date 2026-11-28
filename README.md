# Introduction

This is a version of my previous Canberra-based running project.
When living in Canberra I set a goal to run every street, inspired by Tom7.
I ended up moving out of Canberra before I could complete the project.
Now the idea lives on in Melbourne, although the goal is slightly different, since I think Melbourne is too big to run every street.
Instead, my first goal will be to run in every suburb at least once from my apartment in Southbank, and maybe eventually to run from Southbank to every suburb.
I have about 3 years to complete this, starting from August 2026.
I also intend to develop a framework to help me plan my routes in an optimal way that involves a minimum of retraced steps.

# Current state

- **Melbourne is defined** as the 446 Vicmap Admin localities (the gazetted suburb boundaries) whose centroid lies inside a metro bounding box, frozen as a tracked list; see [What counts as Melbourne](#what-counts-as-melbourne).
- **A street graph for route planning** is built from the OpenStreetMap walk network, with hand-edited corrections in `graph_overrides.csv`, in `src/melbourne_run/street_graph.py`.
- **The progress tracker** counts runs, kilometres, and suburbs visited and remaining, and publishes a map and the numbers to the website (`progress.py`, `run_store.py`, `publish.py`, and the `melbourne-run` command).
  It also records which runs start from home, and counts the suburbs those runs reach alongside the totals; see [Runs from home](#runs-from-home).
- **Strava download**: new runs download from Strava into `gpx/` (`all_activity_getter.py`, with a modified copy of `strava2gpx`), and `past_route_plotter.py` maps every run.
- **Not built yet**: pathfinding to the remaining suburbs, and regenerating the tracker unattended.

Run `uv run melbourne-run status` for the current numbers.
`ROADMAP.md` has the plan, the status of each phase and a dated progress log.

# Setup

Install [uv](https://docs.astral.sh/uv/), then from the repository root:

```sh
uv sync
```

uv installs Python 3.12 (pinned in `.python-version`) if it is not already available, and installs the package and its development tools into `.venv/`.
The devcontainer in `.devcontainer/` provides Python 3.12 and uv, and runs `uv sync` when it is created.

## Strava credentials

Only fetching runs from Strava needs credentials; everything else works without a `.env`.
Copy `.env.example` to `.env` at the repository root and fill in:

- `STRAVA_CLIENT_ID`
- `STRAVA_CLIENT_SECRET`
- `REFRESH_TOKEN`

Environment variables of the same names take priority over `.env`.
`.env` is gitignored; never commit it.

# What counts as Melbourne

A suburb is a Vicmap Admin locality (`LOCALITY_POLYGON`, Victoria's gazetted locality boundaries).
A locality counts as Melbourne when its centroid lies inside the box `MELBOURNE_BBOX` in `src/melbourne_run/boundaries.py` (longitude 144.55 to 145.55, latitude -38.15 to -37.45).
Merely touching the box is not enough, which keeps out places such as Drysdale, Macedon and Healesville.
That gives 446 localities.

The 446 are frozen in `tracked_data/melbourne_localities.csv`, and the published total counts exactly the localities it names.
Rebuilding the boundaries from `data/VMADMIN.gdb` applies the same rule and fails, naming the differences, if the result no longer matches the list.
To change the definition, edit the box or the rule and rebuild; the rebuild names the localities that differ from the list.
Edit the list to match, rebuild again, and commit the code, the list and the regenerated polygons together.

Rebuilding needs `data/VMADMIN.gdb`.
The first command rebuilds the full-resolution `data/suburbs.geojson`, and the second regenerates the tracked `tracked_data/suburbs_publish.geojson` from it:

```sh
uv run python -m melbourne_run.boundaries
uv run python -c "from melbourne_run import progress; progress.load_publish_suburbs(force_rebuild=True)"
```

# Runs from home

The goal is to run every suburb from the apartment, but every run counts toward the totals wherever it starts.
The tracker records both.
A run starts from home when its first trackpoint is within 1 km of the apartment: `HOME_RADIUS_M` and `HOME_LATLON` in `src/melbourne_run/boundaries.py`.
A run from the apartment starts a few hundred metres away, where the watch gets its GPS fix, while a run from elsewhere starts kilometres away.

After the headline numbers, `uv run melbourne-run status` prints how many runs start from home and how many suburbs those runs reach.
In `progress.py`, each run's row has its start's distance from home and a `from_home` flag, and each suburb's row has a `runs_from_home` count, which `data/progress.csv` also carries.
The published map and numbers do not show any of this.

# Updating progress

After a run, from the repository root:

```sh
uv run melbourne-run update --site /path/to/swbuchanan.github.io
```

That downloads new Strava runs into `gpx/`, adds the new Melbourne ones to `tracked_data/melbourne_runs.json`, regenerates the published map and numbers into `publish/`, and copies them into the website checkout.
The published map draws each route without the parts within 500 m of home (`publish.PRIVACY_RADIUS_METRES`); the numbers still count the full routes.
It marks nothing at home and opens fitted to the drawn routes.
Commit and push the website to publish them.
Without `--site`, it prints the command that copies them in.

- `--no-fetch` rebuilds from the GPX files already on disk without calling Strava.
- `--verbose` lists the GPX files that could not be read.
- `uv run melbourne-run status` prints the current numbers, including the runs from home, and changes nothing.

The first fetch on a new machine downloads every run in the Strava account.
It stops cleanly if it reaches Strava's daily rate limit; run it again the next day to continue.

# Where data lives

| Path | In git | What it holds |
|---|---|---|
| `tracked_data/` | yes | The Melbourne runs (`melbourne_runs.json`), the localities that make up Melbourne (`melbourne_localities.csv`) and their simplified polygons (`suburbs_publish.geojson`): everything the tracker is built from |
| `graph_overrides.csv` | yes | Hand-edited corrections to the street graph |
| `gpx/` | no | Every run downloaded from Strava, anywhere in the world; the only copy, so back it up separately |
| `data/` | no | The Vicmap Admin geodatabase `VMADMIN.gdb` and the caches derived from it, such as `suburbs.geojson` and `street_graph.graphml` |
| `publish/` | no | The generated map and numbers handed to the website |
| `cache/` | no | osmnx's cache of OpenStreetMap (Overpass) responses; regenerated on demand |

A fresh clone has only the tracked files, which is enough for `status`, `update --no-fetch` and the tests.
Rebuilding the suburb boundaries needs Vicmap Admin's `LOCALITY_POLYGON` layer downloaded into `data/VMADMIN.gdb`.
Building the street graph needs network access to OpenStreetMap.

# Tests and lint

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

None of these need `data/`, `gpx/` or `.env`.
CI runs all three on every push and pull request, and also checks that the notebooks are stripped.

# Notebooks

`notebooks/` holds exploration drivers; logic they validate moves into `src/melbourne_run/`.
Notebooks are committed without outputs, execution counts or widget state, and CI fails if any are present.
Strip them before committing:

```sh
uv run nbstripout notebooks/*.ipynb
```

Jupyter's "Clear All Outputs" is not enough on its own, because the check also rejects the random cell ids Jupyter assigns.

To have git strip notebooks on commit while keeping outputs in your working copy, install the filter once per clone:

```sh
uv run nbstripout --install
```

# Project journal

- First step is setting up the maps
- I need to get data from victoria govt showing the neighborhoods and the roads
