"""Local song downloads: cut each stream into one mp3 per song, playlists by rank, thumbnails.

Everything goes into one downloads folder, passed in:

- ``streams_dl/<YYMMDD title>/``: the stream audio (one file per part) and the song mp3s
- ``mp3_playlists/<ranks>/``: links to the songs of some ranks
- ``mp3_playlists/icloud/``: copies of the songs of some ranks, with the cover in the tags

Audio and thumbnails come from yt-dlp (YouTube and Twitch); ffmpeg cuts the songs.
"""

from __future__ import annotations

import datetime as dt
import glob
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TRCK

from datafactory import model
from datafactory.term import ok, paint, warn

ARTIST = "Marc Rebillet"
END_MARGIN = 3  # seconds added after a song's length, unless the next song continues from it
STREAMS = "streams_dl"
PLAYLISTS = "mp3_playlists"
ICLOUD = "mp3_playlists/icloud"
NOT_AUDIO = (".part", ".ytdl", ".mp3", ".jpg", ".webp", ".png")  # what else a stream folder holds


class TimingBug(Exception):
    """A song's cut ends before it starts, or a song starts before an earlier song of its part."""


@dataclass(frozen=True)
class Song:
    number: int  # in the stream, from 1
    name: str
    rank: str  # rank_true, else rank
    genre: str  # in French
    part: int
    start: int  # seconds into its part
    end: int  # where its cut ends
    seconds: int  # its length
    url: str  # the song's moment in its video

    @property
    def label(self) -> str:
        """``1. Song name``: the mp3's name without its extension."""
        return f"{self.number}. {self.name}".replace("/", "")


@dataclass(frozen=True)
class Stream:
    id: str
    title: str
    day: dt.date
    urls: list[str]  # one video per part
    songs: list[Song]

    @property
    def prefix(self) -> str:
        """``YYMMDD``: put before song names in playlists."""
        return f"{self.day:%y%m%d}"

    @property
    def name(self) -> str:
        """``YYMMDD title``: the stream's folder and file names."""
        title = self.title
        for c in "|.'/\"":
            title = title.replace(c, "")
        return f"{self.prefix} {title}"

    def part_name(self, part: int) -> str:
        """The audio file of a part, without its extension."""
        return self.name if len(self.urls) == 1 else f"{self.name} part {part}"


def continues_previous(song: dict) -> bool:
    """A song whose name starts with ``-`` is a new song that uses the previous song's
    instruments directly, so the previous song's cut ends where it starts."""
    return song["name"].startswith("-")


def stream_of(sid: str, record: dict) -> Stream:
    """The download view of a published stream record."""
    platform = model.platform_of(record)
    videos = [model.parse_video_url(u).id for u in record["urls"]]
    raw = record["songs"]
    songs = []
    for i, s in enumerate(raw):
        part = s.get("part", 1)
        start = model.parse_time(s["start"])
        seconds = model.song_seconds(s) or 0
        nxt = next((t for t in raw[i + 1:] if t.get("part", 1) == part), None)
        end = model.parse_time(nxt["start"]) if nxt and continues_previous(nxt) else start + seconds + END_MARGIN
        genre = s["genre"]
        songs.append(Song(
            number=i + 1, name=s["name"], rank=s.get("rank_true", s["rank"]),
            genre=genre.get("fr") if isinstance(genre, dict) else genre, part=part, start=start, end=end,
            seconds=seconds, url=model.timed_url(platform, videos[part - 1], start)))
    day = record["date"] if isinstance(record["date"], dt.date) else dt.date.fromisoformat(str(record["date"]))
    return Stream(sid, record["title"], day, [model.video_url(platform, v) for v in videos], songs)


def check_timings(stream: Stream) -> list[str]:
    """Raise TimingBug for a cut that can't be right; return a warning for each song whose cut
    lies inside an earlier song's cut (both kept as entered)."""
    notes = []
    for i, song in enumerate(stream.songs):
        earlier = [s for s in stream.songs[:i] if s.part == song.part]
        if song.end <= song.start or any(s.start > song.start for s in earlier):
            raise TimingBug(f"{stream.name}: {song.label} [{song.start} : {song.end}], "
                            f"length {song.seconds} s, {song.url}")
        notes += [f"{stream.name}: the cut of {song.label} [{song.start} : {song.end}] lies inside the cut of "
                  f"{s.label} [{s.start} : {s.end}]" for s in earlier if s.end > song.end]
    return notes


# --- tools ---------------------------------------------------------------------------------


def yt_dlp(*args: str) -> None:
    """Run the yt-dlp of this environment."""
    subprocess.run([sys.executable, "-m", "yt_dlp", *args], check=True)


def cut(source: Path, target: Path, start: int, end: int) -> None:
    """Cut [start, end] (seconds) out of an audio file into an mp3. ffmpeg reads only that
    part, so a long stream never has to fit in memory."""
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", str(start), "-i", str(source),
         "-t", str(end - start), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(target)],
        check=True,
    )


def set_tags(mp3: Path, title: str, artist: str, album: str, track: str, day: dt.date, genre: str,
             cover: Path | None = None) -> None:
    """Set the ID3 tags of an mp3, and its cover from a jpg."""
    audio = ID3(mp3)
    audio["TIT2"] = TIT2(encoding=3, text=title)
    audio["TPE1"] = TPE1(encoding=3, text=artist)
    audio["TALB"] = TALB(encoding=3, text=album)
    audio["TRCK"] = TRCK(encoding=3, text=track)
    audio["TDRC"] = TDRC(encoding=3, text=f"{day:%Y-%m-%d}")
    audio["TCON"] = TCON(encoding=3, text=genre)
    if cover is not None:
        audio["APIC"] = APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover.read_bytes())
    audio.save()


