"""``melbourne-run sync``: the command the scheduled workflow runs.

Strava is the ``stub_strava`` fixture from conftest.py, so nothing goes over
the network. The workflow decides what to commit and publish from the lines
``sync`` appends to ``$GITHUB_OUTPUT``, so those are checked exactly.
"""

import sys

import pytest
from builders import utc

from melbourne_run import boundaries, main, run_store
from melbourne_run.strava2gpx import Strava2GPXError, StravaAuthError

ROTATED = "rotated-dummy-token"


def run_cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["melbourne-run", *argv])
    return main.main()


def melbourne_run(activity_id: int, start: str) -> dict:
    return {
        "id": activity_id,
        "type": "Run",
        "start_date": start,
        "start_latlng": list(boundaries.HOME_LATLON),
    }


@pytest.fixture
def store(tmp_path):
    """A store holding one run, so sync asks Strava only for newer ones."""
    path = tmp_path / "store.json"
    start = utc(2026, 11, 1, 20)
    run_store.save([run_store.Run(run_store.run_id_for(start), start)], path)
    return path


def outputs(path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_sync_adds_new_runs_and_reports_them(
    monkeypatch, stub_strava, store, tmp_path, capsys
):
    stub_strava.activities = [melbourne_run(101, "2026-11-04T19:30:00Z")]
    stub_strava.streams_by_id = {101: [[-37.82, 144.96], [-37.82, 144.97]]}
    github_output = tmp_path / "github_output"

    status = run_cli(
        monkeypatch,
        "sync",
        "--store",
        str(store),
        "--github-output",
        str(github_output),
    )

    assert status == 0
    assert outputs(github_output) == {"added": "1", "token_rotated": "false"}
    assert [run.id for run in run_store.load(store)][-1] == "run_2026-11-04T19:30:00Z"
    assert "+ run_2026-11-04T19:30:00Z" in capsys.readouterr().out


def test_sync_with_nothing_new_reports_zero_and_leaves_the_store(
    monkeypatch, stub_strava, store, tmp_path
):
    before = store.read_bytes()
    github_output = tmp_path / "github_output"

    status = run_cli(
        monkeypatch,
        "sync",
        "--store",
        str(store),
        "--github-output",
        str(github_output),
    )

    assert status == 0
    assert outputs(github_output) == {"added": "0", "token_rotated": "false"}
    assert store.read_bytes() == before


def test_sync_appends_to_existing_github_output(
    monkeypatch, stub_strava, store, tmp_path
):
    github_output = tmp_path / "github_output"
    github_output.write_text("earlier=step\n")

    run_cli(
        monkeypatch,
        "sync",
        "--store",
        str(store),
        "--github-output",
        str(github_output),
    )

    assert outputs(github_output)["earlier"] == "step"


def test_sync_reports_a_rotated_token_without_revealing_it(
    monkeypatch, stub_strava, store, tmp_path, capsys
):
    stub_strava.rotated_token = ROTATED
    stub_strava.activities = [melbourne_run(101, "2026-11-04T19:30:00Z")]
    stub_strava.streams_by_id = {101: [[-37.82, 144.96], [-37.82, 144.97]]}
    github_output = tmp_path / "github_output"

    status = run_cli(
        monkeypatch,
        "sync",
        "--store",
        str(store),
        "--github-output",
        str(github_output),
    )

    # The runs fetched are kept; the workflow fails the job after publishing.
    assert status == 0
    assert outputs(github_output) == {"added": "1", "token_rotated": "true"}
    assert len(run_store.load(store)) == 2
    captured = capsys.readouterr()
    assert "new refresh token" in captured.err
    assert ROTATED not in captured.out + captured.err
    assert ROTATED not in github_output.read_text()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (StravaAuthError("Strava refused the credentials (HTTP 400)"), "REFRESH_TOKEN"),
        (Strava2GPXError("Failed to refresh access token"), "Could not reach Strava"),
    ],
)
def test_sync_fails_clearly_when_strava_refuses(
    monkeypatch, stub_strava, store, tmp_path, capsys, error, expected
):
    stub_strava.connect_error = error
    before = store.read_bytes()
    github_output = tmp_path / "github_output"

    status = run_cli(
        monkeypatch,
        "sync",
        "--store",
        str(store),
        "--github-output",
        str(github_output),
    )

    assert status == 1
    err = capsys.readouterr().err
    assert expected in err
    if isinstance(error, StravaAuthError):
        assert main.REFRESH_TOKEN_HELP in err
    # No outputs, so a workflow that ran on would commit and publish nothing.
    assert not github_output.exists()
    assert store.read_bytes() == before


def test_sync_names_a_missing_credential(monkeypatch, store, capsys):
    import melbourne_run.config
    import melbourne_run.strava_sync

    # Make the next `from . import strava_sync` re-read the credentials, with
    # one of them unset. monkeypatch restores both modules afterwards.
    monkeypatch.delitem(sys.modules, "melbourne_run.strava_sync")
    monkeypatch.delattr(melbourne_run, "strava_sync")
    monkeypatch.delattr(melbourne_run.config, "REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("REFRESH_TOKEN")

    status = run_cli(monkeypatch, "sync", "--store", str(store))

    assert status == 1
    assert "REFRESH_TOKEN is not set" in capsys.readouterr().err
