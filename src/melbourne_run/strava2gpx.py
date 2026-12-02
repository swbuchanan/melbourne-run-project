# Modified copy of strava2gpx by James Phelps (https://github.com/Jime567/strava2gpx),
# vendored into this package and changed for this project.
#
# Copyright (c) 2024 James Phelps
# Licensed under the MIT License; the full text is in LICENSE.strava2gpx next
# to this file.

import asyncio
import logging
import math
import os
import time

import aiofiles
import aiohttp

logger = logging.getLogger(__name__)

# (Elsewhere in your application setup, configure logging handlers/formatters,
# e.g. logging.basicConfig(level=logging.INFO) or more advanced config.)


class Strava2GPXError(Exception):
    """Base exception for errors in Strava2GPX operations"""

    # TODO: figure out what to do here


class StravaDailyRateLimitError(Strava2GPXError):
    """Raised when no more API reads are available until midnight UTC."""


class StravaAuthError(Strava2GPXError):
    """Raised when Strava refuses the client id, client secret or refresh token.

    A refresh token stops working when Strava has issued a newer one in its
    place, or when the athlete revokes the application's access.
    """


class Strava2GPX:
    def __init__(self, client_id, client_secret, refresh_token):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.refresh_token_rotated = False
        self.access_token = None
        self.activities_list = None
        self._rate_limit_wait_until = 0
        self._daily_rate_limit_exhausted = False
        # I guess it's better to reuse one session for all requests
        self.session = aiohttp.ClientSession()
        self.streams = {
            "latlng": 1,
            "altitude": 1,
            "heartrate": 0,
            "cadence": 0,
            "watts": 0,
            "temp": 0,
        }

    async def close(self):
        await self.session.close()

    @staticmethod
    def _rate_limit_pair(headers, name):
        try:
            short_limit, daily_limit = headers[name].split(",")
            return int(short_limit), int(daily_limit)
        except (KeyError, TypeError, ValueError):
            return None

    def _record_rate_limits(self, headers):
        """Remember when another read is safe, based on Strava's headers."""
        rate_limits = (
            ("X-RateLimit-Limit", "X-RateLimit-Usage"),
            ("X-ReadRateLimit-Limit", "X-ReadRateLimit-Usage"),
        )

        for limit_name, usage_name in rate_limits:
            limits = self._rate_limit_pair(headers, limit_name)
            usage = self._rate_limit_pair(headers, usage_name)
            if not limits or not usage:
                continue

            short_limit, daily_limit = limits
            short_usage, daily_usage = usage
            logger.info(
                "%s: %d/%d this window, %d/%d today",
                usage_name,
                short_usage,
                short_limit,
                daily_usage,
                daily_limit,
            )

            if daily_usage >= daily_limit:
                self._daily_rate_limit_exhausted = True
            if short_usage >= short_limit:
                now = time.time()
                next_window = math.floor(now / 900 + 1) * 900
                self._rate_limit_wait_until = max(
                    self._rate_limit_wait_until, next_window + 1
                )

    async def _wait_for_rate_limit(self):
        if self._daily_rate_limit_exhausted:
            raise StravaDailyRateLimitError(
                "Strava daily read limit reached; retry after midnight UTC."
            )

        delay = self._rate_limit_wait_until - time.time()
        if delay > 0:
            logger.warning(
                "Strava short-term rate limit reached; waiting %.0f seconds", delay
            )
            await asyncio.sleep(delay)
        self._rate_limit_wait_until = 0

    async def _get_json(self, url, *, params=None):
        """Make a rate-limit-aware authenticated GET request."""
        headers = {"Authorization": f"Bearer {self.access_token}"}

        while True:
            await self._wait_for_rate_limit()
            try:
                async with self.session.get(
                    url, headers=headers, params=params
                ) as response:
                    self._record_rate_limits(response.headers)

                    if response.status == 429:
                        retry_after = response.headers.get("Retry-After")
                        if retry_after and retry_after.isdigit():
                            self._rate_limit_wait_until = max(
                                self._rate_limit_wait_until,
                                time.time() + int(retry_after) + 1,
                            )
                        elif not self._daily_rate_limit_exhausted:
                            now = time.time()
                            self._rate_limit_wait_until = (
                                math.floor(now / 900 + 1) * 900 + 1
                            )
                        await self._wait_for_rate_limit()
                        continue

                    response.raise_for_status()
                    return await response.json()
            except aiohttp.ClientResponseError:
                raise
            except aiohttp.ClientError as error:
                raise Strava2GPXError(f"Network error requesting {url}") from error

    async def connect(self):
        """Connect to Strava API and get the access token"""
        self.access_token = await self.refresh_access_token()

    # Gets a list of activities from Strava and stores them in self.activities_list
    # self.activities_list is a list of lists, where each inner list contains the activity name, activity ID, start date, and activity type
    # [activity_name, activity_id, start_date, activity_type] ex: ['Morning Run', 1234567890, '2021-01-01T00:00:00Z', 'Run']
    async def get_activities_list(self):
        activities = await self.get_strava_activities(1)
        masterlist = [
            [activity["name"], activity["id"], activity["start_date"], activity["type"]]
            for activity in activities
        ]
        print("Received " + str(len(masterlist)) + " activities")
        page = 1
        while len(activities) != 0:
            page += 1
            activities = await self.get_strava_activities(page)
            masterlist.extend(
                [
                    [
                        activity["name"],
                        activity["id"],
                        activity["start_date"],
                        activity["type"],
                    ]
                    for activity in activities
                ]
            )
            print("Received " + str(len(masterlist)) + " activities")
        self.activities_list = masterlist
        return masterlist

    async def refresh_access_token(self) -> str:
        """Fetch a new access token via OAuth refresh"""
        token_endpoint = "https://www.strava.com/api/v3/oauth/token"

        form_data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
        }

        try:
            logger.debug("Requesting new access token from Strava")
            resp = await self.session.post(token_endpoint, data=form_data)
            resp.raise_for_status()
        except aiohttp.ClientResponseError as e:
            # Strava answers a bad or superseded refresh token, and a wrong
            # client id or secret, with 400 or 401; retrying cannot help.
            if e.status in (400, 401):
                raise StravaAuthError(
                    f"Strava refused the credentials (HTTP {e.status})"
                ) from e
            logger.exception("HTTP error during token refresh %s", e)  # noqa: TRY401
            raise Strava2GPXError("Failed to refresh access token") from e
        except aiohttp.ClientError as e:
            # TRY401: keep the exception in the message so the log text is unchanged.
            logger.exception("HTTP error during token refresh %s", e)  # noqa: TRY401
            raise Strava2GPXError("Failed to refresh access token") from e

        data = await resp.json()
        token = data.get("access_token")
        if not token:
            # Name the fields only: the payload can carry token values.
            logger.error(
                "No access_token in Strava's response; fields: %s", sorted(data)
            )
            raise Strava2GPXError("Strava response missing access_token")

        # Strava may hand back a new refresh token, invalidating the old one.
        # Keep it so long-lived callers (e.g. unattended CI) can persist it
        # instead of failing to authenticate on their next run.
        rotated = data.get("refresh_token")
        if rotated and rotated != self.refresh_token:
            logger.info("Strava rotated the refresh token")
            self.refresh_token = rotated
            self.refresh_token_rotated = True

        logger.info("Successfully refreshed access token")
        self.access_token = token
        return token

    async def get_strava_activities(
        self, page: int = 1, per_page: int = 200, after: int | None = None
    ):
        """Fetch a page of activities.

        ``after`` is a Unix timestamp; Strava then returns only activities
        that started later than it, which lets a caller poll for new
        activities without paging through the whole history.
        """
        if not self.access_token:
            await self.refresh_access_token()

        params = {"page": page, "per_page": per_page}
        if after is not None:
            params["after"] = int(after)
        url = "https://www.strava.com/api/v3/athlete/activities"

        try:
            logger.debug("Fetching activities page=%d per_page=%d", page, per_page)
            activities = await self._get_json(url, params=params)
        except aiohttp.ClientResponseError as e:
            logger.exception(
                "Strava API returned %d for activities: %s", e.status, e.message
            )
            raise Strava2GPXError(
                f"Failed to fetch activities (status {e.status})"
            ) from e
        except aiohttp.ClientError as e:
            # TRY401: keep the exception in the message so the log text is unchanged.
            logger.exception("Network error fetching activities: %s", e)  # noqa: TRY401
            raise Strava2GPXError("Network error when fetching activities") from e

        logger.info("Retrieved %d activities on page %d", len(activities), page)
        return activities

    async def get_data_stream(self, activity_id):
        """Get the data stream from one activity"""

        api_url = f"https://www.strava.com/api/v3/activities/{activity_id}/streams"
        query_params = "time"
        # check to see which streams we should be getting
        for key, value in self.streams.items():
            if value == 1:
                query_params += f",{key}"
        url = f"{api_url}?keys={query_params}&key_by_type=true"

        try:
            logger.debug("GET activity streams for %d", activity_id)
            data = await self._get_json(url)
            logger.info("Retrieved %d streams for activity %d", len(data), activity_id)
            return data

        except aiohttp.ClientResponseError as e:
            logger.exception(
                "Strava API error %s for activity %d streams: %s",
                e.status,
                activity_id,
                e.message,
            )
            raise Strava2GPXError(
                f"Failed to fetch data streams for activity {activity_id} (HTTP {e.status})"
            ) from e

        except aiohttp.ClientError as e:
            # TRY401: keep the exception in the message so the log text is unchanged.
            logger.exception(
                "Network error fetching streams for activity %d: %s",
                activity_id,
                e,  # noqa: TRY401
            )
            raise Strava2GPXError(
                f"Network error when fetching data streams for activity {activity_id}"
            ) from e

        # try:
        #     async with aiohttp.ClientSession() as session:
        #         async with session.get(url, headers={
        #             'Authorization': f'Bearer {self.access_token}'
        #         }) as response:
        #             if response.status != 200:
        #                 raise Exception(f'Failed to get data stream for activity {activity_id}')

        #             data = await response.json()
        #             return data
        # except Exception as e:
        #     print(f'Error getting data streams: {e}')
        #     raise

    async def get_strava_activity(self, activity_id):
        api_url = "https://www.strava.com/api/v3/activities/"
        url = f"{api_url}{activity_id}?include_all_efforts=false"
        try:
            logger.debug("GET activity %d", activity_id)
            data = await self._get_json(url)
            logger.info("Retrieved data for activity %d", activity_id)
            return data

        except aiohttp.ClientResponseError as e:
            logger.exception(
                "Strava API error %d when fetching activity %d: %s",
                e.status,
                activity_id,
                e.message,
            )
            raise Strava2GPXError(
                f"Failed to fetch data for activity {activity_id} (HTTP {e.status})"
            ) from e

        except aiohttp.ClientError as e:
            # TRY401: keep the exception in the message so the log text is unchanged.
            logger.exception(
                "Network error when fetching data for activity %d: %s",
                activity_id,
                e,  # noqa: TRY401
            )
            raise Strava2GPXError(
                f"Network error fetching data for activity {activity_id}"
            ) from e

        # try:
        #     async with aiohttp.ClientSession() as session:
        #         async with session.get(url, headers={
        #             'Authorization': f'Bearer {self.access_token}'
        #         }) as response:
        #             if response.status != 200:
        #                 raise Exception('Failed to get activity: response status 200.')

        #             data = await response.json()
        #             return data
        # except Exception as e:
        #     print(f'Error getting activity: {e}')
        #     raise

    async def detect_activity_streams(self, activity):
        if activity.get("device_watts", False):
            self.streams["watts"] = 1
        else:
            self.streams["watts"] = 0
        if activity["has_heartrate"] == True:
            self.streams["heartrate"] = 1
        else:
            self.streams["heartrate"] = 0
        if "average_cadence" in activity:
            self.streams["cadence"] = 1
        else:
            self.streams["cadence"] = 0
        if "average_temp" in activity:
            self.streams["temp"] = 1
        else:
            self.streams["temp"] = 0

    async def add_seconds_to_timestamp(self, start_timestamp, seconds):
        from datetime import datetime, timedelta

        start_time = datetime.fromisoformat(start_timestamp)
        new_time = start_time + timedelta(seconds=seconds)
        return (new_time.isoformat() + "Z").replace("+00:00", "")

    # Writes the activity to a GPX file called build.gpx
    async def write_to_gpx(self, activity_id, output="build"):
        activity = await self.get_strava_activity(activity_id)
        final_path = f"{output}.gpx"
        temporary_path = f"{final_path}.part"

        gpx_content_start = f"""<?xml version="1.0" encoding="UTF-8"?>
<gpx xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://www.topografix.com/GPX/1/1 http://www.topografix.com/GPX/1/1/gpx.xsd http://www.garmin.com/xmlschemas/GpxExtensions/v3 http://www.garmin.com/xmlschemas/GpxExtensionsv3.xsd http://www.garmin.com/xmlschemas/TrackPointExtension/v1 http://www.garmin.com/xmlschemas/TrackPointExtensionv1.xsd" creator="StravaGPX" version="1.1" xmlns="http://www.topografix.com/GPX/1/1" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1" xmlns:gpxx="http://www.garmin.com/xmlschemas/GpxExtensions/v3">
 <metadata>
  <time>{activity["start_date"]}</time>
 </metadata>
 <trk>
  <name>{activity["name"]}</name>
  <type>{activity["type"]}</type>
  <trkseg>"""

        gpx_content_end = """
  </trkseg>
 </trk>
</gpx>
"""

        try:
            async with aiofiles.open(temporary_path, "w") as f:
                await f.write(gpx_content_start)

            await self.detect_activity_streams(activity)
            data_streams = await self.get_data_stream(activity_id)

            if (
                data_streams["latlng"]["original_size"]
                != data_streams["time"]["original_size"]
            ):
                raise Strava2GPXError(
                    "Activity latitude/longitude and time streams differ in length"
                )

            trkpts = []
            for i in range(data_streams["time"]["original_size"]):
                time = await self.add_seconds_to_timestamp(
                    activity["start_date"], data_streams["time"]["data"][i]
                )
                trkpt = f'''
   <trkpt lat="{float(data_streams["latlng"]["data"][i][0]):.7f}" lon="{float(data_streams["latlng"]["data"][i][1]):.7f}">
    <ele>{float(data_streams["altitude"]["data"][i]):.1f}</ele>
    <time>{time}</time>
    <extensions>
     <gpxtpx:TrackPointExtension>
'''
                trkpts.append(trkpt)

                if self.streams["temp"] == 1:
                    trkpt = f"""      <gpxtpx:atemp>{data_streams["temp"]["data"][i]}</gpxtpx:atemp>
"""
                    trkpts.append(trkpt)
                if self.streams["watts"] == 1:
                    trkpt = f"""      <gpxtpx:watts>{data_streams["watts"]["data"][i]}</gpxtpx:watts>
"""
                    trkpts.append(trkpt)
                if self.streams["heartrate"] == 1:
                    trkpt = f"""      <gpxtpx:hr>{data_streams["heartrate"]["data"][i]}</gpxtpx:hr>
"""
                    trkpts.append(trkpt)

                if self.streams["cadence"] == 1:
                    trkpt = f"""      <gpxtpx:cad>{data_streams["cadence"]["data"][i]}</gpxtpx:cad>
"""
                    trkpts.append(trkpt)

                trkpt = """     </gpxtpx:TrackPointExtension>
    </extensions>
   </trkpt>"""
                trkpts.append(trkpt)

            async with aiofiles.open(temporary_path, "a") as f:
                await f.write("".join(trkpts))
                await f.write(gpx_content_end)

            os.replace(temporary_path, final_path)
            print(f"GPX file {final_path} saved successfully.")
        except Exception as err:
            try:
                os.remove(temporary_path)
            except FileNotFoundError:
                pass
            print(f"Error writing GPX file: {err}")
            raise
