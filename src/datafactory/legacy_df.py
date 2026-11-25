"""Stream records -> the DataFrame of the old scripts, for ``plots.py`` and ``download.py``.

The old code read one row per song from the xlsm (``utils.get_df_from_xls``). This
rebuilds the columns it uses from ``db/``, so that code runs unchanged:

- ``media``: twitch -> Twitch, public -> Live, else YouTube
- ``rank``: ``rank_true`` when set, else ``rank``
- ``tempo``: the old codes (Slow, Smed, Med, Fmed, Fast) from ``tempo_true``/``tempo``
- ``length_DT``: from ``length_true``/``length``
- ``htmlID``: the stream ID (used to tell streams apart)
- text in French, as the old scripts read the French sheet

Extra columns: ``stats`` (the stream flag), ``part``, ``video`` (video ID of the song's
part), ``video_url``, ``start`` (seconds), ``platform``.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

from datafactory import model

OLD_TEMPO = {"slow": "Slow", "medium slow": "Smed", "medium": "Med", "medium fast": "Fmed", "fast": "Fast"}
_SONG_ID_DROP = "- '().\",&:!?\\/"  # characters the old songID dropped


def song_id(name: str) -> str:
    """The old songID, without the duplicate suffix: name minus punctuation and spaces, 'n' before a digit."""
    out = "".join(c for c in name if c not in _SONG_ID_DROP)
    return "n" + out if out[:1].isdigit() else out


def media(stream: dict) -> str:
    if model.platform_of(stream) == "twitch":
        return "Twitch"
    return "Live" if stream.get("public") else "YouTube"


def _datetime(value) -> dt.datetime:
    d = value if isinstance(value, dt.date) else dt.date.fromisoformat(str(value))
    return dt.datetime(d.year, d.month, d.day)


def _fr(value) -> str:
    return value.get("fr") if isinstance(value, dict) else value


def frame(streams: list[tuple[str, dict]]) -> pd.DataFrame:
    """One row per song of every published stream, newest stream first, songs in order."""
    rows = []
    published = [(sid, s) for sid, s in streams if not s.get("draft")]
    published.sort(key=lambda x: x[0])
    published.sort(key=lambda x: str(x[1]["date"]), reverse=True)
    for sid, s in published:
        platform = model.platform_of(s)
        videos = [model.parse_video_url(u) for u in s["urls"]]
        date, ranked = _datetime(s["date"]), _datetime(s["ranked"])
        comment = _fr(s.get("comment")) or "-"
        for song in s["songs"]:
            part = song.get("part", 1)
            video = videos[part - 1]
            start = model.parse_time(song["start"])
            tempo = song.get("tempo_true", song["tempo"])
            rows.append({
                "songID": song_id(song["name"]),
                "rank": song.get("rank_true", song["rank"]),
                "htmlID": sid,
                "length": song["length"],
                "length_DT": dt.timedelta(seconds=model.song_seconds(song) or 0),
                "media": media(s),
                "date_str": f"{date:%y%m%d}",
                "date_DT": date,
                "date_YM_DT": date.replace(day=1),
                "name": song["name"],
                "tempo": OLD_TEMPO[tempo],
                "comment": _fr(song["comment"]),
                "choral": song.get("chorus", "-"),
                "genre": _fr(song["genre"]),
                "URL": model.timed_url(platform, video.id, start),
                "when_ranked_DT": ranked,
                "when_ranked_YM_DT": ranked.replace(day=1),
                "live_title": s["title"],
                "live_comment": comment,
                "stats": s.get("stats", True),
                "platform": platform,
                "part": part,
                "video": video.id,
                "video_url": model.video_url(platform, video.id),
                "start": start,
            })
    return pd.DataFrame(rows)


def for_plots(df: pd.DataFrame) -> pd.DataFrame:
    """The rows the plots use (old do_plots.py): no cuts, no interludes, no ``stats: false`` streams."""
    out = df[~df["songID"].str.startswith("cut")].query("rank != 'I'")
    out = out[out["stats"]]
    return out.sort_values("date_DT", ascending=False)
