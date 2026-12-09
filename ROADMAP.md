# Roadmap

## Context

`README.md` sets the project's goal: run every Melbourne suburb from Southbank within about 3 years, starting August 2026.
This roadmap turns that goal into four phases built in dependency order: (1) define Melbourne's geography, (2) build an editable graph-based map, (3) a progress tracker, (4) pathfinding.
Phases 0–4 below are the plan as written; the dated progress entries record what was built and where it departed from the plan.

## Status (2026-12-08)

- **Phases 0–3 are done; Phase 4 v1 is done.**
- **Phase 1:** `boundaries.py` defines Melbourne as the Vicmap Admin `LOCALITY_POLYGON` localities whose centroid lies inside `MELBOURNE_BBOX`, cached as `data/suburbs.geojson`.
  The 446 it selects are frozen in `tracked_data/melbourne_localities.csv`, which is what the published total counts.
  Whether the box's edges cut off localities that belong has not been checked against the source data.
- **Phase 2:** `street_graph.py` builds the walking graph (osmnx's walk network, plus shared paths and pedestrian plazas) from one combined-polygon OSM fetch and keeps the largest connected component; it has no local corrections.
  `melbourne-run osm-gaps` (`map_matching.py`, `osm_gaps.py`) finds where the runs leave the graph, checks each place against OSM, and writes a local review list and map under `data/osm_gaps/`; corrections are submitted to OSM by hand.
  The graph cache is all-or-nothing on the exact suburb list and way filters, so growing from a few inner suburbs to the whole metro area means one large Overpass fetch, repeated whenever the list changes.
- **Phase 3:** `progress.py` treats each run in the tracked store (`run_store.py`, `tracked_data/`) as a line, counts every suburb the line goes inside and credits each suburb with the length inside it, and `publish.py` writes the map and numbers the website shows.
  Every run counts, wherever it starts; `progress.py` also flags the runs that start within `boundaries.HOME_RADIUS_M` (1 km) of home and counts the suburbs they reach alongside.
  `uv run melbourne-run update` and `status` drive it (`main.py`); `python -m melbourne_run.progress` also writes `data/progress.csv`.
  The published map draws each route without the parts within 500 m of `boundaries.HOME_LATLON` (`publish.trim_around`); the stored runs and every number use the full traces.
  It has no home marker and opens fitted to the drawn routes, so no published file contains the home coordinates.
- **Phase 4:** v1 is built.
  `planner.py` ranks the unvisited suburbs within a radius of `boundaries.HOME_LATLON` (8 km by default) by street distance, routing into each to 50 m inside it, and `melbourne-run plan` prints the ranking and writes one route, out and back, to `data/routes/`.
  Its graph is `street_graph.build_graph` over every suburb within the radius, so it shares the one graph cache with the notebooks' 8-suburb list.
  `map_matching.py` measures where a run leaves the graph, not which edges it ran along.
  v2 (routes of a target length) and v3 (public transport to far suburbs) are not started.
  Minimising retraced steps was dropped by the owner on 2026-12-08.
- **Supporting pipeline:** `all_activity_getter.py` downloads runs into `gpx/` using `strava2gpx.py`, a modified copy of jime567/strava2gpx kept in the package with its MIT licence in `LICENSE.strava2gpx`.
  `strava_sync.py` appends new Strava runs to the store without `gpx/`; `melbourne-run sync` runs it for the daily workflow `.github/workflows/update-runs.yml`, which commits the store and pushes the regenerated tracker to the `published` branch for the website to pull.
- **Engineering:** `tests/` runs offline, without `data/`, `gpx/` or `.env`.
  CI (`.github/workflows/ci.yml`) runs `ruff check`, `ruff format --check`, `nbstripout --verify` and `pytest` on every push and pull request.
  `update-runs.yml` runs on a schedule and by hand only, from `master`.
  Every default path comes from `paths.py`, anchored to the repository root, and osmnx caches to the repo-root `cache/`.

## Decisions

Settled; revisit only with the owner.

- Vicmap Admin `LOCALITY_POLYGON` defines "suburb", not the ABS `SAL_2021` boundaries.
- A run is a line through its stored trackpoints: it visits every suburb the line goes inside for any positive length, and each suburb is credited with exactly the length inside it, measured in EPSG:7855.
  Touching a suburb at a point is not a visit; length exactly on a shared boundary is split between the two suburbs.
- The tracked polygons are simplified together, as a coverage (`shapely.coverage_simplify`), so neighbouring suburbs share their boundaries instead of overlapping along them.
- A locality is in Melbourne when its centroid lies inside `MELBOURNE_BBOX`, not when it merely touches the box; the result is frozen as a tracked list.
- The street graph comes from a single combined-polygon OSM fetch, not per-suburb fetches merged together.
- The graph is regenerable and gitignored, and is OpenStreetMap data plus pruning only: no local edits.
  Where OSM is wrong, the correction goes into OSM, submitted by hand; this project only ever reads from OSM.
- The graph is osmnx's walk network plus shared cycle and walking paths, and pedestrian plazas (the owner's call, 2026-12-08: "Yes include cycle paths"): every `highway=cycleway` unless `foot=no`, `foot=private`, `foot=use_sidepath` or `access=private`, and every `highway=pedestrian` with `area=yes`, as the ring of its outline.
  Everything else osmnx's walk filter excludes stays excluded.
