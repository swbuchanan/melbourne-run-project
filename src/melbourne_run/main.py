"""Command line entry point: ``uv run melbourne-run <command>``.

The day-to-day job is "I went for a run, update everything", which touches
three things in order - the GPX archive, the tracked run store, and the
published artefacts. ``update`` does all three so none of them can be
forgotten, and each step is skippable for the times you only want one.

``sync`` is the unattended half, for the scheduled workflow: it adds new
Strava runs straight to the store, without ``gpx/``, and reports what it did
so the workflow can decide whether anything needs committing or publishing.

``plan`` looks ahead: it ranks the suburbs not yet run by how far they are
from home along the streets, and writes the route to one of them for a watch.

``osm-gaps`` is separate from all of that: it checks the stored runs against
the OpenStreetMap street graph and writes a local list of places where OSM
may need a correction, for the owner to review and submit by hand.
"""

import argparse
import asyncio
import subprocess
import sys
from pathlib import Path

from . import boundaries, overpass, paths, publish, run_store
from . import progress as progress_module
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


def _km(metres: float) -> str:
    return f"{metres / 1000:.1f} km"


def plan(args) -> int:
    """Rank the unvisited suburbs by street distance and write one route.

    Writes only the route file, under ``data/`` unless ``--output`` says
    otherwise; nothing it writes is tracked or published.
    """
    # Imported here so that the other commands do not load osmnx.
    from . import planner

    home = boundaries.HOME_LATLON
    suburbs = progress_module.load_publish_suburbs()
    current = progress_module.compute(suburbs=suburbs)
    visited = planner.visited_suburbs(current)
    radius_m = args.radius_km * 1000
    # Checked before the graph, which takes a minute to load.
    if args.suburb:
        wanted = args.suburb.upper()
        if wanted not in current.per_suburb.index:
            raise SystemExit(
                f"{args.suburb} is not one of the {current.suburbs_total} "
                "Melbourne suburbs; no route written."
            )
        if wanted in visited:
            raise SystemExit(f"{args.suburb} has already been run; no route written.")

    _heading("Loading the street graph")
    graph = planner.load_graph(radius_m, suburbs, data_dir=args.data_dir, home=home)
    result = planner.plan(
        graph, suburbs, visited, home=home, depth_m=args.depth_m, radius_m=radius_m
    )

    _heading("Unvisited suburbs nearest home by street")
    print(
        f"{len(visited)} of {current.suburbs_total} suburbs visited. The graph "
        f"covers the {result.in_range} unvisited ones within "
        f"{args.radius_km:g} km of home."
    )
    if not result.ranked:
        print("No unvisited suburb can be reached; try a larger --radius-km.")
        return 1

    nearest = result.ranked[: args.nearest]
    entered = planner.suburbs_entered([result.route(r) for r in nearest], suburbs)
    width = max(len(publish.display_name(reach.suburb)) for reach in nearest)
    for rank, (reach, on_route) in enumerate(zip(nearest, entered, strict=True), 1):
        line = (
            f"{rank:3}. {publish.display_name(reach.suburb):<{width}}"
            f"  {_km(reach.metres):>7} there, {_km(reach.out_and_back_m):>7} "
            "out and back"
        )
        if not result.proven(reach):
            line += " *"
        others = [s for s in on_route if s not in visited and s != reach.suburb]
        if others:
            line += "  also enters " + ", ".join(map(publish.display_name, others))
        print(line)
    print(
        "Distances are along the streets, from the graph node nearest home to "
        f"{args.depth_m:g} m inside each suburb."
    )
    if not all(result.proven(reach) for reach in nearest):
        print(
            f"* Beyond the graph's {args.radius_km:g} km: a shorter route may "
            "leave it. Plan with a larger --radius-km to be sure."
        )
    if result.unreachable:
        names = ", ".join(map(publish.display_name, result.unreachable))
        print(f"No street goes {args.depth_m:g} m into: {names}.")

    chosen = result.reach(args.suburb) if args.suburb else result.ranked[0]
    if chosen is None:
        raise SystemExit(
            f"{args.suburb} cannot be reached within the {args.radius_km:g} km "
            "graph; no route written."
        )

    route = result.route(chosen)
    name = f"{publish.display_name(chosen.suburb)} and back"
    output = args.output or planner.default_route_path(chosen.suburb, args.data_dir)
    path = planner.write_gpx(route, output, name)
    print(f"\nWrote {name} ({_km(route.out_and_back_m)}) to {path}")
    return 0


