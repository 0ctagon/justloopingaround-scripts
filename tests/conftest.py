"""Shared test data: fictional streams in a temporary folder, and a studio client on top of it."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datafactory import model
from datafactory.studio.server import create_app
from datafactory.studio.store import Paths, Store

TODAY = dt.date(2026, 1, 15)
URL = "https://www.youtube.com/watch?v=AAAAAAAAAAA"


def song(**changes) -> dict:
    """A complete song; a change set to None removes the field."""
    s = {"name": "First groove", "start": "1h02m10s", "rank": "B+", "length": "09'40", "tempo": "medium",
         "genre": {"fr": "funk", "en": "funk"}, "comment": {"fr": "grosse basse", "en": "big bass"}}
    s.update(changes)
    return {k: v for k, v in s.items() if v is not None}


def stream(**changes) -> dict:
    """A complete published stream with one song; a change set to None removes the field."""
    s = {"title": "SUNDAY STREAM TIME", "date": dt.date(2025, 3, 10), "ranked": dt.date(2025, 7, 12),
         "urls": [URL], "public": False, "songs": [song()]}
    s.update(changes)
    return {k: v for k, v in s.items() if v is not None}


SITE_COLORS = {  # fictional rank colors (main color of each pair)
    "S": "#FF0000", "A+": "#00FF00", "A": "#0000FF", "B+": "#FFFF00", "B": "#00FFFF",
    "C+": "#FF00FF", "C": "#800000", "D": "#008000", "I": "#000080",
}


def website(folder: Path, colors: dict[str, str] = SITE_COLORS) -> Path:
    """A fictional website clone: js/looper.js with these rank colors in its rankColors."""
    pairs = "".join(f'    "{rank}": ["#FFFFFF", "{color}"],\n' for rank, color in colors.items())
    (folder / "js").mkdir(parents=True)
    (folder / "js" / "looper.js").write_text(f'const dbUrl = "";\nconst rankColors = {{\n{pairs}}};\n',
                                             encoding="utf-8")
    return folder


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    (tmp_path / "db").mkdir()
    return Paths(tmp_path / "db", tmp_path / "backlog.yaml", tmp_path / "thumbnails.yaml", tmp_path / "history",
                 tmp_path / "studio-log")


def write(paths: Paths, sid: str, record: dict) -> Path:
    path = paths.db / f"{sid}.yaml"
    model.write_stream(path, record)
    return path


def fake_command(args: tuple[str, ...]) -> list[str]:
    """What the action buttons run in tests instead of the real datafactory commands: a script
    that prints its arguments in green, and exits with 3 for "plots"."""
    code = 3 if args == ("plots",) else 0
    return [sys.executable, "-c", f"import sys; print('\\033[32m✓\\033[0m ran', {' '.join(args)!r}); sys.exit({code})"]


def make_app(paths: Paths, command=fake_command):
    return create_app(Store(paths), today=lambda: TODAY, settings=lambda: {}, root=paths.db.parent, command=command)


def make_client(paths: Paths, command=fake_command) -> TestClient:
    return TestClient(make_app(paths, command), base_url="http://localhost")


@pytest.fixture
def client(paths: Paths) -> TestClient:
    return make_client(paths)
