"""``datafactory deploy``: dist/, the site as it goes on the server.

dist/ is the website clone (without .git, other dot files and README.md), with
``js/looper.js`` pointed at the DB file, ``out/db.json`` at that path, and the
plots in ``img/stats/``. The upload is manual: deploy lists the files that
differ from what is on the server, and ``deploy --uploaded`` records dist/ as
uploaded, so that the next deploy lists only what changed since.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import runpy
import shutil
from dataclasses import dataclass
from pathlib import Path

from datafactory import config, model

LOOPER = "js/looper.js"
STATS = "img/stats"
DB_URL = 'const dbUrl = "";'  # in js/looper.js, filled in here
UPLOADED = config.OUT / "deployed.json"  # dist/ as recorded by deploy --uploaded


class DeployError(Exception):
    pass


# --- inputs -----------------------------------------------------------------------------


def db_location(settings: dict) -> str:
    """Where the site reads its DB: a path from the site root, set as ``database`` in the
    Python file that ``db_location`` (config.local.yaml) names."""
    file = config.path(settings, "db_location")
    help_ = "db_location in config.local.yaml names a Python file that sets database = <DB file path from the site root>"
    if file is None or not file.is_file():
        raise DeployError(help_)
    value = runpy.run_path(str(file)).get("database")
    if not isinstance(value, str) or not value or value.startswith("/") or ".." in Path(value).parts:
        raise DeployError(f"{config.rel(file)}: no valid database. {help_}")
    return value


def website(settings: dict) -> Path:
    folder = config.path(settings, "website")
    if folder is None or not (folder / LOOPER).is_file():
        raise DeployError("website in config.local.yaml must be the website clone (with js/looper.js)")
    return folder


_RANK_COLORS = re.compile(r"const rankColors = \{(.*?)\};", re.S)
_COLOR_PAIR = re.compile(r'"([^"]+)":\s*\[\s*"(#[0-9A-Fa-f]{6})",\s*"(#[0-9A-Fa-f]{6})"\s*\]')


def rank_colors(settings: dict) -> dict[str, str]:
    """The site's rank colors, used by the terminal, studio and the plots: ``rankColors`` in the
    clone's looper.js, rank -> the main color of its pair (the second), as ``#RRGGBB``."""
    text = (website(settings) / LOOPER).read_text(encoding="utf-8")
    m = _RANK_COLORS.search(text)
    colors = {rank: main for rank, _, main in _COLOR_PAIR.findall(m[1])} if m else {}
    missing = [rank for rank in model.RANKS if rank not in colors]
    if missing:
        raise DeployError(f"rankColors in {LOOPER} of the website clone has no #RRGGBB pair for {', '.join(missing)}")
    return colors


def site_files(root: Path, skip_root: tuple[str, ...] = ("README.md",)) -> list[str]:
    """The files of a copy of the site, as relative POSIX paths, sorted. Dot files and dot
    folders are left out (``.git``, ``.htaccess``: never part of an upload)."""
    out = []
    for parent, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            rel = (Path(parent) / name).relative_to(root).as_posix()
            if rel not in skip_root:
                out.append(rel)
    return sorted(out)


# --- checks -----------------------------------------------------------------------------

_OBJECT = re.compile(r"\{[^{}]*\}")  # an innermost {...}: the entries of hallOfFameCategories, jukeboxSongsList
_STRING = r'"((?:[^"\\]|\\.)*)"'
_ID = re.compile(r"\b(id|albumId)\s*:\s*" + _STRING)
_NAME = re.compile(r"\b(overlayName|name)\s*:\s*" + _STRING)
# the song named in an entry: a hall of fame entry ({id, name, overlayName}) shows `name` and opens
# the stream on the song `overlayName` (no overlayName: the whole stream); a song ({albumId, name}) is `name`
_SONG_FIELD = {"id": "overlayName", "albumId": "name"}


def _js_string(raw: str) -> str:
    return json.loads('"' + raw.replace("\\'", "'") + '"')