def _positive(cast):
    """An argparse type: ``cast`` the text, and refuse zero or less."""

    def parse(text: str):
        value = cast(text)
        if not value > 0:
            raise argparse.ArgumentTypeError(f"must be more than 0, not {text}")
        return value

    return parse


def osm_gaps(args) -> int:
    """List the places where runs leave the street graph, for OSM review."""
    # osm_gaps pulls in folium and the graph code; only this command needs them.
    from . import osm_gaps as osm_gaps_module

    report, written = osm_gaps_module.main(
        suburbs=args.suburbs,
        data_dir=args.data_dir,
        store=args.store,
        output_dir=args.output,
    )
    print(osm_gaps_module.summary(report))
    print("\nWrote:")
    for path in written:
        print(f"  {path}")
    print(
        "These stay on this machine. Review each place and submit any "
        "correction on openstreetmap.org yourself; nothing was sent to OSM."
    )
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

    # Literal defaults here, so that building the parser does not import the
    # planner and with it osmnx; test_main checks they match the planner's.
    plan_parser = commands.add_parser(
        "plan",
        help="rank the unvisited suburbs by street distance from home and "
        "write the out-and-back route to one of them",
    )
    plan_parser.add_argument(
        "--nearest",
        type=_positive(int),
        default=5,
        metavar="N",
        help="how many of the nearest unvisited suburbs to list (default: 5)",
    )
    plan_parser.add_argument(
        "--suburb",
        metavar="NAME",
        help="write the route to this suburb instead of the nearest one",
    )
    plan_parser.add_argument(
        "--radius-km",
        type=_positive(float),
        default=8.0,
        metavar="KM",
        help="build the street graph over every suburb within this distance of "
        "home; distances up to it are the shortest possible (default: 8)",
    )
    plan_parser.add_argument(
        "--depth-m",
        type=_positive(float),
        default=50.0,
        metavar="METRES",
        help="how far inside a suburb's boundary a route goes (default: 50)",
    )
    plan_parser.add_argument(
        "--output",
        metavar="PATH",
        help="where to write the route as GPX, there and back to home "
        "(default: DIR/routes/<suburb>.gpx)",
    )
    plan_parser.add_argument(
        "--data-dir",
        type=Path,
        default=paths.DATA_DIR,
        metavar="DIR",
        help="where the street graph is cached and the route is written "
        f"(default: {paths.DATA_DIR})",
    )
    plan_parser.set_defaults(func=plan)

    gaps_parser = commands.add_parser(
        "osm-gaps",
        help="list places where runs leave the OSM street graph, for review",
    )
    gaps_parser.add_argument(
        "--suburbs",
        nargs="+",
        metavar="SUBURB",
        help="the suburbs whose street graph to check against (default: "
        "street_graph.SUBURBS_WITHIN_10KM_OF_SOUTHBANK)",
    )
    gaps_parser.add_argument(
        "--store",
        default=run_store.DEFAULT_STORE_PATH,
        help=f"the run store to check (default: {run_store.DEFAULT_STORE_PATH})",
    )
    gaps_parser.add_argument(
        "--data-dir",
        default=paths.DATA_DIR,
        help=f"where the graph and suburb data are cached (default: {paths.DATA_DIR})",
    )
    gaps_parser.add_argument(
        "--output",
        help="where to write the GeoJSON, CSV and map (default: DATA_DIR/osm_gaps)",
    )
    gaps_parser.set_defaults(func=osm_gaps)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except overpass.OverpassBusyError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
