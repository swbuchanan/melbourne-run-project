"""
Use the strava2gpx library, which I'm in the process of refactoring a bit,
to fetch all of my running activities.

It gets the files in reverse order (most recent first). get_new_activities
saves them to gpx files in the repo-root gpx/ directory, while
get_all_activities still writes them to the current directory.
"""

import asyncio

import pandas as pd

from . import paths
from .config import REFRESH_TOKEN, STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET
from .strava2gpx import (
    Strava2GPX,
    StravaDailyRateLimitError,
)


def get_existing_activity_ids():
    """Find downloaded activities even when the route CSV does not exist."""
    existing_activity_ids = {
        path.name for path in paths.GPX_DIR.glob("run_*.gpx") if path.is_file()
    }

    try:
        activities_csv = pd.read_csv(paths.ALL_ROUTES_CSV, usecols=["id"])
    except FileNotFoundError:
        routes = [
            {"name": activity_id, "id": activity_id, "coords": None}
            for activity_id in sorted(existing_activity_ids)
        ]
        pd.DataFrame(routes, columns=["name", "id", "coords"]).to_csv(
            paths.ALL_ROUTES_CSV, index=False
        )
        print(
            f"{paths.ALL_ROUTES_CSV} did not exist, so it was created with "
            f"{len(routes)} existing GPX activities."
        )
    except (pd.errors.EmptyDataError, pd.errors.ParserError, ValueError) as error:
        print(
            f"Could not read {paths.ALL_ROUTES_CSV}: {error}. Using GPX files instead."
        )
    else:
        existing_activity_ids.update(activities_csv["id"].dropna())

    return existing_activity_ids


async def get_all_activities():
    """
    put in your Strava Api client_id, refresh_token, and client_secret
    """

    # create an instance of strava2gpx
    s2g = Strava2GPX(STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET, REFRESH_TOKEN)

    try:
        # connect to the Strava API
        await s2g.connect()

        # get a list of all user's Strava activities
        activities_list = await s2g.get_activities_list()
        print(activities_list)

        for activity in activities_list:
            activity_id = activity[1]
            activity_type = activity[-1].lower()
            timestamp = activity[-2]
            if activity_type == "run":
                try:
                    await s2g.write_to_gpx(activity_id, f"run_{timestamp}")
                except Exception:  # noqa: BLE001
                    # Deliberately broad: skip one failed activity, keep going.
                    print(f"failed to get activity {activity_id}")
                    continue
    finally:
        await s2g.close()


async def get_new_activities():
    """
    get new activities from the Strava API
    """
    # create an instance of strava2gpx
    s2g = Strava2GPX(STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET, REFRESH_TOKEN)

    try:
        await s2g.connect()
        activities_list = await s2g.get_activities_list()
        existing_activity_ids = get_existing_activity_ids()
        paths.GPX_DIR.mkdir(exist_ok=True)
        num_new_activities = 0

        for activity in activities_list:
            activity_id = activity[1]
            activity_type = activity[-1].lower()
            timestamp = activity[-2]
            activity_filename = f"run_{timestamp}.gpx"

            if activity_type != "run" or activity_filename in existing_activity_ids:
                continue

            print(f"New activity {activity_filename} found")
            try:
                output = paths.GPX_DIR / f"run_{timestamp}"
                await s2g.write_to_gpx(activity_id, output)
            except StravaDailyRateLimitError as error:
                print(error)
                print("Stopping without requesting any more activities.")
                break
            except Exception as error:  # noqa: BLE001
                # Deliberately broad: skip one bad activity, keep going.
                print(f"Failed to get activity {activity_id}: {error}")
                continue

            existing_activity_ids.add(activity_filename)
            num_new_activities += 1

        print(
            f"Done getting new activities. {num_new_activities} new activities added."
        )
    except StravaDailyRateLimitError as error:
        print(error)
        print("Stopping without requesting any more activities.")
    finally:
        await s2g.close()


if __name__ == "__main__":
    asyncio.run(get_new_activities())
