"""Stream records: parse, validate and write ``db/*.yaml``.

Shared by the CLI (check, build), the migration and studio. A stream is a
plain dict, as loaded from YAML.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

RANKS = ("S", "A+", "A", "B+", "B", "C+", "C", "D", "I")
TEMPOS = ("slow", "medium slow", "medium", "medium fast", "fast")
LANGS = ("fr", "en")
PLATFORMS = ("youtube", "twitch")

STREAM_KEYS = ("title", "date", "ranked", "urls", "public", "stats", "draft", "comment", "songs")
SONG_KEYS = (
    "name", "part", "start", "rank", "rank_true", "length", "length_true",
    "tempo", "tempo_true", "genre", "comment", "chorus", "links",
)
STREAM_REQUIRED = ("title", "date", "ranked", "urls", "songs")
SONG_REQUIRED = ("name", "start", "rank", "length", "tempo", "genre", "comment")
FLOW_KEYS = ("genre", "tempo", "text")  # {fr, en} values written on one line

SCHEMA_HEADER = "# yaml-language-server: $schema=../schema/stream.schema.json\n"


# --- times and lengths -------------------------------------------------------

_HMS = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
_LENGTH = re.compile(r"^(\d{1,3})'([0-5]\d)$")


def parse_time(value: Any) -> int | None:
    """``1h02m10s``, ``5m03s``, ``45s``, ``45`` or the int 45 -> seconds. None if invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    m = _HMS.match(value)
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def format_time(seconds: int) -> str:
    """Seconds -> ``1h02m10s`` / ``5m03s`` (the canonical ``start``)."""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h{m:02}m{s:02}s" if h else f"{m}m{s:02}s"


def parse_length(value: Any) -> int | None:
    """Standard length text ``MM'SS`` (or ``M'SS``) -> seconds. None if not standard."""
    if not isinstance(value, str):
        return None
    m = _LENGTH.match(value)
    return int(m[1]) * 60 + int(m[2]) if m else None


def song_seconds(song: dict) -> int | None:
    """The song length in seconds: ``length_true`` if set, else ``length``."""
    return parse_length(song.get("length_true", song.get("length")))


# --- video URLs --------------------------------------------------------------

_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_TW_HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}


@dataclass(frozen=True)
class Video:
    platform: str  # youtube | twitch
    id: str
    t: int | None = None  # seconds, from the URL's t= parameter


def parse_video_url(url: Any) -> Video | None:
    """Parse a YouTube or Twitch video URL. None if it is not one.

    Shapes: ``youtu.be/<id>``, ``youtube.com/watch?v=<id>``, ``youtube.com/live/<id>``,
    ``twitch.tv/videos/<id>``; ``t=`` as ``123``, ``123s`` or ``1h2m3s``.
    """
    if not isinstance(url, str):
        return None
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        return None
    host = parts.netloc.lower()
    query = urllib.parse.parse_qs(parts.query)
    path = [p for p in parts.path.split("/") if p]
    t = None
    if "t" in query:
        t = parse_time(query["t"][0])
        if t is None:
            return None
    if host == "youtu.be" and len(path) == 1:
        vid, platform = path[0], "youtube"
    elif host in _YT_HOSTS and path == ["watch"] and "v" in query:
        vid, platform = query["v"][0], "youtube"
    elif host in _YT_HOSTS and len(path) == 2 and path[0] in ("live", "shorts", "embed"):
        vid, platform = path[1], "youtube"
    elif host in _TW_HOSTS and len(path) == 2 and path[0] == "videos" and path[1].isdigit():
        vid, platform = path[1], "twitch"
    else:
        return None
    if platform == "youtube" and not _YT_ID.match(vid):
        return None
    return Video(platform, vid, t)


def video_url(platform: str, vid: str) -> str:
    """Canonical URL of a whole video (a stream part)."""
    if platform == "youtube":
        return f"https://www.youtube.com/watch?v={vid}"
    return f"https://www.twitch.tv/videos/{vid}"


