# Melbourne Run Project — context for agents

Snapshot written 2026-10-05 from a read-through of the repository. Read this
first, then `README.md` (goal) and `ROADMAP.md` (phased plan + progress log).

**Out of date since 2026-11-09:** this snapshot says Phase 3 is unstarted,
`main.py` is a stub and no home constant exists. Phase 3 was built on
2026-11-09, along with the pipeline that publishes it to swbuchanan.github.io,
the `melbourne-run update`/`status` CLI and `boundaries.HOME_LATLON` — see
ROADMAP's "Progress (2026-11-09)" entry for `progress.py`, `run_store.py`,
`strava_sync.py`, `publish.py` and `tracked_data/`.
`CLAUDE.md` holds the tooling rules (uv only, `uv run` for everything).

## 1. What this project is

A personal running project. The owner (Steven) lives in Southbank, Melbourne and
wants to run in every Melbourne suburb at least once, starting from home, over
roughly three years from August 2026. A stretch goal is to run *from Southbank to*
every suburb, and to plan routes that minimise retraced streets. It's the
successor to an earlier "run every street in Canberra" project (inspired by
Tom7), which is why most of the archived GPX files are Canberra runs.

Concretely the software is meant to do four things (README "next steps",
formalised as Phases 1–4 in `ROADMAP.md`):

1. Define Melbourne geographically as a set of suburb polygons.
2. Build an editable graph of runnable streets/paths for route planning.
3. Track progress: runs, kilometres, suburbs hit vs remaining.
4. Pathfind: routes from home to unhit suburbs, later with distance targets,
   later still with public transport for far suburbs.

Plus a supporting pipeline: pull the owner's runs from Strava as GPX and map them.

## 2. Current state in one paragraph

Ingestion (Strava → GPX → combined folium map) works and is driven from a
notebook. Phase 1 (suburb boundaries) and Phase 2 (street graph with
hand-maintained overrides) are implemented as real modules and work. Phase 3
(progress tracker) and Phase 4 (pathfinding) have **not been started**; there is
no `progress.py` or `planner.py`. The piece that would connect runs to the graph
(map-matching a GPS trace onto graph edges) exists only as a validated
exploratory notebook, not as a module. There were no tests (`tests/` has since
been added; CI runs it). `main.py` is a stub
that prints hello. Only ~13 of the 175 archived runs are actually in Melbourne;
the rest are Canberra (~140) and travel runs, so "progress" against the Melbourne
goal is near zero in the data itself.

## 3. Repository layout

```
src/melbourne_run/              # the package (hatchling, installed editable via uv)
  config.py                     # lazy .env loader: STRAVA_CLIENT_ID/SECRET, REFRESH_TOKEN, etc.
  all_activity_getter.py        # Strava → gpx/run_<timestamp>.gpx via strava2gpx; incremental, rate-limit aware
  strava2gpx.py                 # modified copy of jime567/strava2gpx (MIT, licence in LICENSE.strava2gpx)
  past_route_plotter.py         # parses everything in gpx/ → all_routes.html (folium) + all_routes.csv
  parsers/                      # RouteParser ABC + GPX / FIT / FIT.gz → list[(lat, lon)]
  boundaries.py                 # Phase 1: Melbourne suburb polygons (Vicmap LOCALITY_POLYGON)
  street_graph.py               # Phase 2: OSM walk graph + graph_overrides.csv + largest-component pruning
  explorer.py                   # ipywidgets browser for the Victorian govt WFS layer catalogue (exploration aid)
  main.py                       # stub ("Hello from melbourne-run-project!"); console script `melbourne-run`
notebooks/                      # thin drivers + exploration (see §6)
gpx/                            # 175 GPX runs (gitignored; personal, not re-downloadable from scratch cheaply)
data/                           # GIS sources + derived caches (gitignored, see §5)
graph_overrides.csv             # git-tracked hand edits to the street graph (4 add_edge rows so far)
cache/                          # osmnx Overpass response cache (28 JSON files, ~400 MB, currently git-TRACKED)
all_routes.csv / all_routes.html# derived outputs of past_route_plotter (gitignored)
vic_wfs_layer_catalogue.csv     # derived output of explorer.py (gitignored)
ROADMAP.md                      # the plan; its "Progress (2026-09-04)" section is accurate
```