- Simple file formats (GeoJSON, GraphML, CSV, JSON), no database and no new frameworks; use the libraries already in `pyproject.toml`.
- Melbourne runs are selected by location, not by date: most of `gpx/` is Canberra and travel runs.
- Every run counts toward coverage, wherever it starts.
  Runs that start within 1 km of home are flagged, and the suburbs they reach are counted alongside the totals, never instead of them.
- Published routes are trimmed around home, both at the ends and wherever a run passes back by it; only the drawing is trimmed, never the stored runs or the numbers.
  Nothing else published is placed by home either: no marker, and the map's view comes from the drawn routes.
- New modules that touch `data/` take a `data_dir` parameter defaulting to `paths.DATA_DIR`.
- Notebooks are thin drivers; logic moves into `src/melbourne_run/` once validated.

## Progress (2026-12-08)

- **Phase 4 v1 done: `src/melbourne_run/planner.py`.** `plan()` ranks the unvisited suburbs by street distance from home, and `Plan.route()` gives the shortest route into each; the run it suggests is out and back.
  It runs one Dijkstra (`networkx.dijkstra_predecessor_and_distance`) from the graph node nearest `boundaries.HOME_LATLON`, with every edge weighted by its length in EPSG:7855, as the tracker measures runs.
- **Reaching a suburb.** The tracker's rule, any positive length inside the tracked polygon, is met by a route that only just crosses the line, but GPS can record such a run as never crossing it.
  So a route reaches a suburb at its first point 50 m inside the tracked polygon (`planner.ENTRY_DEPTH_M`): the last 50 m of such a route are all inside, so the tracker counts it with that much to spare.
  The margin is the planner's only; the tracker's rule is unchanged.
  The point is searched for along every edge, so a route can end part-way along a street, and a street that crosses a suburb without an intersection inside still reaches it.
  A suburb too narrow to be 50 m deep is aimed at half the radius of the largest circle it holds.
  The tests count each planned route with `progress.compute` itself.
- **Graph extent.** `planner.load_graph` passes `street_graph.build_graph` every suburb whose tracked polygon comes within 8 km of home (`planner.DEFAULT_RADIUS_M`, or `--radius-km`), so the graph is still one combined-polygon fetch.
  The list depends only on home and the radius, never on progress, so the cache stays valid as runs are added.
  No route whose length, plus the start's distance from home, is within the radius can leave it, and neither can any shorter route, so those distances are the true shortest; longer ones are marked as possibly beaten by streets outside the graph.
  Only suburbs within the radius are ranked: a street poking into a suburb further out is not enough to plan it by.
