"""Build the website JSON from ``db/*.yaml`` (SPEC §3.4, §3.6).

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
    """One album of the JSON. ``picture_link`` is None when the cache has no thumbnail."""
    videos = [model.parse_video_url(u) for u in stream["urls"]]
    platform = model.platform_of(stream)
    return {
        "id": sid,
        "platform": platform,
        "public": stream.get("public", False),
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
