# Introduction

This is a version of my previous Canberra-based running project.
When living in Canberra I set a goal to run every street, inspired by Tom7.
I ended up moving out of Canberra before I could complete the project.
Now the idea lives on in Melbourne, although the goal is slightly different, since I think Melbourne is too big to run every street.
Instead, my first goal will be to run in every suburb at least once from my apartment in Southbank, and maybe eventually to run from Southbank to every suburb.
I have about 3 years to complete this, starting from August 2026.
I also intend to develop a framework to help me plan my routes in an optimal way that involves a minimum of retraced steps.

My next steps are the following
- the exact geographic definition of Melbourne,
- a graph-based map that I can use to plan routes and track my progress,
    - this should be easy to edit later, since I expect that there will be edges that I need to add/remove based on real-life conditions that aren't reflected in government maps
- set up a progress tracker that contains information like number of runs and total kilometers run, and how many suburbs I Have hit and how many I have remaining
- some pathfinding algorithms that can help me find routes for the remaining suburbs
    - eventually I want to be able to select run distances, and possibly at some point this should integrate public transport info if there are places that are too far to run to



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