- **Cost of the 8 km graph, measured:** 72 suburbs; the Overpass fetch took about 5 minutes, after one refusal with 502 "at capacity", and gave 136,198 nodes and 405,472 edges, cached as a 166 MB GraphML file.
  Pruning drops 1,221 small components (3,804 nodes).
  A plan then takes about a minute and 3 GB of memory, most of it reading and pruning the cached graph.
  The cache is still one file keyed on the exact suburb list, now shared by the planner's 72 suburbs and the notebooks' 8, so alternating between them fetches again.
- **New: `melbourne-run plan`.** It prints the five nearest unvisited suburbs with the distance there and out and back, and any other unvisited suburb each route goes inside on the way.
  It writes the route to the nearest one, or to `--suburb`, as GPX to `data/routes/<suburb>.gpx`.
  The file holds the run out and back, starting at home, and stays in the gitignored `data/`; nothing the planner writes is tracked or published.
- **First real plan**, with 24 of 446 suburbs visited: all 50 unvisited suburbs within 8 km can be reached.
  The nearest are East Melbourne (1.5 km there, 3.1 km out and back), Carlton (2.2, 4.4), Fitzroy (2.4, 4.8), North Melbourne (2.7, 5.3) and Collingwood (2.9, 5.7), all within the radius, so exact.
  Counted by `progress.compute`, each of the ten nearest routes enters its suburb; plotted over the street graph, they follow the streets from Southbank across the river into each suburb.
- `build_graph`'s report of dropped components now lists the ten largest and counts the rest; it printed all 1,221.
- **Dropped by the owner on 2026-12-08: minimising retraced steps** ("forget about the keeping retraced steps to a minimum"), so Phase 4 no longer plans edge coverage.
- **CI had gone red on master.** The daily sync added six runs to the store, and its pushes, made with the workflow's `GITHUB_TOKEN`, do not start CI, so the golden tests that still expected 30 runs failed only on the next pull request.
  `tests/test_tracked_data.py` now pins its headline numbers to the runs that started before 2026-11-06, which no run starting after that date can change; the privacy and store checks cover every stored run.
  `test_paths` compares the status printed from outside the repository with the in-process summary instead of fixed figures.
- **The hand-override layer is retired.** `graph_overrides.csv` held 4 `add_edge` rows from 2026-09-04 with no reasons, never checked against the graph, and the mechanism worked poorly.
  It is gone, with `apply_overrides` and its helpers, `paths.GRAPH_OVERRIDES_CSV`, and the notebook's click-to-edit override writer (and the `ipyleaflet` and `ipywidgets` dev dependencies only it used).
  `build_graph(suburbs, data_dir)` is now the OSM fetch plus pruning; `street_graph.suburbs_polygon` and `fetch_polygon` expose the area the graph covers and the area it is fetched over.
- **New: `melbourne-run osm-gaps`.** Where the graph and the ground disagree, the fix belongs in OpenStreetMap, so the runs are used to find where to look.
  `map_matching.py` samples each stored run every 5 m and measures the distance to the nearest edge of the routable graph; a stretch more than 30 m from every edge for at least 50 m is off the network.
  This replaces the notebook's nearest-node and shortest-path stitching, which asked a different question (is the graph's route much longer?) and mixed GPS noise into every short hop; the notebook is now a thin driver over the module.
  `osm_gaps.py` merges stretches from different runs at the same place, ranks places by runs and then by distance off the network, and checks each against the ways OSM maps there.
  The classes are no OSM way, excluded by tags (naming the way and the tags), disconnected (in a pruned piece, with how close it comes to the rest), and not in the cached graph.
  The walk filter's clauses are read from osmnx itself, so "excluded by tags" names exactly what keeps a way out of the graph.
  Each part of a place is credited to its nearest mapped way only, so a freeway beside a shared path does not claim the running on the path.
  Each place is marked worth checking in OSM unless its way is walkable by its OSM tags and only osmnx's walk filter keeps it, or the piece it is in, out of the graph.
  The OSM ways are fetched once over the graph's own polygon, never around the places, so no query sent to the public Overpass servers is centred on where the runs went.
  Outputs are `data/osm_gaps/osm_gaps.{geojson,csv,html}`, local only, with openstreetmap.org view and iD links per place; nothing is written to OSM.