Tooling: Python 3.12 (`.python-version`), uv, ruff, pytest (dev deps). Devcontainer
is `python:3.13` image + node + Claude Code feature, `postCreateCommand: uv sync`.
Note the 3.12/3.13 mismatch between `.python-version` and the devcontainer image;
`uv run python --version` reports 3.12.14 in the current environment.

## 4. How the pieces work (enough detail to extend them)

### Config and secrets
`config.py` calls `load_dotenv(override=False)` and exposes env vars lazily via
module `__getattr__`, raising `RuntimeError` if one is missing. `.env.example`
lists the keys: `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_VERIFY_TOKEN`,
`AUTH_CODE`, `ACCESS_TOKEN`, `REFRESH_TOKEN`. A real `.env` exists locally and is
gitignored. Never print or commit its values.

### Strava ingestion
`all_activity_getter.get_new_activities()` (async) lists all Strava activities,
keeps type == "run", skips any whose filename `run_<start_date>.gpx` already
exists in `gpx/` or `all_routes.csv`, and writes new ones via
`Strava2GPX.write_to_gpx`. It stops cleanly on `StravaDailyRateLimitError`.
Default paths (`gpx/`, `all_routes.csv`) come from `melbourne_run/paths.py`,
anchored to the repo root, so scripts work from any CWD.

The vendored `strava2gpx` differs from upstream: it reuses one aiohttp session,
parses Strava's rate-limit headers, waits out the 15-minute window, and raises
`StravaDailyRateLimitError` when the daily quota is exhausted. It lives in the
package as `melbourne_run/strava2gpx.py`, with its MIT licence alongside in
`LICENSE.strava2gpx`; import it as `from .strava2gpx import Strava2GPX`.

### Parsing and mapping runs
`parsers.get_parser_for(path)` picks GPX/FIT/FIT.gz by suffix; `parse()` returns
`list[(lat, lon)]` only (no time, elevation, HR). `past_route_plotter.main()`
parses every file in `gpx/`, draws one colour-hashed polyline per run into
`all_routes.html`, and writes `all_routes.csv` with columns `name,id,coords`
where `coords` is the Python-repr'd list of tuples (not JSON). ROADMAP suggests
Phase 3 consume this CSV rather than re-parsing GPX.

### boundaries.py (Phase 1, done)
- Source of truth for "suburb": Vicmap Admin `LOCALITY_POLYGON` from
  `data/VMADMIN.gdb` (decision recorded in ROADMAP; ABS `SAL_2021` shapefile is
  downloaded but deliberately unused).
- `MELBOURNE_BBOX = (144.55, -38.15, 145.55, -37.45)` (lon/lat) is the explicit,
  editable definition of metro scope: a locality counts when its centroid
  (computed in EPSG:7855) is inside the box (`select_melbourne`). That gives
  **446 localities**, frozen in `tracked_data/melbourne_localities.csv`.
- `load_suburbs(data_dir=paths.DATA_DIR, force_rebuild=False)` reads/creates
  `data/suburbs.geojson` (EPSG:4326, columns `LOCALITY_NAME`,
  `GAZETTED_LOCALITY_NAME`, `geometry`). Names are UPPERCASE, e.g. `"SOUTHBANK"`.
- `suburb_containing(lat, lon)` → name or None.

### street_graph.py (Phase 2, done)
- `fetch_base_graph(suburbs)` unions the named suburbs' polygons, buffers by 75 m
  in EPSG:7855, and does **one** `osmnx.graph_from_polygon(network_type="walk",
  retain_all=True, truncate_by_edge=True)` call. Cached to
  `data/street_graph.graphml` with the sorted suburb list stored in
  `graph.graph["suburb_set"]`; cache is all-or-nothing on that exact list.
  Rationale: per-suburb fetch + `nx.compose` fragmented into hundreds of
  components at suburb seams (documented in ROADMAP progress log).
