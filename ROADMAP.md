# Roadmap: README "next steps"

## Context

`README.md` sets the project's goal (run every Melbourne suburb from Southbank within ~3 years, starting Aug 2026) and lists four next steps: (1) define Melbourne's geography, (2) build an editable graph-based map, (3) a progress tracker, (4) pathfinding. This roadmap turns those into a concrete, buildable sequence, grounded in code that already exists so we consolidate rather than rebuild.

**What's already there:**
- A working Strava→GPX ingestion pipeline (`all_activity_getter.py` + `strava2gpx/`) and a plotting script (`past_route_plotter.py`) that parses every GPX in `gpx/` via the `parsers/` registry and writes `all_routes.csv`/`all_routes.html`. Driven today by `notebooks/sync_and_map_runs.ipynb`.
- Exploratory geo work in `notebooks/data_retrieval.ipynb`: loads `data/VMADMIN.gdb` (Vicmap Admin `LOCALITY_POLYGON` — Victoria's official/gazetted suburb boundaries) filtered to a Melbourne metro bbox, and pulls a walkable OSM graph for one suburb via `osmnx.graph_from_place(..., network_type="walk")`. (That notebook has since been removed; `boundaries.py` and `street_graph.py` replaced it.)
- `data/` also has an ABS `SAL_2021` shapefile (national statistical boundaries) downloaded but unused.
- `main.py` is a stub — nothing is wired together yet.

**Decision made:** Vicmap Admin `LOCALITY_POLYGON` is the source of truth for "suburb" (matches the gazetted/colloquial definition, and it's what the notebook already uses). ABS SAL stays downloaded but unused for now.

The plan below promotes the notebook exploration into `src/melbourne_run/` modules, in dependency order, using only libraries already in `pyproject.toml` (geopandas/shapely, osmnx/networkx, folium, pandas) and simple file formats (GeoJSON, CSV, GraphML) — no new frameworks, no database.

## Progress (2026-11-28)

- **Phase 1's definition of Melbourne tightened.** A Vicmap locality now counts only when its centroid, computed in EPSG:7855, lies inside `MELBOURNE_BBOX` (`boundaries.select_melbourne`); before, every locality touching the box counted.
- That drops 33 of the 479 localities, all mostly outside the box, such as Drysdale, Clifton Springs and St Leonards on the Bellarine Peninsula, Macedon, Riddells Creek, Healesville, Gembrook, Koo Wee Rup and Little River.
- None of the 33 had been visited, so the visited count is unchanged.
- **New: `tracked_data/melbourne_localities.csv`**, the 446 locality names. `progress.load_publish_suburbs` counts exactly those, and rebuilding from `data/VMADMIN.gdb` fails, naming the differences, if the rule's result no longer matches the list.
- **Not checked:** whether the box's edges, such as the southern edge at -38.15, cut off localities that belong. The tracked polygons only cover localities that touch the box, so that needs the source geodatabase.
- **State at this entry:** 30 Melbourne runs, 273.5 km, 22 of 446 suburbs.

## Progress (2026-11-09)

- **Phase 3 done, and published.** `src/melbourne_run/progress.py` implements the tracker as point-in-polygon only: one `geopandas.sjoin` of every trackpoint against the suburb polygons, with `min_points` as the "hit" threshold (default 1). `compute()` returns a `Progress` holding `per_run`, `per_suburb` (one row per metro suburb, visited or not) and the raw point join; `write_progress_csv()` emits `data/progress.csv` and `summary()` prints the headline numbers. The map-matching notebook is **not** the basis for this — suburb polygons are kilometres wide, so the GPS noise that makes graph matching fragile is irrelevant, and the graph stays reserved for Phase 4 planning.
- **New: a git-trackable input.** The published tracker is regenerated outside this machine, where neither `gpx/` nor `data/` exists. `src/melbourne_run/run_store.py` keeps the Melbourne runs — and only those, selected by bbox membership, not by date — in `tracked_data/melbourne_runs.json`, decimated to ~1 m (Douglas-Peucker) and stored at 6 decimal places. 29 runs come to ~370 KB. `tracked_data/suburbs_publish.geojson` is the metro polygons (479 at the time; 446 since 2026-11-28) simplified to 20 m and snapped to ~1 m, 0.86 MB against the 20 MB full-resolution cache. Both are the single source of truth for publishing, so the same numbers come out anywhere. The simplification moves one borderline count (South Yarra 18 → 17 runs, a corner clip within 20 m of a boundary); the visited set and the total visit count are unchanged.
- **New: `src/melbourne_run/strava_sync.py`.** Appends runs published to Strava since the store's newest entry: one listing request using Strava's `after` filter, then one stream request per activity that is both a run and started inside the Melbourne bbox. It does not write to `gpx/` — use `all_activity_getter` for that. Two small changes to the vendored `strava2gpx` support it: `get_strava_activities` now accepts `after`, and `refresh_access_token` keeps a rotated refresh token (`refresh_token_rotated`) instead of silently discarding it, which matters for any unattended runner.
- **New: `src/melbourne_run/publish.py`.** Writes `publish/melbourne_progress.html` (a standalone folium map: suburbs shaded by run count over a sequential blue ramp, unvisited in neutral grey, routes in orange, legend, hover tooltips) and `publish/melbourne_progress.json` (headline numbers and tables). The website repo copies both in via its `scripts/update-melbourne-runs.sh`; the post's prose is hand-written there and every number comes from the JSON, so a refresh touches only generated files.
- **New: a one-command refresh.** `main.py` is no longer a stub: `uv run melbourne-run update` fetches new Strava activities into `gpx/`, refreshes the store from it, regenerates `publish/`, and with `--site <path>` hands the artefacts to the website checkout by calling that repo's own copy script. `--no-fetch` rebuilds from the GPX already on disk; `melbourne-run status` just prints the numbers. This replaces running `sync_and_map_runs.ipynb` by hand for the progress half of the job. It deliberately uses `all_activity_getter` rather than `strava_sync`, because locally the point is to keep `gpx/` complete - it holds every run anywhere and is the only copy; `strava_sync` is for an unattended runner that has no `gpx/`.
- **New constant:** `boundaries.HOME_LATLON` — the Southbank start point that Phase 4 also needs.
- **State at this entry:** 30 Melbourne runs, 273.5 km, 22 of 479 suburbs (24 Jul – 5 Nov 2026).
- **Deliberately not done:** unattended regeneration. `strava_sync.py` is the piece a scheduled job would call, and the tracked-data design exists so such a job has inputs, but no workflow is wired up yet.
- **Still not started:** Phase 4 (pathfinding) — no `planner.py`.

## Progress (2026-09-04)

- **Phase 1 done.** `src/melbourne_run/boundaries.py` exists with `load_suburbs`/`suburb_containing` as planned, backed by `data/suburbs.geojson`.
- **Phase 2 done, fetch strategy revised.** `src/melbourne_run/street_graph.py` implements `fetch_base_graph`/`apply_overrides`/`build_graph`, but the original per-suburb `graph_from_place` + `nx.compose` design (below) turned out to fragment badly: a 2-suburb graph had 84 connected components, and a 5-suburb graph had **229** (70% of nodes outside the largest component) — because each suburb's Overpass query resolves its own boundary/node IDs, so streets crossing a suburb line never share a node. Fixed by switching to a **single combined-polygon fetch**: `fetch_base_graph` now unions the requested suburbs' boundaries (via the previously-unused `boundaries.load_suburbs()`) into one buffered polygon and pulls the whole area in one `ox.graph_from_polygon` call, so shared intersections are naturally one node. Caching is now all-or-nothing on the exact suburb list (changing the list re-fetches the whole combined area) rather than incremental per-suburb. `build_graph` also now keeps only the largest weakly-connected component (`prune_to_largest_component`) and prints a report of whatever it drops, so remaining genuine gaps (missing footbridges, closed-off shortcuts — not fetch artifacts) can be found and patched via `graph_overrides.csv` (still empty; not yet exercised). On the same 5-suburb set, this took the largest component from 30% of nodes to 77% (6,869 of 8,908) — the long tail of small leftover components looks like real OSM data quirks (dozens of 2-node stub pockets, and one larger ~1,549-node pocket, likely a real gap worth investigating) rather than suburb-seam artifacts.
- **New:** `notebooks/explore_street_graph.ipynb` — a thin driver (matching the `sync_and_map_runs.ipynb` pattern) for visualizing/inspecting the graph: a quick static `ox.plot_graph` sanity check, an interactive `geopandas.explore()` map coloured by street type, a lat/lon → nearest-node lookup helper for writing override rows, and a connectivity sanity check (now trivial by construction, since `build_graph` prunes and reports internally).
- **Not started:** Phase 3 (progress tracker) and Phase 4 (pathfinding) — no `progress.py`/`planner.py` yet.

## Phase 0 — Consolidation groundwork

Promote notebook logic into real modules so notebooks become thin drivers (matching the pattern `sync_and_map_runs.ipynb` already uses for ingestion):
- New `src/melbourne_run/boundaries.py` and `src/melbourne_run/street_graph.py` will absorb the relevant cells from `data_retrieval.ipynb` (done; the notebook has since been removed).
- Any new module that touches `data/` takes a `data_dir` parameter defaulting to `paths.DATA_DIR` (the repo-root `data/`, from `src/melbourne_run/paths.py`) — never hardcode paths, since `data/` is gitignored/re-downloadable.

## Phase 1 — Geographic definition of Melbourne

**Deliverable:** `src/melbourne_run/boundaries.py` with `load_suburbs(data_dir=paths.DATA_DIR) -> geopandas.GeoDataFrame` and `suburb_containing(lat, lon) -> str | None`, backed by a canonical `data/suburbs.geojson` (EPSG:4326, one polygon per suburb, generated once from `VMADMIN.gdb`).

**Reuse:** the existing `VMADMIN.gdb` load + EPSG:7855→4326 reprojection + metro-bbox filter from `data_retrieval.ipynb` cells 4–5 (now in `boundaries.py`; the notebook has since been removed).

**Concrete task:** define the Melbourne metro scope explicitly as a constant (bbox and/or an explicit suburb-name allowlist) in `boundaries.py` — not inferred — so it stays easy to edit if the scope changes.

## Phase 2 — Graph-based route-planning map

This is the phase the README explicitly flags as needing to be "easy to edit later," since real-world conditions (closed paths, missing connections) won't match government/OSM data. Design: separate the **regenerable base graph** from **hand-edited overrides**.

**New module:** `src/melbourne_run/street_graph.py`:
- `fetch_base_graph(suburbs, data_dir)` — unions the requested suburbs' boundary polygons (via `boundaries.load_suburbs()`) into one buffered polygon and pulls the whole area in a single `osmnx.graph_from_polygon(..., network_type="walk")` call, cached to `data/street_graph.graphml` (networkx's native, text-based format). Caching is all-or-nothing on the exact suburb list.
- `apply_overrides(graph, overrides_path)` — reads a small hand-maintained `graph_overrides.csv` (columns: `action` [`remove_edge`/`add_edge`/`close_path`], `node_a`, `node_b`, optional `lat`/`lon` for new nodes, `reason`, `date`) and mutates the graph. This CSV is the file actually edited after a real run reveals a closed path or missing connection — small, diffable, git-tracked (unlike the regenerated base graph).
- `prune_to_largest_component(graph)` — keeps only the largest weakly-connected component, reporting node-count/centroid summaries of whatever else it drops (candidates for `graph_overrides.csv` rows).
- `build_graph(data_dir)` — loads base + applies overrides + prunes, returns the final `networkx.MultiDiGraph` for Phases 3–4.

**Scope decision (revised — see Progress log above):** originally fetched per-suburb and merged via `networkx.compose`, but that fragmented the graph badly at suburb boundaries. Now fetches the whole requested area as one combined polygon in a single call; the trade-off is losing per-suburb incremental caching (any suburb-list change re-fetches everything), in exchange for a graph that's actually usable for pathfinding.

## Phase 3 — Progress tracker

**Deliverable:** `src/melbourne_run/progress.py` writing `data/progress.csv` (one row per suburb: `name, status, first_run_id, first_run_date, distance_km_in_suburb`) and `summary() -> dict` with `suburbs_hit`, `suburbs_total`, `total_km`, `total_runs`.

**Reuse:** `all_routes.csv` from `past_route_plotter.py` (already has `name,id,coords` per run) as input — no re-parsing of GPX needed.

**Core logic:** spatial join of each route's coordinates against `boundaries.py`'s suburb polygons (`geopandas.sjoin` / `shapely.Point`).

**"Hit" definition (v1):** any single trackpoint inside a suburb polygon counts as hit. Keep the threshold as a parameter (e.g. `min_points`) rather than hardcoded, so it can be tightened later if corner-clipping produces false positives.

## Phase 4 — Pathfinding

**Deliverable:** `src/melbourne_run/planner.py` using `networkx.shortest_path` / `astar_path` on the Phase 2 graph.
- Store the Southbank home location as a named constant (e.g. in `config.py` or a new `locations.py`), not inlined.
- v1: shortest path from home to the nearest unhit suburb.
- v2: distance-constrained variants (target a desired run length) — networkx has no native support, so implement as nearest-neighbor waypoint insertion or A* penalizing deviation from target km.
- v3 (public transport for far suburbs): needs GTFS/PTV API data not currently in the project — flag as a separate future spike, not blocking Phases 1–4.
- "Minimize retraced steps": deferred until Phase 3 is solid, since it needs a `run_edges.csv` (edge-coverage counts) built the same way as the suburb-intersection logic, applied to graph edges instead of polygons.

## Verification

Each phase is verifiable independently, without a UI:
- Phase 1: run `boundaries.load_suburbs()` in a REPL/notebook cell, confirm suburb count and that `suburb_containing(-37.82, 144.96)` (Southbank) returns the right name.
- Phase 2: `street_graph.build_graph()` returns a non-empty `MultiDiGraph`; plot it with `folium`/`ox.plot_graph` to sanity-check connectivity; test one manual override actually removes/adds the intended edge.
- Phase 3: run `progress.summary()` against existing `gpx/`/`all_routes.csv` data and manually confirm a couple of known-run suburbs show as "hit".
- Phase 4: request a path from Southbank to a known unhit suburb, plot it on folium, eyeball that it's a sane walking route.

The automated suite in `tests/` (run by `uv run pytest` and in CI) is small — consider adding basic unit tests per module as they're built (e.g. `suburb_containing` on fixed coordinates), but that's optional polish, not a blocker.