- **First run, against a graph fetched today for `SUBURBS_WITHIN_10KM_OF_SOUTHBANK`.** 32 of the 36 runs lie inside the graph's area (the 4 from Box Hill do not): 294.7 of 322.3 km checked.
  55.3 km of that is off the network, at 68 places: 3 with no OSM way, 64 excluded by tags, 1 disconnected, 0 missing from the graph.
  The main way of 60 of the 64 excluded places is `highway=cycleway`, 59 of them already tagged `foot=designated` or `foot=yes`; 3 more are plazas mapped with `area=yes`, and 1 is a private service road.
  The disconnected place is a footway piece whose only connections are such cycleways.
  So OpenStreetMap is largely right here: the real gap is osmnx's walk filter, which drops every `highway=cycleway`, including Victoria's shared paths, and every `area=yes` plaza.
  The 5 places marked worth checking are the 3 with no OSM way, the 1 cycleway with no `foot` tag and the private service road, all seen in one run each.
- **Decided by the owner on 2026-12-08: the graph admits shared paths and pedestrian plazas.** `street_graph.WAY_FILTERS` is osmnx's walk filter, read from osmnx, plus a shared-path filter (`highway=cycleway` unless `foot=no`, `foot=private`, `foot=use_sidepath` or `access=private`) and a plaza filter (`highway=pedestrian` with `area=yes`).
  osmnx fetches all three over the one combined polygon and merges them into one graph; `network_type="walk"` is still passed, so every edge stays two-way.
  The GraphML cache records the filters as well as the suburb list, and a graph fetched with other filters, or before they were recorded, is fetched again.
  `osm_gaps` classifies with the same filters; an excluded way's reasons come from the filter meant for its kind of way, so a cycleway closed to walkers is excluded by `foot=no`, not by `highway=cycleway`.
  A plaza is in the graph as its outline, so a run across the middle of a wide one could still be more than 30 m from every edge; such a place is left out of the report as on the network and counted in the summary.
- **Rerun with the new graph, same 98 suburbs and runs:** 179,945 nodes and 550,534 edges fetched, against 175,431 and 526,802 before.
  Of the 294.7 km checked, 1.2 km is off the network (55.3 km before), at 1 place instead of 68: 1 with no OSM way, 0 excluded by tags, 0 disconnected, 0 missing from the graph, and none across a plaza.
  The 60 cycleway and 3 plaza places are gone, and so is the footway piece joined only through cycleways.
  Of the 5 places marked worth checking before, the cycleway with no `foot` tag is now in the graph, and the run past the private service road now lies within 30 m of an admitted shared path.
  The two shortest places with no OSM way (80 m and 50 m before) are still partly more than 30 m from every edge, but those parts are now shorter than the 50 m a stretch needs to be reported.
  The longest one (1.2 km) is the one place left.
  So the owner's list of OSM corrections to check by hand is still those three places with no OSM way and the private service road; only the cycleway with no `foot` tag has dropped off it.
- **`melbourne-run plan` with the new graph, 8 km, still 24 of 446 suburbs visited:** 72 suburbs, 139,836 nodes and 424,832 edges (136,198 and 405,472 before); pruning drops 731 small components (2,540 nodes) instead of 1,221 (3,804 nodes).
  All 50 unvisited suburbs within 8 km can still be reached.
  The nearest are East Melbourne (1.5 km there, 3.1 km out and back), Carlton (2.1, 4.3), North Melbourne (2.3, 4.6), Fitzroy (2.4, 4.8) and Collingwood (2.8, 5.6).
  North Melbourne moves up from fourth, 0.4 km nearer along the shared paths, and Carlton and Collingwood are each 0.1 km nearer.