# --- songs ---------------------------------------------------------------------------------


def audio_file(folder: Path, base: str) -> Path | None:
    """The downloaded audio file ``<base>.<ext>`` in folder, or None."""
    for p in sorted(folder.glob(f"{glob.escape(base)}.*")):
        if p.suffix not in NOT_AUDIO:
            return p
    return None


def download_audio(url: str, folder: Path, base: str) -> Path:
    """The audio of one video as ``<folder>/<base>.<ext>``, downloaded unless it is already there."""
    found = audio_file(folder, base)
    if found:
        return found
    print(paint(f"downloading {base}", "grey"))
    yt_dlp("-f", "ba/b", "-o", f"{folder}/{base}.%(ext)s", url)
    found = audio_file(folder, base)
    if found is None:
        raise FileNotFoundError(f"yt-dlp left no audio file {base}.* in {folder}")
    return found


def playlist_folder(ranks: list[str]) -> str:
    """``["S", "A+"]`` -> ``SAp``."""
    return "".join(r.replace("+", "p") for r in ranks)


def link_into_playlists(root: Path, mp3: Path, stream: Stream, song: Song, playlists: list[list[str]]) -> None:
    for ranks in playlists:
        if song.rank not in ranks:
            continue
        folder = root / PLAYLISTS / playlist_folder(ranks)
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / f"{stream.prefix} {song.name.replace('/', '')}.mp3"
        if not os.path.lexists(link):
            link.symlink_to(mp3.absolute())
            print(paint(f"linked {link.relative_to(root)}", "grey"))


def download_songs(root: Path, streams: list[Stream], playlists: list[list[str]] = (), skip=()) -> None:
    """Download each stream (every part) and cut it into one mp3 per song.

    skip: IDs of streams downloaded but not cut. playlists: e.g. ``[["S"], ["S", "A+"]]``
    links the songs of those ranks into ``mp3_playlists/S/`` and ``mp3_playlists/SAp/``."""
    n_songs = 0
    for stream in streams:
        print(paint(stream.name, "bold"))
        folder = root / STREAMS / stream.name
        folder.mkdir(parents=True, exist_ok=True)
        files = {part: download_audio(url, folder, stream.part_name(part))
                 for part, url in enumerate(stream.urls, 1)}
        if stream.id in skip:
            print(paint("download_skip: not cut", "grey"))
            continue
        for note in check_timings(stream):
            print(warn(note))
        for song in stream.songs:
            mp3 = folder / f"{song.label}.mp3"
            if not os.path.exists(mp3):
                print(f"{song.label} - [{song.start} : {song.end}]")
                cut(files[song.part], mp3, song.start, song.end)
                set_tags(mp3, song.name, ARTIST, stream.title, f"{song.number}/{len(stream.songs)}", stream.day,
                         song.genre)
                n_songs += 1
            if playlists:
                link_into_playlists(root, mp3, stream, song, playlists)
    print(ok(f"{n_songs} songs cut"))


# --- thumbnails and icloud copies ----------------------------------------------------------


def download_thumbnails(root: Path, streams: list[Stream]) -> None:
    """The thumbnail of each stream (its first part) as ``<stream folder>/<name>.jpg``."""
    for stream in streams:
        folder = root / STREAMS / stream.name
        if (folder / f"{stream.name}.jpg").exists():
            continue
        folder.mkdir(parents=True, exist_ok=True)
        print(paint(f"thumbnail of {stream.name}", "grey"))
        yt_dlp("--write-thumbnail", "--skip-download", "--convert-thumbnails", "jpg",
               "-o", f"{folder}/{stream.name}.%(ext)s", stream.urls[0])


def copy_thumbnails_to_icloud(root: Path, streams: list[Stream]) -> None:
    """Copy the stream thumbnails into ``icloud/thumbnails/``."""
    target = root / ICLOUD / "thumbnails"
    target.mkdir(parents=True, exist_ok=True)
    for stream in streams:
        source = root / STREAMS / stream.name / f"{stream.name}.jpg"
        if source.exists():
            shutil.copy2(source, target / source.name)
        else:
            print(warn(f"{stream.name}: no thumbnail"))


def copy_mp3s_to_icloud(root: Path, streams: list[Stream], ranks: list[str]) -> None:
    """Copy the song mp3s of the given ranks into ``icloud/<rank>/``, with the cover in the tags."""
    n = 0
    for stream in streams:
        cover = root / ICLOUD / "thumbnails" / f"{stream.name}.jpg"
        for song in stream.songs:
            source = root / STREAMS / stream.name / f"{song.label}.mp3"
            if song.rank not in ranks or not os.path.exists(source):
                continue
            target = root / ICLOUD / song.rank / f"{stream.prefix} {song.name.replace('/', '')}.mp3"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            set_tags(target, song.name, f"{ARTIST}; tier {song.rank}", stream.title,
                     f"{song.number}/{len(stream.songs)}", stream.day, song.genre,
                     cover=cover if cover.exists() else None)
            n += 1
    print(ok(f"{n} songs copied into {ICLOUD}/"))