- `apply_overrides(graph, "graph_overrides.csv")`: columns
  `action,node_a,node_b,lat,lon,reason,date`; actions `add_edge`,
  `remove_edge`, `close_path`. Edges are bidirectional; `add_edge` can create a
  node if lat/lon given; unresolvable rows warn and skip. Currently 4 `add_edge`
  rows (2026-09-04, no reasons filled in).
- `prune_to_largest_component(graph)` keeps the largest weakly-connected
  component and returns summaries (node count, centroid, sample node) of what
  was dropped, so real gaps can be patched via overrides.
- `build_graph(suburbs)` = fetch → overrides → prune → print report. This is the
  graph Phases 3–4 should consume. CLI: `uv run python -m melbourne_run.street_graph Southbank "South Yarra"`.
- `SUBURBS_WITHIN_10KM_OF_SOUTHBANK` is a 99-name starter list, not the project
  scope. The cached graph currently covers an 8-suburb inner set (Southbank,
  South Wharf, South Melbourne, Docklands, Port Melbourne, Albert Park, Middle
  Park, Melbourne): ~16.7k nodes.

### Map matching (exploratory, notebook only)
`notebooks/explore_map_matching.ipynb` snaps each GPS point to its nearest graph
node (vectorised `ox.distance.nearest_nodes`), collapses consecutive duplicate
snaps, and stitches consecutive nodes with `nx.shortest_path(weight="length")`.
A stitch is rejected as a "gap" when no path exists or when the graph path
exceeds raw GPS distance by both > 150 m and > 3×. Output is a list of segments
plus gaps reported as candidate `graph_overrides.csv` rows. This is the intended
basis for per-edge coverage ("minimise retraced steps") and is the natural next
thing to promote into `src/` (e.g. `map_matching.py`).

## 5. Data and caches (what exists on disk, what's tracked)

| Path | What | Tracked? |
|---|---|---|
| `data/VMADMIN.gdb/` | Vicmap Admin geodatabase, source for suburbs | no (gitignored) |
| `data/suburbs.geojson` | derived suburb cache (446 under the centroid rule), 20 MB | no |
| `data/street_graph.graphml` | cached OSM walk graph for the 8-suburb set, 20 MB | no |
| `data/SAL_2021_AUST_GDA2020.*` | ABS suburb boundaries, downloaded, unused | no |
| `data/localities_polygons/` | Vicmap download order (zip + licence) | no |
| `gpx/*.gpx` | 175 runs 2023-09 → 2026-09 | no |
| `cache/*.json` | osmnx Overpass cache, ~400 MB | **yes, 28 files committed** |
| `notebooks/cache/*.json` | same, from running notebooks with CWD=notebooks/ | no |
| `graph_overrides.csv` | hand edits | yes |

Uncommitted working-tree changes at snapshot time: `.gitignore` adds `*.json`
(would stop *new* cache files being added but the 28 already-tracked ones stay
tracked until `git rm --cached`); `run_statistics.ipynb` grew by ~700 lines
(new weekly charts); trivial metadata churn in `data_retrieval.ipynb` (since
deleted) and `sync_and_map_runs.ipynb`.

GPX geography (first trackpoint): ~140 Canberra, ~13 Melbourne (Aug–Sep 2026),
the rest overseas/interstate travel runs. Any Melbourne-only analysis must
filter by location, not by date.

## 6. Notebooks

All notebooks start with a cell that walks up to the dir containing
`pyproject.toml` and `os.chdir`s there, so the notebooks' own relative paths work.

- `sync_and_map_runs.ipynb` — the operational one: `await get_new_activities()`
  then `past_route_plotter.main()` and display the HTML. Needs `.env`.
