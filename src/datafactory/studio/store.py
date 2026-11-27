"""Studio's access to the data files: cached reading, saving with conflict detection, history.

Every save names the version (hash) it started from. If the file changed on disk since then
(an edit in VS Code, another tab), the save is refused with ``Conflict`` and nothing is written.

Before a file is replaced, its previous text is kept in the history folder when it is a version
worth keeping: the file as it was before studio's first save of the session, a version written
outside studio, or else at most one copy every HISTORY_EVERY (autosave writes every few
seconds; the feed of changes, feed.py, has each edit in between).
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import itertools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from datafactory import config, model

HISTORY_KEEP = 50  # copies kept per stream
HISTORY_EVERY = dt.timedelta(minutes=10)  # between two copies of versions studio wrote itself
_ID = re.compile(r"^\d{8}(_[a-z0-9-]+)?$")  # what ids.stream_id() makes
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BACKLOG_KEYS = ("title", "urls", "public", "skip")


@dataclass(frozen=True)
class Paths:
    db: Path
    backlog: Path
    thumbnails: Path
    history: Path
    log: Path  # folder of the feed's session files (feed.py)

    @classmethod
    def default(cls) -> Paths:
        return cls(config.DB, config.BACKLOG, config.THUMBNAILS, config.DATA / "studio-history",
                   config.DATA / "studio-log")


class Conflict(Exception):
    """The file is not the version the save started from."""

    def __init__(self, current: str | None):
        super().__init__(current)
        self.current = current  # hash of the file on disk now; None if it doesn't exist


class Broken(Exception):
    """The file is not valid YAML (a hand edit gone wrong)."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


