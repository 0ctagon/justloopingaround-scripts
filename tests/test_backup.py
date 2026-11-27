"""datafactory backup: the dated folder, a backup made the same day replaced, the age warning."""

from __future__ import annotations

import datetime as dt

import pytest
from conftest import stream

from datafactory import backup, cli

DAY = dt.date(2026, 1, 15)


@pytest.fixture
def data(project, tmp_path):
    """db/, data/ and backlog.yaml in the fictional datafactory folder; backups go to tmp/backups."""
    project.write("20250310_sunday-stream-time", stream())
    (project.root / "data").mkdir()
    (project.root / "data" / "thumbnails.yaml").write_text("AAAAAAAAAAA: https://img.example/a.jpg\n")
    (project.root / "backlog.yaml").write_text("[]\n")
    project.settings["backup_dir"] = str(tmp_path / "backups")
    return tmp_path / "backups"


def tree(folder) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def test_backup_copies_the_data_into_a_dated_folder(project, data):
    folder, replaced, copied = backup.run(project.settings, DAY)
    assert folder == data / "2026-01-15"
    assert (replaced, copied) == (False, ["db", "data", "backlog.yaml"])
    assert tree(folder) == ["backlog.yaml", "data/thumbnails.yaml", "db/20250310_sunday-stream-time.yaml"]
    assert tree(data) == [f"2026-01-15/{p}" for p in tree(folder)]  # nothing else, no partial copy left


def test_a_backup_made_the_same_day_is_replaced(project, data):
    backup.run(project.settings, DAY)
    (project.root / "db" / "20250310_sunday-stream-time.yaml").rename(project.root / "db" / "20250310_renamed.yaml")
    folder, replaced, _ = backup.run(project.settings, DAY)
    assert replaced
    assert tree(folder / "db") == ["20250310_renamed.yaml"]
    backup.run(project.settings, DAY + dt.timedelta(days=1))
    assert sorted(p.name for p in data.iterdir()) == ["2026-01-15", "2026-01-16"]


def test_what_is_missing_is_left_out(project, data):
    (project.root / "backlog.yaml").unlink()
    assert backup.run(project.settings, DAY)[2] == ["db", "data"]


def test_the_command(project, data, capsys):
    assert cli.main(["backup"]) == 0
    today = dt.date.today().isoformat()
    assert f"✓ copied db, data, backlog.yaml to {data / today}\n" in capsys.readouterr().out
    assert cli.main(["backup"]) == 0
    assert "(replaced the backup made earlier today)" in capsys.readouterr().out

    del project.settings["backup_dir"]
    assert cli.main(["backup"]) == 2
    assert "✗ no backup folder: set backup_dir in config.local.yaml" in capsys.readouterr().err


def test_age_warning(project, data):
    assert backup.age_warning({}, DAY) == "no backup folder set (backup_dir in config.local.yaml)"
    assert backup.age_warning(project.settings, DAY) == "no backup yet: run datafactory backup"
    backup.run(project.settings, DAY)
    (data / "not-a-date").mkdir()  # other folders are not backups
    assert backup.age_warning(project.settings, DAY + dt.timedelta(days=backup.MAX_AGE_DAYS)) is None
    assert (backup.age_warning(project.settings, DAY + dt.timedelta(days=15))
            == "last backup is 15 days old (2026-01-15): run datafactory backup")


def test_check_and_build_remind_of_an_old_backup(project, data, capsys):
    backup.run(project.settings, dt.date.today() - dt.timedelta(days=20))
    assert cli.main(["check"]) == 0
    assert "! last backup is 20 days old (" in capsys.readouterr().out
