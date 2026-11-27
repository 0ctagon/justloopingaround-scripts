"""Studio's action buttons: the datafactory commands as subprocesses (never the real ones here)."""

from __future__ import annotations

import json
import subprocess
import sys
import time

from conftest import make_client

from datafactory.studio.actions import ACTIONS, cli_command


def finished(client, since: int = 0) -> dict:
    """GET /api/actions once the job has ended."""
    for _ in range(500):
        data = client.get(f"/api/actions?since={since}").json()
        if data["job"] and data["job"]["exit"] is not None:
            return data
        time.sleep(0.01)
    raise AssertionError("the action never ended")


def test_an_action_runs_and_its_output_comes_with_its_colors(client, paths):
    assert client.get("/api/actions").json() == {"job": None, "dist": None, "uploaded": None}
    r = client.post("/api/actions/build")
    assert r.status_code == 200 and r.json()["command"] == "datafactory build"
    job = finished(client)["job"]
    assert job["lines"] == ["\033[32m✓\033[0m ran build"] and job["exit"] == 0 and job["count"] == 1
    assert finished(client, since=1)["job"]["lines"] == []  # only the lines after `since`
    log = next(paths.log.glob("*.txt")).read_text(encoding="utf-8")
    assert "datafactory build  done in" in log


def test_a_failed_action_says_so_and_check_is_not_logged(client, paths):
    client.post("/api/actions/check")
    assert finished(client)["job"]["exit"] == 0
    assert not paths.log.exists()  # check writes nothing: not a change
    client.post("/api/actions/plots")
    assert finished(client)["job"]["exit"] == 3
    log = next(paths.log.glob("*.txt")).read_text(encoding="utf-8")
    assert "datafactory plots  stopped (exit 3)" in log


def test_one_action_at_a_time(paths):
    slow = lambda args: [sys.executable, "-c", "import time; time.sleep(0.6)"]  # noqa: E731
    client = make_client(paths, slow)
    assert client.post("/api/actions/build").status_code == 200
    r = client.post("/api/actions/deploy")
    assert r.status_code == 409 and "build is still running" in r.json()["detail"]
    assert client.post("/api/actions/nothing").status_code == 404
    finished(client)
    assert client.post("/api/actions/deploy").status_code == 200
    finished(client)  # no thread left running: the plot tests fork


def test_the_upload_dialog_knows_when_dist_was_made_and_the_last_upload(client, paths):
    root = paths.db.parent
    (root / "dist").mkdir()
    (root / "out").mkdir()
    (root / "out" / "deployed.json").write_text(json.dumps({"when": "2026-11-20T10:00:00", "files": {}}))
    data = client.get("/api/actions").json()
    assert data["uploaded"] == "2026-11-20T10:00:00" and data["dist"].startswith("20")


def test_the_buttons_run_the_datafactory_commands():
    assert cli_command(ACTIONS["uploaded"])[1:] == ["-m", "datafactory", "deploy", "--uploaded"]
    assert set(ACTIONS) == {"check", "build", "deploy", "uploaded", "backup", "plots"}
    # python -m datafactory is the datafactory command (--help only: nothing runs)
    r = subprocess.run(cli_command(("--help",)), capture_output=True, text=True)
    assert r.returncode == 0 and "studio" in r.stdout and "work" in r.stdout