def timed_url(platform: str, vid: str, seconds: int) -> str:
    """Canonical URL of a moment in a video (song URLs, links); always has t=."""
    if platform == "youtube":
        return f"https://youtu.be/{vid}?t={seconds}"
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"https://www.twitch.tv/videos/{vid}?t={h}h{m}m{s}s"


def platform_of(stream: dict) -> str | None:
    """The platform shared by all of the stream's urls, or None."""
    platforms = {v.platform for v in map(parse_video_url, stream.get("urls") or []) if v}
    return platforms.pop() if len(platforms) == 1 else None


def kind(platform: str | None, public: bool) -> str:
    """The kind of stream: ``twitch``, else ``public``, else ``youtube``. A public stream on
    Twitch counts as Twitch."""
    if platform == "twitch":
        return "twitch"
    return "public" if public else "youtube"


# --- validation --------------------------------------------------------------


@dataclass
class Problem:
    level: str  # "error" | "warning"
    field: str  # path inside the stream or the song: "ranked", "comment.en", "tempo_true"
    message: str
    value: Any = None
    song: int | None = None  # index in songs; None for a stream field
    suggest: Any = None  # a proposed fix (check --fix offers it), e.g. the trimmed text

    def where(self, stream: dict) -> str:
        if self.song is None:
            return self.field
        songs = stream.get("songs") or []
        name = songs[self.song].get("name") if self.song < len(songs) else None
        return f"song {self.song + 1} ({name}): {self.field}"


def _is_date(value: Any) -> bool:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return True
    if isinstance(value, str):
        try:
            dt.date.fromisoformat(value)
            return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value))
        except ValueError:
            return False
    return False


def _text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _check_tr(value: Any, field: str, add, draft: bool = False) -> None:
    """A translated text: {fr, en}, both non-empty strings (a draft may miss some)."""
    if value is None and draft:
        return
    if not isinstance(value, dict):
        add(field, "must be {fr: …, en: …}", value)
        return
    for key in value:
        if key not in LANGS:
            add(f"{field}.{key}", f"unknown language (expected {', '.join(LANGS)})", value[key])
    for lang in LANGS:
        if lang not in value or value[lang] is None or value[lang] == "":
            if not draft:
                add(f"{field}.{lang}", "missing translation", None)
        elif not _text(value[lang]):
            add(f"{field}.{lang}", "must be text", value[lang])


def validate_stream(stream: dict, overlaps: bool = False) -> list[Problem]:
    """Every problem in one stream record. Drafts may miss fields, never hold wrong values.

    overlaps: also warn about songs that overlap (off by default: the data has some, as entered).
    """
    if not isinstance(stream, dict):
        return [Problem("error", "", "a stream file must hold a mapping (title: …, date: …)", stream)]
    problems: list[Problem] = []
    draft = stream.get("draft") is True

    def add(field, message, value=None, song=None, level="error", suggest=None):
        problems.append(Problem(level, field, message, value, song, suggest))

    for key in stream:
        if key not in STREAM_KEYS:
            add(key, "unknown field", stream[key])
    if not draft:
        for key in STREAM_REQUIRED:
            if stream.get(key) in (None, "", []):
                add(key, "required")

    if "title" in stream and not _text(stream["title"]):
        add("title", "must be text", stream["title"])
    for key in ("date", "ranked"):
        if stream.get(key) is not None and not _is_date(stream[key]):
            add(key, "must be a date YYYY-MM-DD", stream[key])
    for key in ("public", "stats", "draft"):
        if key in stream and not isinstance(stream[key], bool):
            add(key, "must be true or false", stream[key])
    if stream.get("comment") is not None:
        _check_tr(stream["comment"], "comment", add, draft)

    urls = stream.get("urls")
    videos: list[Video | None] = []
    if urls is not None:
        if not isinstance(urls, list):
            add("urls", "must be a list of video URLs", urls)
            urls = []
        for i, url in enumerate(urls):
            video = parse_video_url(url)
            videos.append(video)
            if video is None:
                add(f"urls.{i}", "not a YouTube or Twitch video URL", url)
        if len({v.platform for v in videos if v}) > 1:
            add("urls", "all parts must be on the same platform", urls)

    _spaces(stream, add)
    songs = stream.get("songs")
    if songs is None:
        return problems
    if not isinstance(songs, list):
        add("songs", "must be a list", songs)
        return problems
    n_parts = len(urls or [])
    for i, song in enumerate(songs):
        if not isinstance(song, dict):
            add("", "a song must be a mapping", song, i)
            continue
        _validate_song(song, i, draft, n_parts, add)
    if overlaps:
        _overlaps(songs, add)
    return problems


