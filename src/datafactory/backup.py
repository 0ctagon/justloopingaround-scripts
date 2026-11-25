"""``datafactory backup``: a dated copy of the data, outside the repo (SPEC §3.1)."""

from __future__ import annotations

import datetime as dt
import re
import shutil
from pathlib import Path

from datafactory import config

WHAT = ("db", "data", "backlog.yaml")  # relative to the datafactory folder
MAX_AGE_DAYS = 14  # build and check warn past this
_DATED = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def folder(settings: dict) -> Path | None:
    return config.path(settings, "backup_dir")


def last(settings: dict) -> dt.date | None:
    """The date of the newest backup, or None."""
    root = folder(settings)
    if root is None or not root.is_dir():
        return None
    dates = [dt.date.fromisoformat(p.name) for p in root.iterdir() if p.is_dir() and _DATED.match(p.name)]
    return max(dates, default=None)


def age_warning(settings: dict, today: dt.date | None = None) -> str | None:
    """A warning when there is no backup, or the newest is older than MAX_AGE_DAYS."""
    if folder(settings) is None:
        return "no backup folder set (backup_dir in config.local.yaml)"
    newest = last(settings)
    if newest is None:
        return "no backup yet: run datafactory backup"
    days = ((today or dt.date.today()) - newest).days
    if days > MAX_AGE_DAYS:
        return f"last backup is {days} days old ({newest}): run datafactory backup"
    return None


def run(settings: dict, today: dt.date | None = None) -> tuple[Path, bool, list[str]]:
    """Copy the data into ``<backup_dir>/YYYY-MM-DD/``. A backup made earlier the same day is
    replaced. Returns (folder, replaced, what was copied)."""
    root = folder(settings)
    if root is None:
        raise SystemExit("no backup folder: set backup_dir in config.local.yaml")
    day = (today or dt.date.today()).isoformat()
    final, partial = root / day, root / f".{day}.partial"
    root.mkdir(parents=True, exist_ok=True)
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir()
    copied = []
    for name in WHAT:
        src = config.ROOT / name
        if src.is_dir():
            shutil.copytree(src, partial / name)
        elif src.is_file():
            shutil.copy2(src, partial / name)
        else:
            continue
        copied.append(name)
    replaced = final.exists()
    if replaced:
        shutil.rmtree(final)
    partial.rename(final)
    return final, replaced, copied