- `run_statistics.ipynb` — parses GPX directly with gpxpy for distance, pace,
  elevation, HR, cadence; summary table and matplotlib charts; top-10 tables.
  Independent of the graph/boundary work.
- `explore_street_graph.ipynb` — builds the 8-suburb graph, static and
  interactive plots, nearest-node lookup, kept/dropped colouring, and an
  ipyleaflet click-to-edit map that appends rows to `graph_overrides.csv`.
- `explore_map_matching.ipynb` — described in §4.

## 7. Health checks (run 2026-10-05)

- `uv run python -c "import melbourne_run.boundaries, melbourne_run.street_graph"` → OK.
- `uv run pytest` → "no tests ran". There are zero tests anywhere.
- `uv run ruff check .` → 35 errors: mostly import-sorting (I001) across
  `src/`, `UP*` typing modernisation in `parsers/base.py`, three `BLE001`
  blind excepts, and 10 in the vendored `strava2gpx` (G201 logging, F541).
  19 are auto-fixable. No ruff config section exists in `pyproject.toml`, so
  these are default-rule findings plus whatever a global config enables.
- `explorer.py` executes network requests and builds widgets at import time;
  it is a notebook cell saved as a module, not a library. Don't import it in tests.

## 8. Known gaps, quirks, and decisions already made

Decisions (don't relitigate without the owner):
- Vicmap `LOCALITY_POLYGON` defines "suburb". Not ABS SAL.
- Single combined-polygon OSM fetch, not per-suburb compose.
- Base graph is regenerable and gitignored; hand edits live only in
  `graph_overrides.csv`.
- Simple file formats only (GeoJSON, GraphML, CSV); no database, no new
  frameworks. Use libraries already in `pyproject.toml`.
- New modules take `data_dir` as a parameter defaulting to `paths.DATA_DIR`.
- Notebooks stay thin drivers; logic is promoted to `src/` once validated.

Gaps / rough edges worth knowing:
- Phase 3 and 4 are unstarted. ROADMAP gives intended APIs:
  `progress.py` → `data/progress.csv` + `summary()`; `planner.py` using
  networkx shortest paths from a Southbank home constant (not yet defined
  anywhere; ROADMAP suggests `config.py` or a new `locations.py`).
- "Hit" definition for Phase 3 is proposed as any trackpoint inside the polygon,
  with a `min_points` parameter.
- No `flask`/`pyngrok` usage anywhere in `src/` despite being runtime deps
  (likely left over from a Strava webhook idea; `STRAVA_VERIFY_TOKEN` hints at
  the same).
- `all_routes.csv` stores coords as a Python repr string; consumers need
  `ast.literal_eval`, not `json.loads`.
- `osmnx` caching: `street_graph.py` sets `ox.settings.cache_folder` to the
  repo-root `cache/` (from `paths.py`). osmnx used outside `street_graph`
  still caches to `./cache` relative to CWD, so running from `notebooks/`
  can create `notebooks/cache/`.
- The street graph only covers 8 inner suburbs; growing to the full metro area
  will be a large single Overpass fetch and the all-or-nothing cache means any
  list change refetches everything.
- The fork's changes to `strava2gpx` are undocumented beyond code comments.

## 9. Suggested next work (in ROADMAP order)

1. Promote map matching from the notebook into `src/melbourne_run/` and add a
   couple of fixed-coordinate unit tests for `boundaries.suburb_containing`
   and the matcher's gap logic.
2. Phase 3 `progress.py`: spatial-join Melbourne runs against `suburbs.geojson`,
   emit `data/progress.csv` and `summary()`; filter runs to Melbourne by
   geography.
3. Phase 4 `planner.py` v1: shortest path from a home constant to the nearest
   unhit suburb, plotted with folium.
4. Housekeeping the owner may want but hasn't asked for: untrack `cache/`,
   `ruff --fix` the import ordering, add `[tool.ruff]` config, align the
   devcontainer Python version with `.python-version`.
