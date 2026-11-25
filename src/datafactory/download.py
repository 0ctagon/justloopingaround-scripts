"""Local song downloads: cut each stream into one mp3 per song, playlists by rank, thumbnails.

Works on the old DataFrame (``legacy_df.frame``), relative to the current folder
(``datafactory download`` moves into the downloads folder first):

- ``streams_dl/<YYMMDD title>/``: the stream audio (one file per part) and the song mp3s
- ``mp3_playlists/<ranks>/``: links to the songs of some ranks
- ``mp3_playlists/icloud/``: copies of the songs of some ranks, with the cover in the tags

Audio and thumbnails come from yt-dlp (YouTube and Twitch); ffmpeg cuts the songs.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from mutagen.id3 import APIC, COMM, ID3, TALB, TCON, TDRC, TIT2, TPE1, TRCK

dl_dir = "streams_dl"
icloud_dir = "mp3_playlists/icloud"
END_MARGIN = 3  # seconds added after a song's length, unless the next song starts with "-"


def yt_dlp(*args):
    """Run the yt-dlp of this environment."""
    subprocess.run([sys.executable, "-m", "yt_dlp", *args], check=True)


def extract_audio_segment(input_file, output_file, start_time, end_time):
    """Cut [start_time, end_time] (seconds) out of an audio file into an mp3.

    ffmpeg reads only that part, so a long stream never has to fit in memory.
    """
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", str(start_time), "-i", str(input_file),
         "-t", str(end_time - start_time), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(output_file)],
        check=True,
    )


def format_stream_title(live_title):
    """The title without the characters that don't go well in file names."""
    for c in ["|", ".", "'", "/", '"']:
        live_title = live_title.replace(c, "")
    return live_title


def get_stream_info(df, info):
    """The value of a stream column (the same on every song row of the stream)."""
    return df[info].iloc[0]


def stream_name(df_stream):
    """``YYMMDD title``: the stream's folder and file names."""
    return f'{get_stream_info(df_stream, "date_str")} {format_stream_title(get_stream_info(df_stream, "live_title"))}'


def song_prefix(df_stream):
    """``YYMMDD``: put before song names in playlists."""
    return get_stream_info(df_stream, "date_str")


def get_date_for_mp3(df_stream):
    return get_stream_info(df_stream, "date_DT").strftime("%Y-%m-%d")


def audio_file(stream_dir, base):
    """The downloaded audio file ``<base>.<ext>`` in stream_dir, or None."""
    for p in sorted(Path(stream_dir).glob(f"{glob_escape(base)}.*")):
        if p.suffix not in (".part", ".ytdl", ".mp3", ".jpg", ".webp", ".png"):
            return p
    return None


def glob_escape(text):
    return "".join(f"[{c}]" if c in "*?[]" else c for c in text)


def download_audio(url, stream_dir, base):
    """Download the audio of one video as ``<stream_dir>/<base>.<ext>``, unless it is already there."""
    found = audio_file(stream_dir, base)
    if found:
        return found
    print(f"Start DL {base}.")
    yt_dlp("-f", "ba/b", "-o", f"{stream_dir}/{base}.%(ext)s", url)
    print(f"{base} DL.")
    return audio_file(stream_dir, base)


def check_timings_bug(timings):
    """True if the last song ends before it starts, or starts before an earlier song."""
    if len(timings) == 1:
        return False
    start_time, end_time = timings[-1]
    if end_time <= start_time:
        return True
    for timing in timings[:-1]:
        if timing[1] > end_time:
            print("\n########## WARNING ##########\n")
        if timing[0] > start_time:
            return True
    return False


def change_mp3_metadata(
    mp3_file,
    title,
    artist,
    album,
    track_number,
    recording_date,
    genre,
    comments=None,
    image_path=None,
):
    """Set the ID3 tags of an mp3 (and its cover, from a jpg)."""
    audio = ID3(mp3_file)
    audio["TIT2"] = TIT2(encoding=3, text=title)
    audio["TPE1"] = TPE1(encoding=3, text=artist)
    audio["TALB"] = TALB(encoding=3, text=album)
    audio["TRCK"] = TRCK(encoding=3, text=track_number)
    audio["TDRC"] = TDRC(encoding=3, text=recording_date)
    audio["TCON"] = TCON(encoding=3, text=genre)
    if comments is not None:
        audio["COMM"] = COMM(encoding=3, lang="eng", desc="", text=comments)
    if image_path is not None:
        with open(image_path, "rb") as album_art:
            audio["APIC"] = APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=album_art.read())
    audio.save()


def playlist_folder(ranks):
    """``["S", "A+"]`` -> ``SAp``."""
    return "".join(r.replace("+", "p") for r in ranks)


def link_into_playlists(song_file, song, df_stream, make_playlist_rank):
    for ranks in make_playlist_rank:
        if song["rank"] not in ranks:
            continue
        folder = f"mp3_playlists/{playlist_folder(ranks)}"
        os.makedirs(folder, exist_ok=True)
        link = f"{folder}/{song_prefix(df_stream)} {song['name'].replace('/', '')}.mp3"
        if not os.path.lexists(link):
            os.symlink(os.path.abspath(song_file), link)
            print(f"Added {link}.")


