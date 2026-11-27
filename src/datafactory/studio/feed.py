"""The feed of studio's changes: what each save changed, one line per field.

The lines are printed live in the terminal running ``datafactory studio`` and written to one
log file per session (``data/studio-log/<start time>.txt``), so a change can be traced later;
studio's Changes page reads them back. The file is made at the first change, so a session
without changes leaves none; the last LOG_KEEP sessions are kept.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import threading
from pathlib import Path
from typing import Any

from datafactory import model
from datafactory.term import paint

EMPTY = "(empty)"
LOG_KEEP = 5  # sessions
_SESSION = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")  # a session file's name: its start time


def show(value: Any) -> str:
    return EMPTY if value is None else json.dumps(value, ensure_ascii=False, default=str)


def flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """{path: value} of the leaves: mappings by key, lists by index (``comment.en``, ``urls.1``)."""
    if isinstance(value, dict):
        items = list(value.items())
    elif isinstance(value, list):
        items = list(enumerate(value))
    else:
        return {prefix: value}
    out: dict[str, Any] = {}
    for k, v in items:
        out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    return out


def field_changes(old: Any, new: Any, where: str = "") -> list[str]:
    a, b = flatten(old), flatten(new)
    paths = list(b) + [p for p in a if p not in b]
    return [f"{where}{p}: {show(a.get(p))} → {show(b.get(p))}" for p in paths if show(a.get(p)) != show(b.get(p))]


def _key(song: Any) -> str:
    return json.dumps(song, sort_keys=True, ensure_ascii=False, default=str)


def _label(i: int, song: Any) -> str:
    name = song.get("name") if isinstance(song, dict) else None
    return f"song {i + 1}" + (f" ({name})" if name not in (None, "") else "")


def song_changes(old: list, new: list) -> list[str]:
    """Songs added, deleted, moved (unchanged, at another place) and edited (field by field)."""
    matcher = difflib.SequenceMatcher(None, [_key(s) for s in old], [_key(s) for s in new], autojunk=False)
    pairs: list[tuple[int, int]] = []
    gone: list[int] = []
    came: list[int] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        a, b = list(range(i1, i2)), list(range(j1, j2))
        if tag == "replace":
            n = min(len(a), len(b))
            pairs += zip(a[:n], b[:n])
            a, b = a[n:], b[n:]
        gone += a
        came += b
    lines = []
    for j in list(came):
        i = next((i for i in gone if _key(old[i]) == _key(new[j])), None)
        if i is not None:
            gone.remove(i)
            came.remove(j)
            lines.append(f"{_label(i, old[i])} moved to {j + 1}")
    for i, j in pairs:
        lines += field_changes(old[i], new[j], f"{_label(j, new[j])} ")
    lines += [f"{_label(i, old[i])} deleted" for i in gone]
    for j in came:
        filled = ", ".join(f"{p} {show(v)}" for p, v in flatten(new[j]).items())
        lines.append(f"{_label(j, new[j])} added" + (f": {filled}" if filled else ""))
    return lines


def changes(old: Any, new: dict) -> list[str]:
    """What changed between two versions of a stream (canonical layout, so a default such as
    ``part: 1`` doesn't count). Empty if no value changed."""
    if not isinstance(old, dict):
        return ["the whole file was written (the previous one wasn't a valid stream)"]
    old, new = model.canonical(old), model.canonical(new)
    old_songs, new_songs = (s.pop("songs", None) for s in (old, new))
    return field_changes(old, new) + song_changes(old_songs if isinstance(old_songs, list) else [],
                                                  new_songs if isinstance(new_songs, list) else [])


class Feed:
    """Writes change lines to this session's log file in ``folder``, and prints them too when
    ``echo`` is on."""

    def __init__(self, folder: Path | None, echo: bool = False, start: dt.datetime | None = None):
        start = start or dt.datetime.now()
        self.file = folder / f"{start:%Y-%m-%d_%H%M%S}.txt" if folder else None
        self.echo = echo
        self._lock = threading.Lock()  # saves of two tabs can run at the same time
        self._last = None  # the stream printed last: its name is printed again only on a change

    def write(self, sid: str, lines: list[str]) -> None:
        if not lines:
            return
        now = dt.datetime.now()
        with self._lock:
            if self.file:
                first = not self.file.exists()
                self.file.parent.mkdir(parents=True, exist_ok=True)
                with open(self.file, "a", encoding="utf-8") as f:
                    f.writelines(f"{now:%Y-%m-%d %H:%M:%S}  {sid}  {line}\n" for line in lines)
                if first:
                    for old in sorted(self.file.parent.glob("*.txt"))[:-LOG_KEEP]:
                        old.unlink()
            if self.echo:
                if sid != self._last:
                    print(paint(f"── {sid}", "bold"), flush=True)
                    self._last = sid
                for line in lines:
                    print(f"{paint(f'{now:%H:%M:%S}', 'grey')} {line}", flush=True)

    @property
    def session(self) -> str | None:
        return self.file.stem if self.file else None

    def sessions(self) -> list[str]:
        """The sessions with a log file, newest first; this session is listed even before its
        first change."""
        if not self.file:
            return []
        names = {p.stem for p in self.file.parent.glob("*.txt") if _SESSION.match(p.stem)}
        return sorted(names | {self.file.stem}, reverse=True)

    def entries(self, session: str) -> list[dict]:
        """A session's lines as ``{time, stream, change}``. KeyError for an unknown session."""
        if not self.file or not _SESSION.match(session):
            raise KeyError(session)
        path = self.file.parent / f"{session}.txt"
        with self._lock:  # not half a write
            if not path.is_file():
                if session == self.file.stem:
                    return []
                raise KeyError(session)
            text = path.read_text(encoding="utf-8")
        out = []
        for line in text.splitlines():
            parts = line.split("  ", 2)
            if len(parts) == 3:
                out.append(dict(zip(("time", "stream", "change"), parts)))
        return out
