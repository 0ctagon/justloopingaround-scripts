"""Project folders and the machine settings of ``config.local.yaml``."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

ROOT = Path(__file__).resolve().parents[2]  # the datafactory folder
DB = ROOT / "db"
DATA = ROOT / "data"
THUMBNAILS = DATA / "thumbnails.yaml"
BACKLOG = ROOT / "backlog.yaml"
OUT = ROOT / "out"
PLOTS = ROOT / "plots"
CONFIG = ROOT / "config.local.yaml"


def load() -> dict[str, Any]:
    """The settings, or {} when the file doesn't exist."""
    if not CONFIG.exists():
        return {}
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}


def path(settings: dict[str, Any], key: str, default: str | None = None) -> Path | None:
    """A folder setting: ``~`` expanded, relative to the datafactory folder."""
    value = settings.get(key, default)
    if not value:
        return None
    return (ROOT / Path(str(value)).expanduser()).resolve()


def rel(p: Path) -> str:
    """A path as short as possible for messages: relative to the datafactory folder when inside it."""
    p = p.resolve()
    if p.is_relative_to(ROOT):
        return str(p.relative_to(ROOT))
    home = Path.home()
    return f"~/{p.relative_to(home)}" if p.is_relative_to(home) else str(p)


def timezone(settings: dict[str, Any]) -> dt.tzinfo | None:
    """The ``stream_timezone`` setting: a stream's date is the day it started there. None when
    unset. ValueError for a name that isn't a time zone."""
    name = settings.get("stream_timezone")
    if not name:
        return None
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"stream_timezone in config.local.yaml: {name!r} is not a time zone") from None