def _validate_song(song: dict, i: int, draft: bool, n_parts: int, add) -> None:
    def sadd(field, message, value=None, level="error"):
        add(field, message, value, i, level)

    for key in song:
        if key not in SONG_KEYS:
            sadd(key, "unknown field", song[key])
    if not draft:
        for key in SONG_REQUIRED:
            if song.get(key) in (None, ""):
                sadd(key, "required")

    for key in ("name", "chorus"):
        if song.get(key) is not None and not _text(song[key]):
            sadd(key, "must be text (quote it if YAML reads it as a number or true/false)", song[key])
    if "part" in song:
        part = song["part"]
        if isinstance(part, bool) or not isinstance(part, int) or not 1 <= part <= max(n_parts, 1):
            sadd("part", f"must be a part number from 1 to {n_parts}", part)
    if song.get("start") is not None and parse_time(song["start"]) is None:
        sadd("start", "must be a time like 1h02m10s, 5m03s or a number of seconds", song["start"])
    rank = song.get("rank")
    if rank is not None and not _text(rank):
        sadd("rank", "must be text", rank)
    if song.get("rank_true") is not None:
        if song["rank_true"] not in RANKS:
            sadd("rank_true", f"must be one of {' '.join(RANKS)}", song["rank_true"])
    elif _text(rank) and rank not in RANKS and not draft:
        sadd("rank_true", f"required because rank is not one of {' '.join(RANKS)}", rank)

    length = song.get("length")
    if length is not None and not _text(length):
        sadd("length", "must be text", length)
    if song.get("length_true") is not None:
        if parse_length(song["length_true"]) is None:
            sadd("length_true", "must be MM'SS", song["length_true"])
    elif _text(length) and parse_length(length) is None and not draft:
        sadd("length_true", "required because length is not MM'SS", length)

    tempo = song.get("tempo")
    if isinstance(tempo, dict):
        _check_tr(tempo, "tempo", sadd, draft)
    elif tempo is not None and not _text(tempo):
        sadd("tempo", "must be text or {fr, en}", tempo)
    if song.get("tempo_true") is not None:
        if song["tempo_true"] not in TEMPOS:
            sadd("tempo_true", f"must be one of: {', '.join(TEMPOS)}", song["tempo_true"])
    elif tempo is not None and tempo not in TEMPOS and not draft:
        sadd("tempo_true", f"required because tempo is not one of: {', '.join(TEMPOS)}", tempo)

    for key in ("genre", "comment"):
        if song.get(key) is not None:
            _check_tr(song[key], key, sadd, draft)

    links = song.get("links")
    if links is not None:
        if not isinstance(links, list):
            sadd("links", "must be a list of {url, text}", links)
            return
        for j, link in enumerate(links):
            if not isinstance(link, dict):
                sadd(f"links.{j}", "must be {url, text: {fr, en}}", link)
                continue
            for key in link:
                if key not in ("url", "text"):
                    sadd(f"links.{j}.{key}", "unknown field", link[key])
            url = link.get("url")
            if not (isinstance(url, str) and re.match(r"https?://\S+$", url)):
                sadd(f"links.{j}.url", "must be a URL", url)
            _check_tr(link.get("text"), f"links.{j}.text", sadd, draft)


