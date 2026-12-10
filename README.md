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
- **A street graph for route planning** is built from OpenStreetMap alone, in `src/melbourne_run/street_graph.py`: the walk network, plus the shared paths and pedestrian plazas it leaves out; see [Finding OpenStreetMap corrections](#finding-openstreetmap-corrections).
- **Possible OpenStreetMap corrections**: `melbourne-run osm-gaps` finds where the runs leave the street graph, checks each place against OpenStreetMap, and writes a local list and map to review; see [Finding OpenStreetMap corrections](#finding-openstreetmap-corrections).
- **The progress tracker** counts runs, kilometres, and suburbs visited and remaining, and publishes a map and the numbers to the website (`progress.py`, `run_store.py`, `publish.py`, and the `melbourne-run` command); see [How a suburb counts as run](#how-a-suburb-counts-as-run).
  It also records which runs start from home, and counts the suburbs those runs reach alongside the totals; see [Runs from home](#runs-from-home).
- **Strava download**: new runs download from Strava into `gpx/` (`all_activity_getter.py`, with a modified copy of `strava2gpx`), and `past_route_plotter.py` maps every run.
- **Automatic updates**: a daily GitHub Actions workflow adds new Melbourne runs from Strava to the tracked run store and republishes the map and numbers; see [Automatic updates](#automatic-updates).
- **Route planning**: `melbourne-run plan` ranks the suburbs not yet run by how far they are from home along the streets, and writes the out-and-back route to one of them for a watch or a map (`planner.py`); see [Planning routes](#planning-routes).
- **Not built yet**: routes planned to a chosen run length, and public transport out to the far suburbs.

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
The scheduled workflow reads the same three values from GitHub secrets; see [Automatic updates](#automatic-updates).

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
The first command rebuilds the full-resolution `data/suburbs.geojson`, and the second regenerates the tracked `tracked_data/suburbs_publish.geojson` from it, simplifying all the suburbs together so that neighbours still share their boundaries:

```sh
uv run python -m melbourne_run.boundaries
uv run python -c "from melbourne_run import progress; progress.load_publish_suburbs(force_rebuild=True)"
```

# How a suburb counts as run

Each run is treated as a line through its stored trackpoints.
A run has visited every suburb its line goes inside, however briefly: a straight stretch across a narrow suburb or across a corner counts even when no trackpoint lands inside.
Touching a suburb's edge at a single point does not count.
Each suburb is credited with the length of route inside it, so a suburb's kilometres are exactly the distance run there, and the suburbs' kilometres add up to the distance run inside Melbourne.
A stretch exactly along a boundary between two suburbs counts for both, with its length split between them.
Every length, including each run's own distance, is measured in metres in GDA2020 / MGA zone 55 (EPSG:7855).

The suburb boundaries used are the tracked, simplified ones, which sit within a few tens of metres of the gazetted boundaries; a clip of a few metres near a boundary can therefore go either way.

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
Commit and push the website to publish them sooner than the daily workflows would; see [Automatic updates](#automatic-updates).
Without `--site`, it prints the command that copies them in.

- `--no-fetch` rebuilds from the GPX files already on disk without calling Strava.
- `--verbose` lists the GPX files that could not be read.
- `uv run melbourne-run status` prints the current numbers, including the runs from home, and changes nothing.

The first fetch on a new machine downloads every run in the Strava account.
It stops cleanly if it reaches Strava's daily rate limit; run it again the next day to continue.

The daily workflow keeps the tracked run store and the website current without this command, but it never writes `gpx/`.
Run `update` locally now and then to fill `gpx/` in, since it is the only copy of every run.

# Planning routes

```sh
uv run melbourne-run plan
```

That lists the five unvisited suburbs nearest home by street, each with its distance there and its distance out and back.
It then writes the route to the nearest one, there and back to home, to `data/routes/<suburb>.gpx`, for loading into a watch or a map.
A suburb counts as visited once any tracked run has gone inside it, wherever the run started, as in [How a suburb counts as run](#how-a-suburb-counts-as-run).

- `--suburb NAME` writes the route to that suburb instead of the nearest.
- `--output PATH` writes the GPX somewhere else.
- `--nearest N` lists N suburbs instead of five.
- `--radius-km` and `--depth-m` are described below.

Each route ends 50 m inside its suburb (`--depth-m`), so that the last 50 m of the run are inside it, with room to spare for GPS error.
That margin is only the planner's: the tracker still counts any length inside.
A suburb too narrow to be 50 m deep is aimed at half its greatest depth instead.
Routes start at the street graph's node nearest home, and are measured along the streets in the same way the tracker measures runs.
"Also enters" names any other unvisited suburb a route goes inside on the way.

The planner's street graph covers every suburb within 8 km of home (`--radius-km`), visited or not, so it stays the same as runs are added.
A distance up to that radius is the shortest there is; one beyond it is marked `*`, because a shorter route might run outside the graph.
Only the suburbs within the radius are ranked, so raise it once the nearer ones are done.

The first plan with a given radius fetches that area from OpenStreetMap in one request, with the same `street_graph.py` code the notebooks use.
At 8 km that is 72 suburbs: the fetch took about five minutes, and the cached graph is 166 MB.
Each plan after that takes about a minute and 3 GB of memory, most of it reading the cached graph.
The cache, `data/street_graph.graphml`, holds one suburb list at a time and the notebooks use a smaller one, so switching between them fetches again.
Fetching also needs the full-resolution boundaries in `data/suburbs.geojson`; see [What counts as Melbourne](#what-counts-as-melbourne).
When the public Overpass server is busy, the fetch waits and retries, then tries a backup public server, for up to about four minutes in all.
If every server stays busy, the command stops with a one-line message; run it again a few minutes later.

Routes stay in `data/`, which is gitignored.
They start at home, so do not publish them.

# Automatic updates

`.github/workflows/update-runs.yml` runs every day at 12:23 UTC (late evening in Melbourne), and on demand from the repository's Actions tab.
It:

1. runs `uv run melbourne-run sync`, which asks Strava only for activities newer than the store's newest run and adds the Melbourne runs among them to `tracked_data/melbourne_runs.json`;
2. if any were added, commits the store to `master` as `github-actions[bot]`;
3. if `tracked_data/` differs from what the `published` branch was built from, regenerates the map and numbers with `python -m melbourne_run.publish` and pushes the two files to the `published` branch, as a single commit that replaces the previous one.

Each published commit records which `tracked_data/` it was built from, so a store changed any other way, such as a run added by `melbourne-run update` and pushed by hand, is published on the next run too.
With nothing new it commits and publishes nothing.
Running it by hand with **republish** ticked publishes even when `tracked_data/` is unchanged, for example after a change to `publish.py`.
Every run, including a re-run of a failed one, starts from the newest commit on `master`.

The website takes the files from there with a scheduled workflow of its own, `.github/workflows/melbourne-runs.yml` in the swbuchanan.github.io repository.
It runs every day at 14:23 UTC, two hours after this one, and on demand from that repository's Actions tab.
It copies the two files from the `published` branch into the website, commits them when they changed, and starts the site's deploy; when they are unchanged it prints "Tracker unchanged." and does nothing else.
So a new run reaches the website within about two hours of the next daily run here, with no manual step.
To publish a new run sooner by hand, run this repository's Update runs workflow first and then the website's workflow: the website's workflow alone only copies what the `published` branch already holds.
`melbourne-run update --site` remains the manual way to publish from this machine.
This repository holds no credentials for the website, and the website needs none for this public repository.

## Setting it up

Add three repository secrets under Settings → Secrets and variables → Actions → New repository secret, or with the GitHub CLI, which prompts for each value without echoing it.
`STRAVA_CLIENT_ID` and `STRAVA_CLIENT_SECRET` are the values in `.env`.
`REFRESH_TOKEN` must be a token authorised with the `activity:read` scope: get one as in [Getting a new Strava refresh token](#getting-a-new-strava-refresh-token), because a token keeps the scope it was authorised with.

```sh
gh secret set STRAVA_CLIENT_ID --repo swbuchanan/melbourne-run-project
gh secret set STRAVA_CLIENT_SECRET --repo swbuchanan/melbourne-run-project
gh secret set REFRESH_TOKEN --repo swbuchanan/melbourne-run-project
```

Then open Actions → Update runs → Run workflow once, to create the `published` branch.
The workflow needs no other token: it commits and pushes with the job's own `GITHUB_TOKEN`, which it grants only `contents: write`.

## When it fails

GitHub emails a failed scheduled run to whoever last changed the workflow's schedule, and the run shows the reason as an annotation.

- **Strava refused the credentials.** The refresh token in `REFRESH_TOKEN` no longer works; follow [Getting a new Strava refresh token](#getting-a-new-strava-refresh-token).
- **Strava replaced the refresh token.** Strava's documentation says any refresh may return a new refresh token, which invalidates the old one at once.
  The workflow cannot save a new token into a GitHub secret, so it keeps and publishes that run's new runs, then fails so the next run is not a surprise.
  Get a new token as below.
  How often Strava does this in practice is not known yet; the first few daily runs will show it.
- **Pushing the store failed.** Someone changed `tracked_data/melbourne_runs.json` on `master` during the run; the next day's run fetches the same runs again.

`.env` and the `REFRESH_TOKEN` secret hold the same refresh token, and neither the workflow nor `melbourne-run update` saves a replacement, so a replaced token stops both; update both with the new one.

GitHub pauses scheduled workflows in a public repository after 60 days without activity in it, and emails a warning first; a commit, or re-enabling the workflow from the Actions tab, starts it again.

## Getting a new Strava refresh token

The Strava API application's Authorization Callback Domain (at <https://www.strava.com/settings/api>) must be `localhost`.

1. Open this in a browser signed in to Strava, with your client id in place of `CLIENT_ID`, and authorise:

   ```text
   https://www.strava.com/oauth/authorize?client_id=CLIENT_ID&response_type=code&redirect_uri=http://localhost&approval_prompt=force&scope=activity:read
   ```

   `activity:read` reads only runs visible to everyone or to your followers, and leaves out the parts of each route that your Strava privacy settings hide.
   So runs visible only to you, and the hidden stretches of the others, are never committed to `tracked_data/melbourne_runs.json` in this public repository, nor published.
   Leaving out the hidden stretches moves each run's first point and can change the from-home count.
   Since `.env` holds the same token, `melbourne-run update` then reads with this scope too.
2. The browser then fails to load a `http://localhost/?...&code=...` address.
   Copy the `code` value from it; it works once, for a few minutes.
3. From the repository root, exchange it, reading the client id and secret from `.env`:

   ```sh
   (set -a; . ./.env; curl -s https://www.strava.com/oauth/token \
     -d client_id="$STRAVA_CLIENT_ID" -d client_secret="$STRAVA_CLIENT_SECRET" \
     -d grant_type=authorization_code -d code=PASTE_CODE_HERE)
   ```

   The reply's `refresh_token` is the new token.
4. Put it in `.env` as `REFRESH_TOKEN`, and in the secret with `gh secret set REFRESH_TOKEN --repo swbuchanan/melbourne-run-project`.
5. Start a new run (Actions → Update runs → Run workflow), or wait for the next day's run.

# Finding OpenStreetMap corrections

The street graph is OpenStreetMap's walk network as osmnx fetches it, with no local corrections, plus two kinds of way osmnx's walk filter drops that people do walk on:

- every `highway=cycleway` whose tags do not keep walkers off it (`foot=no`, `foot=private`, `foot=use_sidepath` or `access=private`), which takes in Victoria's shared paths;
- every pedestrian plaza (`highway=pedestrian` with `area=yes`), as the ring of its outline, which joins the streets and paths that meet its edge.

Where it disagrees with the ground, the fix belongs in OpenStreetMap, and the runs show where to look.
Like building the street graph, it needs the suburb boundaries: `data/suburbs.geojson`, or `data/VMADMIN.gdb` to build it from (see [What counts as Melbourne](#what-counts-as-melbourne)).
From the repository root:

```sh
uv run melbourne-run osm-gaps
```

It matches every run in the tracked store to the graph and finds the stretches where a run is more than 30 m from every edge for at least 50 m.
Stretches from different runs at the same place are merged into one place, and the places are ranked by how many runs pass there, then by how far those runs went off the network.
Each place is then checked against the ways mapped in OpenStreetMap there, and put in one class:

- **No OSM way**: nothing walkable is mapped there (no `highway=*`, `leisure=track`, `man_made=pier` or platform way within 20 m of most of it).
  Either a path is missing from OSM, or the run crossed open ground such as a lawn or an oval.
- **Excluded by tags**: a way is mapped there, but its tags keep it out of the street graph; the way and the tags are named.
  Some of these are not OSM errors: osmnx's walk filter drops every area mapped with `area=yes`, and the graph adds back only pedestrian plazas.
  Each one carries a hint saying which case it looks like.
- **Disconnected**: a walkable way is mapped there, but it sits in a piece of the network that never joins the rest, so the graph drops it; the size of the piece and how close it comes to the rest are given.
  A gap of a few metres usually means a missing junction, unless the piece is joined to an excluded way such as an `area=yes` footway, which is named when it is.
- **Not in graph**: a walkable way is mapped there but the cached graph lacks it, usually because the graph was fetched before someone added it; rebuild the graph.

Each place is also marked worth checking in OpenStreetMap or not.
It is not when the way run on is walkable according to its OSM tags and only osmnx's walk filter keeps it, or the piece it is in, out of the graph, or when OSM already has it and the cache is old.
The summary printed at the end gives both counts.

It writes three files to `data/osm_gaps/`, which stays on this machine and is never committed or published:

- `osm_gaps.html`, a map of the places with their evidence and links, over faint traces of the runs;
- `osm_gaps.csv`, one row per place: rank, class, whether it is worth checking, run count, distances, evidence, and links to view the spot on openstreetmap.org and to open it in the iD editor;
- `osm_gaps.geojson`, the places' geometry with every detail, including all the tags of each way named.

OpenStreetMap's tiles need a Referer, so open the map over HTTP rather than from disk:

```sh
uv run python -m http.server 8000 --directory data/osm_gaps
```

Then open <http://localhost:8000/osm_gaps.html>.

The command only reads from OpenStreetMap.
Check each place on the ground or in imagery before changing anything, and submit corrections on openstreetmap.org yourself.

By default it checks against the graph for `street_graph.SUBURBS_WITHIN_10KM_OF_SOUTHBANK`, which holds every run from home so far; runs elsewhere are not checked.
`--suburbs` names other suburbs, and the summary it prints says how much of the running lay inside the graph's area.
The first run fetches that graph, and the ways for the same area, from OpenStreetMap, which takes several minutes.
Both are cached, in `data/street_graph.graphml` and `cache/`; delete both to see edits made in OpenStreetMap since.
The distances are constants at the top of `src/melbourne_run/map_matching.py` and `src/melbourne_run/osm_gaps.py`, each with its reasoning.
Measuring distance alone cannot find a missing way within 30 m of a mapped one, such as a footpath beside a road, or a missing junction between two ways that pass close without meeting.

# Where data lives

| Path | In git | What it holds |
|---|---|---|
| `tracked_data/` | yes | The Melbourne runs (`melbourne_runs.json`), the localities that make up Melbourne (`melbourne_localities.csv`) and their simplified polygons (`suburbs_publish.geojson`): everything the tracker is built from |
| `gpx/` | no | Every run downloaded from Strava, anywhere in the world; the only copy, so back it up separately |
| `data/` | no | The Vicmap Admin geodatabase `VMADMIN.gdb` and the caches derived from it, such as `suburbs.geojson` and `street_graph.graphml`, the routes `melbourne-run plan` writes, in `routes/`, and the `osm_gaps/` review files |
| `publish/` | no | The generated map and numbers handed to the website; the workflow pushes them to the `published` branch |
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
