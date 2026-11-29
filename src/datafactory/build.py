"""Build the website JSON from ``db/*.yaml``.

``albums()`` turns stream records into the merged JSON's album list: IDs from
the file names, platform from the URLs, one canonical timed URL per song,
newest first. It is pure (no network, no files written), so the equivalence
check runs exactly the code that ``datafactory build`` uses.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import yaml

from datafactory import model

NONE = "-"  # what the site shows for a missing chorus or stream comment


def load_streams(db_dir: Path) -> list[tuple[str, dict]]:
    """``[(id, stream)]`` for every ``db/*.yaml``; the ID is the file name."""
    return [(p.stem, model.load_stream(p)) for p in sorted(db_dir.glob("*.yaml"))]


def load_thumbnails(path: Path) -> dict[str, str]:
    """The thumbnail cache: video ID -> image URL (empty if the file doesn't exist yet)."""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(k): v for k, v in data.items()}


def _iso(value) -> str:
    return value.isoformat() if isinstance(value, dt.date) else str(value)


def song_json(song: dict, platform: str, videos: list[model.Video]) -> dict:
    """One song of the JSON. ``*_true`` and ``links`` only when set."""
    video = videos[song.get("part", 1) - 1]
    out = {"name": song["name"],
           "url": model.timed_url(platform, video.id, model.parse_time(song["start"])),
           "rank": song["rank"]}
    if "rank_true" in song:
        out["rank_true"] = song["rank_true"]
    out["length"] = song["length"]
    if "length_true" in song:
        out["length_true"] = song["length_true"]
    out["tempo"] = song["tempo"]
    if "tempo_true" in song:
        out["tempo_true"] = song["tempo_true"]
    out["genre"] = song["genre"]
    out["comment"] = song["comment"]
    out["choree"] = song.get("chorus", NONE)
    if song.get("links"):
        out["links"] = song["links"]
    return out


def album_json(sid: str, stream: dict, thumbnails: dict[str, str]) -> dict:
    """One album of the JSON. ``picture_link`` is None when the cache has no thumbnail; ``stats`` only when false."""
    videos = [model.parse_video_url(u) for u in stream["urls"]]
    platform = model.platform_of(stream)
    out = {
        "id": sid,
        "platform": platform,
        "public": stream.get("public", False),
    }
    if stream.get("stats") is False:
        out["stats"] = False
    return out | {
        "title": stream["title"],
        "date": _iso(stream["date"]),
        "ranked": _iso(stream["ranked"]),
        "comment": stream.get("comment", NONE),
        "picture_link": thumbnails.get(videos[0].id),
        "songs": [song_json(s, platform, videos) for s in stream["songs"]],
    }


def albums(streams: list[tuple[str, dict]], thumbnails: dict[str, str]) -> list[dict]:
    """Every published stream (drafts are skipped), newest first; same-day streams by ID."""
    out = [album_json(sid, s, thumbnails) for sid, s in streams if not s.get("draft")]
    out.sort(key=lambda a: a["id"])
    out.sort(key=lambda a: a["date"], reverse=True)  # stable: same-day albums keep the ID order
    return out


# --- datafactory build: thumbnails, file, stats ---------------------------------------


def missing_thumbnails(streams: list[tuple[str, dict]], thumbnails: dict[str, str]) -> list[tuple[str, str]]:
    """``[(video ID, URL)]`` of the published streams' first parts that have no cached thumbnail."""
    out = []
    for _, s in streams:
        if s.get("draft"):
            continue
        video = model.parse_video_url(s["urls"][0])
        if video.id not in thumbnails and (video.id, s["urls"][0]) not in out:
            out.append((video.id, s["urls"][0]))
    return out


def _ytdlp_info(url: str) -> dict:
    """What yt-dlp knows about a video (network, nothing downloaded). Raises RuntimeError."""
    import yt_dlp  # slow to import: only when needed

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noprogress": True, "socket_timeout": 20}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False) or {}
    except yt_dlp.utils.DownloadError as e:
        raise RuntimeError(str(e).removeprefix("ERROR: ")) from None


def fetch_thumbnail(url: str) -> str:
    """The thumbnail URL of a video, asked to yt-dlp (network). Raises RuntimeError."""
    thumb = _ytdlp_info(url).get("thumbnail")
    if not thumb:
        raise RuntimeError("yt-dlp found no thumbnail")
    return thumb.strip()


def video_info(url: str, tz: dt.tzinfo | None = None) -> dict:
    """Title, date (``YYYY-MM-DD``), duration (seconds) and thumbnail of a video, from yt-dlp
    (network); a value yt-dlp doesn't give is None. The date is the day the stream started in
    ``tz`` (``timezone`` says which), else yt-dlp's upload day (``timezone`` None), which can be
    the next day for a stream that ran late. Raises RuntimeError."""
    info = _ytdlp_info(url)
    start = info.get("release_timestamp") or info.get("timestamp")
    day = info.get("upload_date")
    duration = info.get("duration")
    if tz is not None and isinstance(start, (int, float)):
        date, zone = dt.datetime.fromtimestamp(start, tz).date().isoformat(), str(tz)
    else:
        date, zone = (f"{day[:4]}-{day[4:6]}-{day[6:]}" if isinstance(day, str) and len(day) == 8 else None), None
    return {
        "title": info.get("title"),
        "date": date,
        "timezone": zone,
        "duration": round(duration) if isinstance(duration, (int, float)) else None,
        "thumbnail": info.get("thumbnail"),
    }


THUMBNAILS_HEADER = "# Thumbnail cache: video ID of a stream's first part -> image URL. `build` adds missing ones.\n"


def save_thumbnails(path: Path, thumbnails: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(THUMBNAILS_HEADER + model.dump_yaml(dict(sorted(thumbnails.items()))), encoding="utf-8")


def to_json(albums_: list[dict]) -> str:
    """The site's file: one line, UTF-8."""
    import json

    return json.dumps({"albums": albums_}, ensure_ascii=False, separators=(",", ":"))


def rank_of(song: dict) -> str:
    return song.get("rank_true", song["rank"])


def seconds_of(song: dict) -> int:
    return model.song_seconds(song) or 0


def hours(seconds: float) -> str:
    """5025 -> '1h23m'; under an hour: '23m45s'."""
    seconds = round(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h{m:02}m" if h else f"{m}m{s:02}s"


def mmss(seconds: float) -> str:
    m, s = divmod(round(seconds), 60)
    return f"{m:02}'{s:02}"


def backlog_left(backlog: list[dict], streams: list[tuple[str, dict]]) -> list[dict]:
    """Backlog entries not ranked yet (no db/ stream uses one of their videos) and not skipped."""
    used = {v.id for _, s in streams for v in map(model.parse_video_url, s.get("urls") or []) if v}
    out = []
    for entry in backlog or []:
        if not isinstance(entry, dict) or entry.get("skip"):
            continue
        videos = {v.id for v in map(model.parse_video_url, entry.get("urls") or []) if v}
        if not videos & used:
            out.append(entry)
    return out


def stats(albums_: list[dict], backlog: list[dict] | None = None,
          streams: list[tuple[str, dict]] | None = None) -> dict:
    """Numbers about the published data (the old print_simple_stats, derived from the data)."""
    songs = [(a, s) for a in albums_ for s in a["songs"]]
    per_stream = {a["id"]: sum(seconds_of(s) for s in a["songs"]) for a in albums_}
    longest_stream = max(albums_, key=lambda a: per_stream[a["id"]], default=None)
    most_songs = max(albums_, key=lambda a: len(a["songs"]), default=None)
    longest_song = max(songs, key=lambda x: seconds_of(x[1]), default=None)
    kinds = {"youtube": 0, "public": 0, "twitch": 0}
    for a in albums_:
        kinds[model.kind(a["platform"], a["public"])] += 1
    total = sum(per_stream.values())
    n, n_songs = len(albums_), len(songs)
    out = {
        "streams": n, "songs": n_songs, "kinds": kinds,
        "ranks": {r: sum(rank_of(s) == r for _, s in songs) for r in model.RANKS},
        "music": total,
        "per_stream": total / n if n else 0,
        "longest_stream": (longest_stream["id"], longest_stream["title"], per_stream[longest_stream["id"]])
        if longest_stream else None,
        "song_avg": total / n_songs if n_songs else 0,
        "longest_song": (longest_song[1]["name"], longest_song[0]["title"], seconds_of(longest_song[1]))
        if longest_song else None,
        "songs_per_stream": n_songs / n if n else 0,
        "most_songs": (most_songs["id"], most_songs["title"], len(most_songs["songs"])) if most_songs else None,
    }
    if backlog is not None and streams is not None:
        left = len(backlog_left(backlog, streams))
        out["backlog"] = (left, left * out["songs_per_stream"], left * out["per_stream"])
    return out


def _song_keys(album: dict) -> dict[tuple, dict]:
    """Songs keyed by (name, occurrence), so that inserting a song doesn't shift the others."""
    seen: dict[str, int] = {}
    out = {}
    for s in album["songs"]:
        seen[s["name"]] = seen.get(s["name"], 0) + 1
        out[(s["name"], seen[s["name"]])] = s
    return out


def diff(old: list[dict], new: list[dict]) -> dict:
    """What changed between two builds: streams and songs added/removed, rank changes, other edits."""
    o, n = {a["id"]: a for a in old}, {a["id"]: a for a in new}
    out = {"streams_added": [n[i] for i in n if i not in o], "streams_removed": [o[i] for i in o if i not in n],
           "songs_added": [], "songs_removed": [], "songs_renamed": [], "ranks": [], "songs_edited": 0,
           "song_edits": {}, "stream_edits": {}}
    for i in [x["id"] for x in new if x["id"] in o]:  # album order
        a, b = o[i], n[i]
        for k in b.keys() | a.keys():
            if k != "songs" and a.get(k) != b.get(k):
                out["stream_edits"][k] = out["stream_edits"].get(k, 0) + 1
        sa, sb = _song_keys(a), _song_keys(b)
        pairs = [(sa[k], sb[k]) for k in sb.keys() & sa.keys()]
        # a song whose name changed: unmatched on both sides, at the same position
        gone = {id(s) for k, s in sa.items() if k not in sb}
        new_ = {id(s) for k, s in sb.items() if k not in sa}
        for x, y in zip(a["songs"], b["songs"]):
            if id(x) in gone and id(y) in new_:
                gone.discard(id(x))
                new_.discard(id(y))
                out["songs_renamed"].append((b, x, y))
                pairs.append((x, y))
        out["songs_added"] += [(b, s) for s in b["songs"] if id(s) in new_]
        out["songs_removed"] += [(a, s) for s in a["songs"] if id(s) in gone]
        for x, y in pairs:
            if (x["rank"], rank_of(x)) != (y["rank"], rank_of(y)):
                out["ranks"].append((b, x, y))
            edited = [f for f in (y.keys() | x.keys()) - {"rank", "rank_true", "name"} if x.get(f) != y.get(f)]
            out["songs_edited"] += bool(edited)
            for f in edited:
                out["song_edits"][f] = out["song_edits"].get(f, 0) + 1
    return out