SPACES = "stray spaces (at the start or end, or doubled)"


def tidy(text: str) -> str:
    """The text without stray spaces: trimmed, inner runs of spaces cut to one."""
    return " ".join(text.split())


def _spaces(stream: dict, add) -> None:
    """Warn about text values with stray spaces; the trimmed text is the suggested fix."""

    def look(value, field, song=None):
        if isinstance(value, str) and value.strip() and tidy(value) != value:
            add(field, SPACES, value, song, "warning", tidy(value))
        elif isinstance(value, dict):
            for lang in LANGS:
                look(value.get(lang), f"{field}.{lang}", song)

    look(stream.get("title"), "title")
    look(stream.get("comment"), "comment")
    for i, song in enumerate(stream.get("songs") if isinstance(stream.get("songs"), list) else []):
        if not isinstance(song, dict):
            continue
        for key in ("name", "rank", "length", "tempo", "genre", "comment", "chorus"):
            look(song.get(key), key, i)
        for j, link in enumerate(song.get("links") if isinstance(song.get("links"), list) else []):
            if isinstance(link, dict):
                look(link.get("text"), f"links.{j}.text", i)


# --- completeness (studio) ----------------------------------------------------

SONG_SLOTS = 9  # name, start, rank, length, tempo, genre fr/en, comment fr/en: the base of the % shown


def song_todo(song: Any, n_parts: int = 1) -> list[str]:
    """What a song still needs to be complete: the fields that strict validation (a published
    stream) reports, in form order. Empty when the song is complete."""
    if not isinstance(song, dict):
        return [""]
    out: list[str] = []

    def add(field, message, value=None, song=None, level="error", suggest=None):
        if level == "error" and field not in out:
            out.append(field)

    _validate_song(song, 0, False, n_parts, add)
    order = {k: i for i, k in enumerate(SONG_KEYS)}
    return sorted(out, key=lambda f: order.get(f.split(".")[0], len(order)))


def completeness(stream: dict) -> dict:
    """A stream's progress: the stream fields still missing, what each song misses, how many songs
    are complete, and a percentage (filled song fields, out of SONG_SLOTS per song)."""
    songs = stream.get("songs") if isinstance(stream.get("songs"), list) else []
    urls = stream.get("urls") if isinstance(stream.get("urls"), list) else []
    todo = [song_todo(s, len(urls)) for s in songs]
    # a whole {fr, en} field missing counts for its 2 texts
    filled = sum(SONG_SLOTS - min(sum(2 if f in ("genre", "comment") else 1 for f in t), SONG_SLOTS) for t in todo)
    return {
        "stream": [k for k in STREAM_REQUIRED if stream.get(k) in (None, "", [])],
        "songs": todo,
        "complete": sum(not t for t in todo),
        "percent": 100 * filled // (SONG_SLOTS * len(todo)) if todo else 0,
    }


def fill_ranked(stream: dict, today: dt.date) -> bool:
    """The ``ranked`` default: today's date, once a song is complete and ``ranked`` is empty.
    A date already set is never changed. Returns True when it filled it."""
    if stream.get("ranked") not in (None, ""):
        return False
    songs = stream.get("songs") if isinstance(stream.get("songs"), list) else []
    n_parts = len(stream.get("urls") or []) if isinstance(stream.get("urls"), list) else 0
    if any(isinstance(s, dict) and not song_todo(s, n_parts) for s in songs):
        stream["ranked"] = today
        return True
    return False


OVERLAP_TOLERANCE = 5  # seconds: lengths are rounded to 10 s, so small overlaps are noise


