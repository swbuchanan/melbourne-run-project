"""Append newly published Melbourne runs from Strava to the run store.

This is the unattended half of the pipeline, designed to run in CI where
neither ``gpx/`` nor ``data/`` exists. It is deliberately frugal with the
Strava API: one listing request filtered to activities newer than the store's
newest run, then one stream request per activity that is both a run and
started inside the Melbourne bounding box. A normal week costs a handful of
reads against a 1,000/day quota, so a fresh checkout never risks the
rate-limit problems that re-downloading the whole GPX archive would.

Runs are *not* written to ``gpx/``; the store is the only output. Use
:mod:`melbourne_run.all_activity_getter` when you want the GPX archive on a
local machine too.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import run_store
from .config import REFRESH_TOKEN, STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET
from .strava2gpx import Strava2GPX, StravaDailyRateLimitError

# Strava's `after` filter is exclusive on the timestamp, but clocks and
# rounding are not worth trusting at the boundary; overlap slightly and let
# `run_store.merge` drop anything already held.
OVERLAP = timedelta(minutes=1)

RUN_TYPES = {"run", "trailrun", "virtualrun"}


def _parse_start(activity) -> datetime | None:
    start = activity.get("start_date")
    if not start:
        return None
    return datetime.fromisoformat(start).astimezone(UTC)


def _is_melbourne_run(activity) -> bool:
    """Cheap pre-filter from the activity list, before spending a stream read.

    ``start_latlng`` is empty for activities with no GPS (treadmill runs), and
    the project's definition of Melbourne is a bounding box, so a run that
    merely started in the box is worth fetching; whether it actually touched a
    suburb is decided later, from its route (:func:`melbourne_run.progress.compute`).
    """
    if activity.get("type", "").lower().replace(" ", "") not in RUN_TYPES:
        return False
    start_latlng = activity.get("start_latlng") or []
    if len(start_latlng) != 2:
        return False
    return run_store.is_in_melbourne([start_latlng])


async def _list_new_activities(client: Strava2GPX, after: datetime | None):
    """All activities Strava has published since ``after``, newest page first."""
    after_timestamp = None if after is None else (after - OVERLAP).timestamp()
    activities = []
    page = 1
    while True:
        batch = await client.get_strava_activities(page=page, after=after_timestamp)
        if not batch:
            break
        activities.extend(batch)
        page += 1
    return activities


async def _fetch_coords(client: Strava2GPX, activity_id: int):
    """The latitude/longitude stream for one activity, as (lat, lon) pairs."""
    client.streams = dict.fromkeys(client.streams, 0) | {"latlng": 1}
    streams = await client.get_data_stream(activity_id)
    latlng = (streams or {}).get("latlng", {}).get("data") or []
    return [(float(lat), float(lon)) for lat, lon in latlng]


async def sync(
    path: Path | str = run_store.DEFAULT_STORE_PATH,
) -> tuple[list[run_store.Run], list[run_store.Run], str | None]:
    """Fetch new Melbourne runs into the store and save it.

    Returns the full store, the runs that were added, and a rotated Strava
    refresh token if Strava issued one (the caller must persist it, or the
    next unattended run cannot authenticate).
    """
    runs = run_store.load(path)
    after = run_store.latest_start(runs)
    print(
        f"Store holds {len(runs)} Melbourne run(s); "
        f"asking Strava for activities after {after or 'the beginning'}"
    )

    client = Strava2GPX(STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET, REFRESH_TOKEN)
    found = []
    try:
        await client.connect()
        activities = await _list_new_activities(client, after)
        candidates = [
            activity for activity in activities if _is_melbourne_run(activity)
        ]
        print(
            f"{len(activities)} new activity(s) on Strava, "
            f"{len(candidates)} of them Melbourne run(s)"
        )

        for activity in candidates:
            start = _parse_start(activity)
            if start is None:
                print(f"Skipping activity {activity.get('id')}: no start date")
                continue
            run_id = run_store.run_id_for(start)
            try:
                coords = await _fetch_coords(client, activity["id"])
            except StravaDailyRateLimitError as error:
                print(f"{error}\nStopping; the runs fetched so far are kept.")
                break
            except Exception as error:  # noqa: BLE001
                # Deliberately broad: skip one bad activity, keep going.
                print(f"Skipping {run_id}: {error}")
                continue
            if not coords or not run_store.is_in_melbourne(coords):
                print(f"Skipping {run_id}: no Melbourne trackpoints")
                continue
            found.append(
                run_store.Run(
                    id=run_id,
                    start=start,
                    coords=run_store.decimate(coords),
                    source="strava",
                    strava_id=int(activity["id"]),
                )
            )
            print(f"Fetched {run_id} ({len(coords)} points)")
    except StravaDailyRateLimitError as error:
        print(f"{error}\nStopping; the runs fetched so far are kept.")
    finally:
        await client.close()

    runs, added = run_store.merge(runs, found)
    if added:
        run_store.save(runs, path)
        print(f"Added {len(added)} run(s); store now holds {len(runs)} -> {path}")
    else:
        print("No new Melbourne runs; store left untouched.")

    rotated = client.refresh_token if client.refresh_token_rotated else None
    return runs, added, rotated


if __name__ == "__main__":
    asyncio.run(sync())
