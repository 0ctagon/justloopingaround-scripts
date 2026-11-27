"""download.py: cut times, one audio file per part, download_skip, playlists, icloud copies, the
timing check. yt-dlp and ffmpeg are always fakes."""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

import pytest
from conftest import URL, song, stream
from mutagen.id3 import ID3

from datafactory import download

URL2 = "https://www.youtube.com/watch?v=BBBBBBBBBBB"


class FakeTools:
    """Stands in for ``subprocess.run``: yt-dlp writes a small audio file or thumbnail, ffmpeg
    an mp3 with an empty tag. Any other command fails the test."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, args, *_, check=False, **__):
        args = [str(a) for a in args]
        if args[1:3] == ["-m", "yt_dlp"]:
            thumbnail = "--write-thumbnail" in args
            out = Path(args[args.index("-o") + 1].replace("%(ext)s", "jpg" if thumbnail else "m4a"))
            out.write_bytes(f"from {args[-1]}".encode())
            self.calls.append(("thumbnail" if thumbnail else "audio", args[-1], out.name))
        elif args[0] == "ffmpeg":
            source, out = Path(args[args.index("-i") + 1]), Path(args[-1])
            assert source.exists()
            start = int(args[args.index("-ss") + 1])
            out.write_bytes(b"")
            ID3().save(out)
            self.calls.append(("cut", source.name, out.name, start, start + int(args[args.index("-t") + 1])))
        else:
            raise AssertionError(f"unexpected command: {args}")
        return subprocess.CompletedProcess(args, 0)

    def of(self, kind: str) -> list[tuple]:
        return [c[1:] for c in self.calls if c[0] == kind]


@pytest.fixture
def tools(monkeypatch) -> FakeTools:
    fake = FakeTools()
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


def two_parts() -> dict:
    """Part 1: a song, a song continued by a ``-`` song; part 2: a ``-`` song that continues nothing."""
    return stream(title="SUNDAY | STREAM. TIME", urls=[URL, URL2], songs=[
        song(name="Groove", start="10s", length="01'00", rank="S"),
        song(name="Bass/line", start="1m40s", length="02'00", rank="B", rank_true="A+"),
        song(name="- Bass reprise", start="2m30s", length="cut", length_true="00'30", rank="A"),
        song(name="- Other", start="5s", length="00'20", part=2, rank="S"),
    ])


def tags(path: Path) -> dict[str, str]:
    return {k: str(v) for k, v in ID3(path).items() if k != "APIC"}


def test_cut_times_and_names():
    s = download.stream_of("20250310_sunday-stream-time", two_parts())
    assert s.name == "250310 SUNDAY  STREAM TIME"  # | and . removed
    assert [(x.label, x.part, x.start, x.end) for x in s.songs] == [
        ("1. Groove", 1, 10, 73),  # start + length + 3 s
        ("2. Bassline", 1, 100, 150),  # ends where the - song starts
        ("3. - Bass reprise", 1, 150, 183),  # length_true; the next song is in another part
        ("4. - Other", 2, 5, 28),
    ]
    assert [x.rank for x in s.songs] == ["S", "A+", "A", "S"]  # rank_true when set
    assert s.songs[3].url == "https://youtu.be/BBBBBBBBBBB?t=5"
    assert [s.part_name(p) for p in (1, 2)] == ["250310 SUNDAY  STREAM TIME part 1", "250310 SUNDAY  STREAM TIME part 2"]


def test_each_part_downloaded_once_and_each_song_cut_from_its_part(tmp_path, tools):
    s = download.stream_of("20250310_sunday-stream-time", two_parts())
    download.download_songs(tmp_path, [s])
    folder = tmp_path / "streams_dl" / s.name
    assert tools.of("audio") == [(URL, f"{s.name} part 1.m4a"), (URL2, f"{s.name} part 2.m4a")]
    assert tools.of("cut") == [
        (f"{s.name} part 1.m4a", "1. Groove.mp3", 10, 73),
        (f"{s.name} part 1.m4a", "2. Bassline.mp3", 100, 150),
        (f"{s.name} part 1.m4a", "3. - Bass reprise.mp3", 150, 183),
        (f"{s.name} part 2.m4a", "4. - Other.mp3", 5, 28),
    ]
    assert tags(folder / "2. Bassline.mp3") == {
        "TIT2": "Bass/line", "TPE1": download.ARTIST, "TALB": "SUNDAY | STREAM. TIME", "TRCK": "2/4",
        "TDRC": "2025-03-10", "TCON": "funk"}

    tools.calls.clear()
    download.download_songs(tmp_path, [s])  # everything is there already
    assert tools.calls == []


def test_one_part_has_no_part_in_its_name(tmp_path, tools):
    s = download.stream_of("20250310_sunday-stream-time", stream())
    download.download_songs(tmp_path, [s])
    assert tools.of("audio") == [(URL, "250310 SUNDAY STREAM TIME.m4a")]
    assert tools.of("cut") == [("250310 SUNDAY STREAM TIME.m4a", "1. First groove.mp3", 3730, 4313)]


def test_skip_and_playlists(tmp_path, tools):
    cut = download.stream_of("20250310_sunday-stream-time", two_parts())
    skipped = download.stream_of("20250401_excerpts", stream(title="EXCERPTS", date=dt.date(2025, 4, 1),
                                                              songs=[song(rank="S")]))
    download.download_songs(tmp_path, [cut, skipped], [["S"], ["S", "A+"]], skip={"20250401_excerpts"})
    assert [c[1] for c in tools.of("audio")] == [f"{cut.name} part 1.m4a", f"{cut.name} part 2.m4a",
                                                  "250401 EXCERPTS.m4a"]
    assert all(c[0].startswith(cut.name) for c in tools.of("cut"))  # nothing cut from the skipped one

    def links(folder: str) -> dict[str, str]:
        return {p.name: str(Path(p.readlink()).relative_to(tmp_path))
                for p in sorted((tmp_path / "mp3_playlists" / folder).iterdir())}

    songs = f"streams_dl/{cut.name}"
    assert links("S") == {"250310 Groove.mp3": f"{songs}/1. Groove.mp3",
                          "250310 - Other.mp3": f"{songs}/4. - Other.mp3"}
    assert links("SAp") == {**links("S"), "250310 Bassline.mp3": f"{songs}/2. Bassline.mp3"}


def test_thumbnails_and_icloud_copies(tmp_path, tools):
    s = download.stream_of("20250310_sunday-stream-time", two_parts())
    download.download_songs(tmp_path, [s])
    download.download_thumbnails(tmp_path, [s])
    assert tools.of("thumbnail") == [(URL, f"{s.name}.jpg")]  # from the first part
    download.copy_thumbnails_to_icloud(tmp_path, [s])
    download.copy_mp3s_to_icloud(tmp_path, [s], ["S", "A+"])
    icloud = tmp_path / "mp3_playlists" / "icloud"
    assert sorted(str(p.relative_to(icloud)) for p in icloud.rglob("*.mp3")) == [
        "A+/250310 Bassline.mp3", "S/250310 - Other.mp3", "S/250310 Groove.mp3"]
    copy = ID3(icloud / "A+" / "250310 Bassline.mp3")
    assert str(copy["TPE1"]) == f"{download.ARTIST}; tier A+"
    assert copy["APIC:Cover"].data == f"from {URL}".encode()  # the thumbnail as cover


def test_timing_bug_stops_before_cutting(tmp_path, tools):
    s = download.stream_of("20250310_sunday-stream-time", stream(songs=[
        song(name="Late", start="5m00s"), song(name="Early", start="1m00s")]))
    with pytest.raises(download.TimingBug, match="2. Early"):
        download.download_songs(tmp_path, [s])
    assert tools.of("cut") == []


def test_a_cut_inside_an_earlier_cut_is_a_warning(tmp_path, tools, capsys):
    s = download.stream_of("20250310_sunday-stream-time", stream(songs=[
        song(name="Long", start="1m00s", length="10'00"), song(name="Short", start="2m00s", length="01'00")]))
    download.download_songs(tmp_path, [s])
    assert "the cut of 2. Short [120 : 183] lies inside the cut of 1. Long [60 : 663]" in capsys.readouterr().out
    assert len(tools.of("cut")) == 2
