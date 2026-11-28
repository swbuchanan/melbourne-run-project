# Introduction

This is a version of my previous Canberra-based running project.
When living in Canberra I set a goal to run every street, inspired by Tom7.
I ended up moving out of Canberra before I could complete the project.
Now the idea lives on in Melbourne, although the goal is slightly different, since I think Melbourne is too big to run every street.
Instead, my first goal will be to run in every suburb at least once from my apartment in Southbank, and maybe eventually to run from Southbank to every suburb.
I have about 3 years to complete this, starting from August 2026.
I also intend to develop a framework to help me plan my routes in an optimal way that involves a minimum of retraced steps.

My next steps are the following
- the exact geographic definition of Melbourne (settled; see [What counts as Melbourne](#what-counts-as-melbourne)),
- a graph-based map that I can use to plan routes and track my progress,
    - this should be easy to edit later, since I expect that there will be edges that I need to add/remove based on real-life conditions that aren't reflected in government maps
- set up a progress tracker that contains information like number of runs and total kilometers run, and how many suburbs I Have hit and how many I have remaining
- some pathfinding algorithms that can help me find routes for the remaining suburbs
    - eventually I want to be able to select run distances, and possibly at some point this should integrate public transport info if there are places that are too far to run to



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

# Updating progress

After a run, from the repository root:

```sh
uv run melbourne-run update --site /path/to/swbuchanan.github.io
```

That pulls new activities from Strava into `gpx/`, refreshes
`tracked_data/melbourne_runs.json`, regenerates the published map and figures
into `publish/`, and copies them into the website checkout. Commit and push the
website to publish them. Add `--no-fetch` to rebuild without calling Strava, or
use `uv run melbourne-run status` to just print the current numbers.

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