- **Known blind spots:** distance alone cannot find a missing way within 30 m of a mapped one (a footpath beside a road), or a missing junction between ways that pass close without meeting.
  The caches are not refreshed on their own: delete `data/street_graph.graphml` and `cache/` to see OSM edits made since (a change to the graph's filters refetches by itself).
- **Not done, next:** v2, routes planned to a target run length; v3, public transport to the far suburbs, a separate spike.
- **State at this entry:** 36 Melbourne runs, 322.3 km, 24 of 446 suburbs; 32 runs from home, reaching 22 suburbs.

## Progress (2026-12-02)

- **New: unattended updates.** `.github/workflows/update-runs.yml` runs daily at 12:23 UTC and by hand.
  It runs `uv run melbourne-run sync` (new in `main.py`), which wraps `strava_sync.sync` and writes `added=<count>` and `token_rotated=<true|false>` to `$GITHUB_OUTPUT`.
  When runs were added it commits `tracked_data/melbourne_runs.json` to `master`.
  Whenever `tracked_data/` differs from the tree id recorded in the `published` branch's commit (a `Tracked-Data:` line), it regenerates `publish/` and force-pushes the two files there as one parentless commit, so a store changed by hand is published too.
  With nothing new it changes nothing; a manual run with `republish` publishes anyway.
  It checks out the tip of `master`, so a re-run never conflicts with a store commit made since, and it stores no git credentials: only the two push steps get the token.
  It uses only the job's `GITHUB_TOKEN` with `contents: write`, and reads the Strava keys from three repository secrets.
- **Strava's refresh tokens.** Strava's authentication documentation says every refresh returns a refresh token, which may be a new one, and that the old one stops working as soon as a new one is returned.
  Saving a replacement from the workflow would need a token that can write GitHub secrets, so it is not saved: the workflow keeps that run's new runs and then fails, naming the README's renewal steps.
  How often Strava replaces it in practice is not known yet; if the first daily runs show it happening routinely, saving it (with a token that can write this repository's secrets) is the next decision.
  The website pulls from the `published` branch, so this repository holds no credential for the website.
- **Known gap, older code:** `strava_sync` skips an activity whose stream request fails and still succeeds; the next run asks only for activities after the store's newest run, so a skipped run that is older than one fetched later is not asked for again.
  `melbourne-run update` locally picks it up from `gpx/`.
- **Vendored `strava2gpx`:** a refused refresh (HTTP 400 or 401) now raises `StravaAuthError` instead of the generic error, and the "no access token" log names the reply's fields instead of printing the reply, which can hold token values.
- **Website side, not in this repository:** the website needs its own scheduled workflow that copies the `published` branch in and starts its Hugo deploy; until it exists, `melbourne-run update --site` remains the way to publish.
  It now exists: swbuchanan.github.io's `.github/workflows/melbourne-runs.yml` runs daily at 14:23 UTC, two hours after `update-runs.yml`, copies the `published` branch in when it changed and starts the deploy; `melbourne-run update --site` remains the manual path.
- **Coverage now follows the line, not the trackpoints.** Before, a suburb counted only if a stored trackpoint fell inside it, and each segment's length went to the suburb at its end point.
  Stored runs are decimated, so a straight run across a narrow suburb or a corner can keep no point inside it; that suburb would be missed.
  No such miss had been seen; the risk was latent.
- `progress.compute` now cuts every segment of every run at the suburb boundaries, in EPSG:7855, and credits each piece to the suburb it lies in.
  Any positive length inside counts as a visit, the line's counterpart of the old one-point threshold; a touch at a point does not.
  No minimum length is set: against the full-resolution boundaries, real clips go down to 0.9 m long and 0.09 m deep.
- Run distances are measured the same way, so a run's kilometres equal what it credits to suburbs plus what it ran outside them.
  EPSG:7855 agrees with the ellipsoidal length to 0.002%; the haversine figure it replaces was 0.07% short, which moves the total from 273.5 to 273.6 km.
- **The tracked polygons were rebuilt** (`tracked_data/suburbs_publish.geojson`, 0.76 → 1.82 MB).
  Simplifying each polygon on its own had left 856 neighbouring pairs overlapping in slivers 4-10 m wide (2.3 km² in all), and 417 m of the tracked routes ran inside them.
  Under the line method that made Blackburn a visited suburb, through 206 m along a boundary road that lies entirely in its overlap with Box Hill North; against the full-resolution boundaries the route never enters Blackburn.
  `build_publish_suburbs` now simplifies the suburbs together with `shapely.coverage_simplify` at tolerance 10, which leaves 0.5 m² of overlap in all.
  The boundaries move up to 36 m from the source (25 m at the 99th percentile), about as far as the old 20 m per-polygon simplification moved them (81 m and 29 m).
  On the tracked runs, visits and run counts then match the full-resolution boundaries exactly, and per-suburb kilometres agree within 0.06 km.
- **What changed in the published numbers:** distance 273.5 → 273.6 km, from measuring in EPSG:7855; suburbs visited stay at 22 of 446, and runs from home reach 20.
  On the tracked runs the line method by itself changes no real visit or run count: on the old polygons its only new visit was the false Blackburn one.
  South Yarra goes 18 → 19 runs (and 18 → 19 from home) because of the rebuilt polygons: they follow the source more closely where a run on 2026-10-11 clips about 10 m of South Yarra, and the full-resolution boundaries count it too.
  Per-suburb kilometres move by up to 0.4 km (Albert Park 10.4 → 10.8), partly from the line method, which splits each boundary-crossing segment where the old end-point rule credited it whole to one side, and partly from the boundaries moving.
- The published JSON keeps its `min_points` key (always 1), so the file's shape is unchanged; nothing reads it, and it can be dropped with the site's next change.
- **Not changed:** the map's display-only simplification (`publish.DISPLAY_SIMPLIFY_METRES`) still works one polygon at a time, so neighbouring suburbs on the map overlap and gap by a few square kilometres in all; the numbers never use those shapes.
- **State at this entry:** 30 Melbourne runs, 273.6 km, 22 of 446 suburbs; 26 runs from home, reaching 20 suburbs.

## Progress (2026-11-28)

- **Phase 1's definition of Melbourne tightened.** A Vicmap locality now counts only when its centroid, computed in EPSG:7855, lies inside `MELBOURNE_BBOX` (`boundaries.select_melbourne`); before, every locality touching the box counted.
- That drops 33 of the 479 localities, all mostly outside the box, such as Drysdale, Clifton Springs and St Leonards on the Bellarine Peninsula, Macedon, Riddells Creek, Healesville, Gembrook, Koo Wee Rup and Little River.
- None of the 33 had been visited, so the visited count is unchanged.
- **New: `tracked_data/melbourne_localities.csv`**, the 446 locality names. `progress.load_publish_suburbs` counts exactly those, and rebuilding from `data/VMADMIN.gdb` fails, naming the differences, if the rule's result no longer matches the list.
- **Not checked:** whether the box's edges, such as the southern edge at -38.15, cut off localities that belong. The tracked polygons only cover localities that touch the box, so that needs the source geodatabase.
- **New: runs from home.** The README's goal is to run every suburb from the apartment, so `progress.compute` now records, per run, how far its first trackpoint is from `boundaries.HOME_LATLON` and whether that is within `boundaries.HOME_RADIUS_M` (1 km).
- Each suburb also gets a `runs_from_home` count, and `melbourne-run status` prints both after the headline numbers.
  Which runs count toward the totals is unchanged.
- 26 of the 30 runs start from home, all within 700 m of it.
  The other 4, from July 2026, start about 15 km away.
  They are the only runs through Box Hill and Box Hill North, so runs from home reach 20 of the 22 suburbs.
- The published map and numbers do not show the flag.
- **State at this entry:** 30 Melbourne runs, 273.5 km, 22 of 446 suburbs; 26 runs from home, reaching 20 suburbs.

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
- **Phase 2 done, fetch strategy revised.** `src/melbourne_run/street_graph.py` implements `fetch_base_graph`/`apply_overrides`/`build_graph`, but the original per-suburb `graph_from_place` + `nx.compose` design (below) turned out to fragment badly: a 2-suburb graph had 84 connected components, and a 5-suburb graph had **229** (70% of nodes outside the largest component) — because each suburb's Overpass query resolves its own boundary/node IDs, so streets crossing a suburb line never share a node. Fixed by switching to a **single combined-polygon fetch**: `fetch_base_graph` now unions the requested suburbs' boundaries (via the previously-unused `boundaries.load_suburbs()`) into one buffered polygon and pulls the whole area in one `ox.graph_from_polygon` call, so shared intersections are naturally one node. Caching is now all-or-nothing on the exact suburb list (changing the list re-fetches the whole combined area) rather than incremental per-suburb. `build_graph` also now keeps only the largest weakly-connected component (`prune_to_largest_component`) and prints a report of whatever it drops, so remaining genuine gaps (missing footbridges, closed-off shortcuts — not fetch artifacts) can be found and patched via `graph_overrides.csv` (still empty; not yet exercised - it has 4 `add_edge` rows now). On the same 5-suburb set, this took the largest component from 30% of nodes to 77% (6,869 of 8,908) — the long tail of small leftover components looks like real OSM data quirks (dozens of 2-node stub pockets, and one larger ~1,549-node pocket, likely a real gap worth investigating) rather than suburb-seam artifacts.
- **New:** `notebooks/explore_street_graph.ipynb` — a thin driver (matching the `sync_and_map_runs.ipynb` pattern) for visualizing/inspecting the graph: a quick static `ox.plot_graph` sanity check, an interactive `geopandas.explore()` map coloured by street type, a lat/lon → nearest-node lookup helper for writing override rows, and a connectivity sanity check (now trivial by construction, since `build_graph` prunes and reports internally).
- **Not started:** Phase 3 (progress tracker) and Phase 4 (pathfinding) — no `progress.py`/`planner.py` yet.

## Phase 0 — Consolidation groundwork (done)

Promote notebook logic into real modules so notebooks become thin drivers (matching the pattern `sync_and_map_runs.ipynb` already uses for ingestion):
- New `src/melbourne_run/boundaries.py` and `src/melbourne_run/street_graph.py` will absorb the relevant cells from `data_retrieval.ipynb` (done; the notebook has since been removed).
- Any new module that touches `data/` takes a `data_dir` parameter defaulting to `paths.DATA_DIR` (the repo-root `data/`, from `src/melbourne_run/paths.py`) — never hardcode paths, since `data/` is gitignored/re-downloadable.

## Phase 1 — Geographic definition of Melbourne (done)

**Deliverable:** `src/melbourne_run/boundaries.py` with `load_suburbs(data_dir=paths.DATA_DIR) -> geopandas.GeoDataFrame` and `suburb_containing(lat, lon) -> str | None`, backed by a canonical `data/suburbs.geojson` (EPSG:4326, one polygon per suburb, generated once from `VMADMIN.gdb`).

**Reuse:** the existing `VMADMIN.gdb` load + EPSG:7855→4326 reprojection + metro-bbox filter from `data_retrieval.ipynb` cells 4–5 (now in `boundaries.py`; the notebook has since been removed).

**Concrete task:** define the Melbourne metro scope explicitly as a constant (bbox and/or an explicit suburb-name allowlist) in `boundaries.py` — not inferred — so it stays easy to edit if the scope changes.

## Phase 2 — Graph-based route-planning map (done)

This is the phase the README explicitly flags as needing to be "easy to edit later," since real-world conditions (closed paths, missing connections) won't match government/OSM data. Design as first planned: separate the **regenerable base graph** from **hand-edited overrides**.
The override layer was retired on 2026-12-08 (see that progress entry): the graph is the OSM fetch plus pruning, and corrections go into OpenStreetMap itself, found with `melbourne-run osm-gaps`.

**New module:** `src/melbourne_run/street_graph.py`:
- `fetch_base_graph(suburbs, data_dir)` — unions the requested suburbs' boundary polygons (via `boundaries.load_suburbs()`) into one buffered polygon and pulls the whole area in a single `osmnx.graph_from_polygon(..., network_type="walk")` call, cached to `data/street_graph.graphml` (networkx's native, text-based format). Caching is all-or-nothing on the exact suburb list.
- ~~`apply_overrides(graph, overrides_path)` — reads a small hand-maintained `graph_overrides.csv` and mutates the graph.~~ Retired 2026-12-08.
- `prune_to_largest_component(graph)` — keeps only the largest weakly-connected component, reporting node-count/centroid summaries of whatever else it drops.
- `build_graph(suburbs, data_dir)` — loads base + prunes, returns the final `networkx.MultiDiGraph` for Phase 4.

**Scope decision (revised — see Progress log above):** originally fetched per-suburb and merged via `networkx.compose`, but that fragmented the graph badly at suburb boundaries. Now fetches the whole requested area as one combined polygon in a single call; the trade-off is losing per-suburb incremental caching (any suburb-list change re-fetches everything), in exchange for a graph that's actually usable for pathfinding.

## Phase 3 — Progress tracker (done, differently)

Built on 2026-11-09 from the tracked run store rather than `all_routes.csv`, and published to the website; see that progress entry.
The plan as first written:

**Deliverable:** `src/melbourne_run/progress.py` writing `data/progress.csv` (one row per suburb: `name, status, first_run_id, first_run_date, distance_km_in_suburb`) and `summary() -> dict` with `suburbs_hit`, `suburbs_total`, `total_km`, `total_runs`.

**Reuse:** `all_routes.csv` from `past_route_plotter.py` (already has `name,id,coords` per run) as input — no re-parsing of GPX needed.

**Core logic:** spatial join of each route's coordinates against `boundaries.py`'s suburb polygons (`geopandas.sjoin` / `shapely.Point`).

**"Hit" definition (v1):** any single trackpoint inside a suburb polygon counts as hit. Keep the threshold as a parameter (e.g. `min_points`) rather than hardcoded, so it can be tightened later if corner-clipping produces false positives.

## Phase 4 — Pathfinding (v1 done)

**Deliverable:** `src/melbourne_run/planner.py` using `networkx.shortest_path` / `astar_path` on the Phase 2 graph.
- Store the Southbank home location as a named constant, not inlined (done: `boundaries.HOME_LATLON`).
- v1: shortest path from home to the nearest unhit suburb (done 2026-12-08; see that progress entry).
- v2: distance-constrained variants (target a desired run length) — networkx has no native support, so implement as nearest-neighbor waypoint insertion or A* penalizing deviation from target km.
- v3 (public transport for far suburbs): needs GTFS/PTV API data not currently in the project — flag as a separate future spike, not blocking Phases 1–4.
- "Minimize retraced steps": dropped by the owner on 2026-12-08 ("forget about the keeping retraced steps to a minimum").
  As first written, it was deferred until Phase 3 was solid, since it needed a `run_edges.csv` (edge-coverage counts) built the same way as the suburb-intersection logic, applied to graph edges instead of polygons.

## Verification

Each phase is verifiable independently, without a UI:
- Phase 1: run `boundaries.load_suburbs()` in a REPL/notebook cell, confirm suburb count and that `suburb_containing(-37.82, 144.96)` (Southbank) returns the right name.
- Phase 2: `street_graph.build_graph()` returns a non-empty `MultiDiGraph`; plot it with `folium`/`ox.plot_graph` to sanity-check connectivity; `melbourne-run osm-gaps` shows where the runs and the graph disagree.
- Phase 3: run `progress.summary()` against existing `gpx/`/`all_routes.csv` data and manually confirm a couple of known-run suburbs show as "hit".
- Phase 4: request a path from Southbank to a known unhit suburb, plot it on folium, eyeball that it's a sane walking route.

The automated suite in `tests/` runs offline in CI on every push; add unit tests alongside each new module (Phase 4's planner included) so that stays true.
