"""Command line entry point: ``uv run melbourne-run <command>``.

The day-to-day job is "I went for a run, update everything", which touches
three things in order - the GPX archive, the tracked run store, and the
published artefacts. ``update`` does all three so none of them can be
forgotten, and each step is skippable for the times you only want one.

``sync`` is the unattended half, for the scheduled workflow: it adds new
Strava runs straight to the store, without ``gpx/``, and reports what it did
so the workflow can decide whether anything needs committing or publishing.
"""

import argparse
import asyncio
import subprocess
import sys
from pathlib import Path

from . import progress as progress_module
from . import publish, run_store
from .strava2gpx import Strava2GPXError, StravaAuthError

SITE_COPY_SCRIPT = Path("scripts/update-melbourne-runs.sh")

# Where the README explains how to get a new refresh token; every message
# about a refused or rotated token points there.
REFRESH_TOKEN_HELP = "README.md, 'Getting a new Strava refresh token'"


def _heading(text: str) -> None:
    print(f"\n== {text} ==")


def _fetch_from_strava() -> None:
    """Download any new Strava runs into ``gpx/``.

    Uses the full archive path rather than :mod:`melbourne_run.strava_sync`,
    because locally the point is to keep ``gpx/`` complete - it holds every
    run anywhere, not just the Melbourne ones, and it is the only copy.
    """
    from .all_activity_getter import get_new_activities

    asyncio.run(get_new_activities())


def _copy_to_site(site_root: Path, publish_dir: Path) -> None:
    """Hand the fresh artefacts to the website checkout.

    Delegates to the site's own copy script so the file layout it expects
    stays defined in one place, over there.
    """
    script = site_root / SITE_COPY_SCRIPT
    if not script.is_file():
        raise SystemExit(
            f"No {SITE_COPY_SCRIPT} under {site_root}. Point --site at the root "
            "of the swbuchanan.github.io checkout."
        )
    subprocess.run([str(script), str(publish_dir.resolve())], check=True)


def update(args) -> int:
    """Fetch new runs, refresh the store, and regenerate what gets published."""
    if args.fetch:
        _heading("Fetching new activities from Strava")
        try:
            _fetch_from_strava()
        except RuntimeError as error:
            print(f"Could not reach Strava: {error}", file=sys.stderr)
            print(
                "Set the keys in .env, or pass --no-fetch to rebuild from the "
                "GPX files already in gpx/.",
                file=sys.stderr,
            )
            return 1
    else:
        print("Skipping the Strava fetch (--no-fetch).")

    _heading("Refreshing the tracked run store")
    runs, added, skipped = run_store.bootstrap_from_gpx()
    for run in added:
        print(f"  + {run.id}")
    print(
        f"{len(added)} Melbourne run(s) added; store now holds {len(runs)} "
        f"-> {run_store.DEFAULT_STORE_PATH}"
    )
    if skipped:
        # A few truncated downloads live in the archive permanently; name them
        # once rather than reprinting the same list on every update.
        print(f"{len(skipped)} unreadable GPX file(s) ignored.", end="")
        if args.verbose:
            print()
            for name, reason in skipped:
                print(f"  - {name}: {reason}")
        else:
            print(" Pass --verbose to list them.")

    _heading("Regenerating the published tracker")
    map_path, _ = publish.main(args.output)

    if args.site:
        _heading("Copying into the website checkout")
        _copy_to_site(Path(args.site), Path(args.output))
        print(
            f"\nCommit and push {args.site} to publish. "
            "Nothing has been committed for you."
        )
    else:
        print(
            f"\nTo publish, copy these into the website checkout:\n"
            f"  cd /path/to/swbuchanan.github.io\n"
            f"  ./{SITE_COPY_SCRIPT} {Path(args.output).resolve()}\n"
            f"...or re-run this with --site /path/to/swbuchanan.github.io.\n"
            f"Open {map_path} over HTTP to preview it; tiles need a Referer."
        )
    return 0


def _write_outputs(path: str, outputs: dict[str, str]) -> None:
    """Append ``key=value`` lines in the format of GitHub's ``$GITHUB_OUTPUT``."""
    with open(path, "a", encoding="utf-8") as file:
        file.writelines(f"{key}={value}\n" for key, value in outputs.items())


def sync(args) -> int:
    """Add new Melbourne runs from Strava to the store, without ``gpx/``.

    Never prints a token. When Strava rotates the refresh token, the new one
    exists only in this process, so the runs fetched are still saved and the
    rotation is reported as ``token_rotated=true`` for the caller to act on.
    """
    try:
        # strava_sync reads the credentials when it is imported.
        from . import strava_sync
    except RuntimeError as error:
        # config.py names a missing variable without its value.
        print(f"{error} Set it in .env or the environment.", file=sys.stderr)
        return 1

    try:
        _, added, rotated = asyncio.run(strava_sync.sync(args.store))
    except StravaAuthError as error:
        print(
            f"{error}. If STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET are "
            f"right, the refresh token (REFRESH_TOKEN) has been replaced or "
            f"revoked; get a new one as described in {REFRESH_TOKEN_HELP}.",
            file=sys.stderr,
        )
        return 1
    except Strava2GPXError as error:
        print(f"Could not reach Strava: {error}", file=sys.stderr)
        return 1

    for run in added:
        print(f"  + {run.id}")
    if rotated:
        print(
            "Strava issued a new refresh token and invalidated the old one. "
            "It was not saved, so REFRESH_TOKEN no longer works; get a new "
            f"one as described in {REFRESH_TOKEN_HELP}.",
            file=sys.stderr,
        )
    if args.github_output:
        _write_outputs(
            args.github_output,
            {"added": str(len(added)), "token_rotated": str(bool(rotated)).lower()},
        )
    return 0


def status(args) -> int:
    """Print the current numbers without touching anything."""
    print(progress_module.compute().summary())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="melbourne-run", description=__doc__.splitlines()[0]
    )
    commands = parser.add_subparsers(dest="command")

    update_parser = commands.add_parser(
        "update",
        help="fetch new runs, refresh the store, regenerate the tracker",
    )
    update_parser.add_argument(
        "--no-fetch",
        dest="fetch",
        action="store_false",
        help="skip Strava and rebuild from the GPX files already on disk",
    )
    update_parser.add_argument(
        "--output",
        default=publish.DEFAULT_OUTPUT_DIR,
        help=f"where to write the artefacts (default: {publish.DEFAULT_OUTPUT_DIR})",
    )
    update_parser.add_argument(
        "--verbose",
        action="store_true",
        help="list the GPX files that could not be read",
    )
    update_parser.add_argument(
        "--site",
        help="root of the swbuchanan.github.io checkout; copy the artefacts in",
    )
    update_parser.set_defaults(func=update)

    sync_parser = commands.add_parser(
        "sync",
        help="add new Strava runs to the run store only, for unattended use",
    )
    sync_parser.add_argument(
        "--store",
        default=run_store.DEFAULT_STORE_PATH,
        help=f"the run store to update (default: {run_store.DEFAULT_STORE_PATH})",
    )
    sync_parser.add_argument(
        "--github-output",
        metavar="FILE",
        help="append added=<count> and token_rotated=<true|false> to FILE, "
        "as GitHub Actions' $GITHUB_OUTPUT expects",
    )
    sync_parser.set_defaults(func=sync)

    status_parser = commands.add_parser(
        "status", help="print the current progress numbers and exit"
    )
    status_parser.set_defaults(func=status)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