def _overlaps(songs: list, add) -> None:
    """Warn when a song starts before the previous one in the same part has ended."""
    last: dict[int, tuple[int, int | None]] = {}  # part -> (start, end) of the previous song
    for i, song in enumerate(songs):
        if not isinstance(song, dict):
            continue
        part = song.get("part", 1)
        start = parse_time(song.get("start"))
        if start is None:
            continue
        if part in last:
            prev_start, prev_end = last[part]
            if start < prev_start:
                add("start", "starts before the previous song of the same part", song.get("start"), i, "warning")
            elif prev_end is not None and prev_end - start > OVERLAP_TOLERANCE:
                add("start", f"overlaps the previous song by {prev_end - start} s", song.get("start"), i, "warning")
        length = song_seconds(song)
        last[part] = (start, start + length if length is not None else None)


# --- YAML --------------------------------------------------------------------


class _Flow(dict):
    """A mapping written on one line: {fr: …, en: …}."""


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)  # indent list items under their key


_Dumper.add_representer(
    _Flow, lambda d, data: d.represent_mapping("tag:yaml.org,2002:map", data.items(), flow_style=True)
)


def _ordered(record: dict, keys: tuple[str, ...]) -> dict:
    """Known keys in canonical order, then unknown keys (kept so nothing is lost)."""
    out = {k: record[k] for k in keys if k in record}
    out.update({k: v for k, v in record.items() if k not in out})
    return out


def canonical(stream: dict) -> dict:
    """The stream in canonical layout: fixed key order, defaults dropped, {fr, en} on one line."""
    s = dict(stream)
    if s.get("stats") is True:
        del s["stats"]
    if s.get("draft") is False:
        del s["draft"]
    songs = []
    for song in s["songs"] if isinstance(s.get("songs"), list) else []:  # anything else is written as it is
        if not isinstance(song, dict):
            songs.append(song)
            continue
        song = dict(song)
        if song.get("part") == 1:
            del song["part"]
        for key in FLOW_KEYS:
            if isinstance(song.get(key), dict):
                song[key] = _Flow(_ordered(song[key], LANGS))
        if isinstance(song.get("comment"), dict):
            song["comment"] = _ordered(song["comment"], LANGS)
        if isinstance(song.get("links"), list):
            song["links"] = [_canonical_link(link) for link in song["links"]]
        songs.append(_ordered(song, SONG_KEYS))
    if isinstance(s.get("songs"), list):
        s["songs"] = songs
    if isinstance(s.get("comment"), dict):
        s["comment"] = _ordered(s["comment"], LANGS)
    return _ordered(s, STREAM_KEYS)


def _canonical_link(link: Any) -> Any:
    if not isinstance(link, dict):
        return link
    link = _ordered(link, ("url", "text"))
    if isinstance(link.get("text"), dict):
        link["text"] = _Flow(_ordered(link["text"], LANGS))
    return link


def dump_yaml(data: Any) -> str:
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10**6)


def dump_stream(stream: dict) -> str:
    """The text of a stream file: schema header + canonical YAML."""
    return SCHEMA_HEADER + dump_yaml(canonical(stream))


class _Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # libyaml's parser when PyYAML has it
    """safe_load, except that an impossible date (2024-13-29) stays text, so validation reports it."""


def _timestamp(loader, node):
    try:
        return yaml.constructor.SafeConstructor.construct_yaml_timestamp(loader, node)
    except ValueError:
        return loader.construct_scalar(node)


_Loader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp)


def parse_stream(text: str) -> Any:
    return yaml.load(text, Loader=_Loader)  # noqa: S506 (a SafeLoader)


def load_stream(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=_Loader)  # noqa: S506 (a SafeLoader)


def write_atomic(path: Path, text: str) -> None:
    """Write a file through a temporary file and a rename: a crash never leaves half a file."""
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_stream(path: Path, stream: dict) -> str:
    """Write a stream file (canonical layout, atomic). Returns the text written."""
    text = dump_stream(stream)
    write_atomic(path, text)
    return text