class Store:
    def __init__(self, paths: Paths):
        self.paths = paths
        self._cache: dict[Path, tuple[int, int, str, Any]] = {}  # path -> (mtime_ns, size, hash, stream)
        self._written: dict[str, str] = {}  # stream ID -> hash of the file this studio session last wrote

    # --- streams ---

    def path(self, sid: str) -> Path:
        """The file of a stream ID. KeyError for anything that isn't an ID (no paths from outside)."""
        if not _ID.match(sid):
            raise KeyError(sid)
        return self.paths.db / f"{sid}.yaml"

    def ids(self) -> list[str]:
        return sorted(p.stem for p in self.paths.db.glob("*.yaml"))

    def exists(self, sid: str) -> bool:
        return self.path(sid).is_file()

    def read(self, sid: str) -> tuple[dict, str]:
        """(stream, hash). KeyError if there is no such stream, Broken if it isn't valid YAML.
        The stream is a fresh copy: changing it changes nothing on disk."""
        path = self.path(sid)
        try:
            st = path.stat()
        except FileNotFoundError:
            raise KeyError(sid) from None
        cached = self._cache.get(path)
        if cached and cached[:2] == (st.st_mtime_ns, st.st_size):
            return copy.deepcopy(cached[3]), cached[2]
        data = path.read_bytes()
        try:
            stream = model.parse_stream(data.decode("utf-8"))
        except yaml.YAMLError as e:
            from datafactory import check

            raise Broken(check.yaml_error(e)) from None
        h = digest(data)
        self._cache[path] = (st.st_mtime_ns, st.st_size, h, stream)
        return copy.deepcopy(stream), h

    def current_hash(self, sid: str) -> str | None:
        path = self.path(sid)
        return digest(path.read_bytes()) if path.is_file() else None

    def save(self, sid: str, stream: dict, base: str | None) -> tuple[str, bool]:
        """Write a stream if the file is still the version ``base`` (None: a new file).
        Returns (hash of the file now, whether it was written). Raises Conflict."""
        path = self.path(sid)
        old = path.read_bytes() if path.is_file() else None
        current = digest(old) if old is not None else None
        if current != base:
            raise Conflict(current)
        text = model.dump_stream(stream)
        new = text.encode("utf-8")
        if new == old:
            return current, False
        if old is not None and (self._written.get(sid) != current or self._copy_due(sid)):
            self.keep(sid, old)
        path.parent.mkdir(parents=True, exist_ok=True)
        model.write_atomic(path, text)
        self._written[sid] = digest(new)
        return digest(new), True

    def delete(self, sid: str) -> Path:
        """Remove a stream file, after keeping its text in the history. Returns the copy.
        KeyError if there is no such stream."""
        path = self.path(sid)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise KeyError(sid) from None
        kept = self.keep(sid, data)
        path.unlink()
        self._cache.pop(path, None)
        self._written.pop(sid, None)
        return kept

    # --- history ---

    def keep(self, sid: str, data: bytes) -> Path:
        """Save a previous version of a stream file; only the last HISTORY_KEEP are kept."""
        folder = self.paths.history / sid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{dt.datetime.now():%Y%m%d-%H%M%S-%f}.yaml"
        path.write_bytes(data)
        for old in sorted(folder.glob("*.yaml"))[:-HISTORY_KEEP]:
            old.unlink()
        return path

    def _copy_due(self, sid: str) -> bool:
        """True when the last history copy of a stream is older than HISTORY_EVERY."""
        copies = self.history(sid)
        if not copies:
            return True
        age = dt.datetime.now() - dt.datetime.fromtimestamp(copies[-1].stat().st_mtime)
        return age >= HISTORY_EVERY

    def history(self, sid: str) -> list[Path]:
        folder = self.paths.history / self.path(sid).stem
        return sorted(folder.glob("*.yaml")) if folder.is_dir() else []

    # --- other files ---

    def backlog(self) -> list:
        """The backlog entries. Broken if backlog.yaml isn't valid YAML or not a list."""
        if not self.paths.backlog.is_file():
            return []
        try:
            entries = yaml.safe_load(self.paths.backlog.read_text(encoding="utf-8")) or []
        except yaml.YAMLError as e:
            from datafactory import check

            raise Broken(f"{self.paths.backlog.name}: {check.yaml_error(e)}") from None
        if not isinstance(entries, list):
            raise Broken(f"{self.paths.backlog.name} is not a list of streams")
        return entries

    def save_backlog(self, entries: list) -> None:
        """Write backlog.yaml (atomic), keeping the comment lines at its top; keys in BACKLOG_KEYS
        order."""
        path = self.paths.backlog
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
        head = "".join(itertools.takewhile(lambda line: line.startswith("#"), lines))
        order = {k: i for i, k in enumerate(BACKLOG_KEYS)}  # then unknown keys, as they are
        ordered = [dict(sorted(e.items(), key=lambda kv: order.get(kv[0], len(order)))) if isinstance(e, dict) else e
                   for e in entries]
        path.parent.mkdir(parents=True, exist_ok=True)
        model.write_atomic(path, head + model.dump_yaml(ordered))

    def thumbnails(self) -> dict[str, str]:
        from datafactory import build

        return build.load_thumbnails(self.paths.thumbnails)


# --- JSON <-> stream ------------------------------------------------------------------


def prune(value: Any) -> Any:
    """Drop what a form leaves empty: None and "" values in mappings, then mappings left empty
    (a {fr: "", en: ""} nobody filled in), empty links and empty ``links``. Other list items
    (a new song with nothing in it yet) are kept."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            v = prune(v)
            if k == "links" and isinstance(v, list):
                v = [link for link in v if link != {}]
            if v is None or v == "" or v == {} or (k == "links" and v == []):
                continue
            out[k] = v
        return out
    if isinstance(value, list):
        return [prune(v) for v in value]
    return value


def from_json(data: dict) -> dict:
    """A stream sent by the page, as a record to write: empty fields dropped, dates as dates
    (so the writer doesn't quote them)."""
    stream = prune(data)
    for key in ("date", "ranked"):
        value = stream.get(key)
        if isinstance(value, str) and _ISO_DATE.match(value):
            try:
                stream[key] = dt.date.fromisoformat(value)
            except ValueError:
                pass  # left as text: validation reports it
    return stream