def download_songs_from_streams(df, stream_ids, make_songs=True, make_playlist_rank=None, skip=()):
    """Download each stream (every part) and cut it into one mp3 per song.

    stream_ids: the streams (htmlID column). skip: streams downloaded but not cut.
    make_playlist_rank: e.g. [["S"], ["S", "A+"]] links the songs of those ranks into playlists.
    """
    for stream_id in stream_ids:
        df_stream = df[df["htmlID"] == stream_id]
        name = stream_name(df_stream)
        stream_dir = f"{dl_dir}/{name}"
        os.makedirs(stream_dir, exist_ok=True)

        parts = df_stream.drop_duplicates("part")[["part", "video_url"]].values.tolist()
        files = {}
        for part, url in parts:
            base = name if len(parts) == 1 else f"{name} part {part}"
            files[part] = download_audio(url, stream_dir, base)

        if not make_songs or stream_id in skip:
            print(f"{name} skipped.\n")
            continue

        print(f"Start downloading songs from {name}.")
        songs = df_stream.to_dict("records")
        timings = {}
        for k_song, song in enumerate(songs, 1):
            song_name = f'{k_song}. {song["name"]}'.replace("/", "")
            song_file = f"{stream_dir}/{song_name}.mp3"
            if not os.path.exists(song_file):
                start_time = song["start"]
                following = [s for s in songs[k_song:] if s["part"] == song["part"]]
                if following and following[0]["name"].startswith("-"):
                    end_time = following[0]["start"]
                else:
                    end_time = start_time + song["length_DT"].seconds + END_MARGIN

                print(f"{song_name} - [{start_time} : {end_time}]")
                part_timings = timings.setdefault(song["part"], [])
                part_timings.append([start_time, end_time])
                if check_timings_bug(part_timings):
                    print(f"Timing bug? Song URL: {song['URL']}\nSong length [s]: {song['length_DT'].seconds}")
                    raise Exception("Timing bug found.")

                extract_audio_segment(files[song["part"]], song_file, start_time, end_time)
                change_mp3_metadata(
                    song_file,
                    song["name"],
                    "Marc Rebillet",
                    song["live_title"],
                    f"{k_song}/{len(songs)}",
                    get_date_for_mp3(df_stream),
                    song["genre"],
                )
                print("  :)")
            if make_playlist_rank:
                link_into_playlists(song_file, song, df_stream, make_playlist_rank)
        print(" ::)\n")
    print("Done.")


def dl_thumbnail(df, stream_ids):
    """Download the thumbnail of each stream (its first part) as ``<stream folder>/<name>.jpg``."""
    for stream_id in stream_ids:
        df_stream = df[df["htmlID"] == stream_id]
        name = stream_name(df_stream)
        stream_dir = f"{dl_dir}/{name}"
        target = f"{stream_dir}/{name}.jpg"
        if os.path.exists(target):
            print(f"{name} thumbnail already downloaded.")
            continue
        os.makedirs(stream_dir, exist_ok=True)
        url = df_stream.sort_values("part")["video_url"].iloc[0]
        print(f"Doing thumbnail {name} {url}")
        yt_dlp("--write-thumbnail", "--skip-download", "--convert-thumbnails", "jpg",
               "-o", f"{stream_dir}/{name}.%(ext)s", url)
        print(f"{name} thumbnail DL.")


def mv_thumbnail_to_icloud(df, stream_ids):
    """Copy the stream thumbnails into the icloud folder."""
    os.makedirs(f"{icloud_dir}/thumbnails", exist_ok=True)
    for stream_id in stream_ids:
        name = stream_name(df[df["htmlID"] == stream_id])
        source = f"{dl_dir}/{name}/{name}.jpg"
        if os.path.exists(source):
            shutil.copy2(source, f"{icloud_dir}/thumbnails/{name}.jpg")
            print(f"{name} thumbnail moved.")
        else:
            print(f"{name} thumbnail not found.")


def mv_mp3_to_icloud(df, stream_ids, ranks):
    """Copy the song mp3s of the given ranks into ``icloud/<rank>/``, with the cover in the tags."""
    for stream_id in stream_ids:
        df_stream = df[df["htmlID"] == stream_id]
        name = stream_name(df_stream)
        stream_dir = f"{dl_dir}/{name}"
        songs = df_stream.to_dict("records")
        for k_song, song in enumerate(songs, 1):
            song_name = f'{k_song}. {song["name"]}'.replace("/", "")
            source = f"{stream_dir}/{song_name}.mp3"
            rank = song["rank"]
            if not os.path.exists(source) or rank not in ranks:
                continue
            os.makedirs(f"{icloud_dir}/{rank}", exist_ok=True)
            target = f"{icloud_dir}/{rank}/{song_prefix(df_stream)} {song['name'].replace('/', '')}.mp3"
            shutil.copy2(source, target)
            cover = f"{icloud_dir}/thumbnails/{name}.jpg"
            change_mp3_metadata(
                target,
                song["name"],
                f"Marc Rebillet; tier {rank}",
                song["live_title"],
                f"{k_song}/{len(songs)}",
                get_date_for_mp3(df_stream),
                song["genre"],
                image_path=cover if os.path.exists(cover) else None,
            )
            print(f"Added {target}.")