def stream_references(root: Path, files: list[str], albums: list[dict]) -> list[str]:
    """Streams and songs named in the site's scripts (hall of fame, the jukebox's first song)
    that the DB doesn't have: one line per problem, ``file:line: what``."""
    songs = {a["id"]: {s["name"] for s in a["songs"]} for a in albums}
    problems = []
    for rel in files:
        if not rel.endswith(".js"):
            continue
        text = (root / rel).read_text(encoding="utf-8")
        for obj in _OBJECT.finditer(text):
            ids = _ID.findall(obj.group())
            if not ids:
                continue
            where = f"{rel}:{text.count(chr(10), 0, obj.start()) + 1}"
            key, sid = ids[0][0], _js_string(ids[0][1])
            if sid not in songs:
                problems.append(f"{where}: no stream {sid}")
                continue
            name = dict(_NAME.findall(obj.group())).get(_SONG_FIELD[key])
            if name is not None and _js_string(name) not in songs[sid]:
                problems.append(f"{where}: no song {_js_string(name)!r} in {sid}")
    return problems


# --- dist/ ------------------------------------------------------------------------------


def fill_db_url(looper_js: str, location: str) -> str:
    n = looper_js.count(DB_URL)
    if n != 1:
        raise DeployError(f"{LOOPER} must contain {DB_URL} exactly once (found {n})")
    encoded = base64.b64encode(location.encode("utf-8")).decode("ascii")
    return looper_js.replace(DB_URL, f'const dbUrl = "{encoded}", extractDb = atob;')


def assemble(site: Path, files: list[str], dist: Path, location: str, db_json: Path,
             plots: list[Path]) -> None:
    """Write dist/ from scratch (in a temporary folder first, so a failure leaves the old one)."""
    tmp = dist.with_name(dist.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    for rel in files:
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / rel, tmp / rel)
    looper = tmp / LOOPER
    looper.write_text(fill_db_url(looper.read_text(encoding="utf-8"), location), encoding="utf-8")
    target = tmp / location
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db_json, target)
    for png in plots:
        (tmp / STATS).mkdir(parents=True, exist_ok=True)
        shutil.copy2(png, tmp / STATS / png.name)
    if dist.exists():
        shutil.rmtree(dist)
    tmp.rename(dist)


# --- what to upload ---------------------------------------------------------------------


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root: Path, skip_root: tuple[str, ...] = ("README.md",)) -> dict[str, str]:
    """Relative path -> SHA-256 of every file of a copy of the site."""
    return {rel: _digest(root / rel) for rel in site_files(root, skip_root)}


def load_uploaded(path: Path | None = None) -> tuple[dict[str, str], str] | None:
    """The files recorded by the last ``deploy --uploaded`` (in ``path``, default UPLOADED) and
    when, or None."""
    path = path or UPLOADED
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["files"], data["when"]


def record_uploaded(dist: Path, path: Path | None = None) -> int:
    path = path or UPLOADED
    files = snapshot(dist, skip_root=())
    path.parent.mkdir(parents=True, exist_ok=True)
    when = dt.datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps({"when": when, "files": files}, indent=1, sort_keys=True), encoding="utf-8")
    return len(files)


@dataclass
class Changes:
    upload: list[tuple[str, str]]  # (path, "new" | "changed"), in upload order
    gone: list[str]  # on the server, not in dist/
    same: int


def compare(current: dict[str, str], server: dict[str, str] | None, location: str) -> Changes:
    """What to upload: the DB file first (the old site doesn't read it), then the scripts
    (they switch the site to the new DB), then everything else."""
    server = server or {}
    upload = [(p, "new" if p not in server else "changed") for p in current if server.get(p) != current[p]]
    upload.sort(key=lambda x: (x[0] != location, not x[0].startswith("js/"), x[0]))
    gone = sorted(p for p in server if p not in current)
    return Changes(upload, gone, sum(server.get(p) == h for p, h in current.items()))
