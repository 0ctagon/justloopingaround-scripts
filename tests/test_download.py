"""download.py: cut times, one audio file per part, download_skip, playlists, icloud copies, the
timing check, file names too long, failed streams. yt-dlp and ffmpeg are always fakes."""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

import pytest
from conftest import URL, song, stream
from mutagen.id3 import ID3

from datafactory import cli, config, download

URL2 = "https://www.youtube.com/watch?v=BBBBBBBBBBB"
GONE = "https://www.youtube.com/watch?v=GGGGGGGGGGG"  # yt-dlp fails on it
LONG = ("Écoute : fais ce que tu veux, sois qui tu veux être, même à côté ! " * 5)[:300]


class FakeTools:
    """Stands in for ``subprocess.run``: yt-dlp writes a small audio file or thumbnail, ffmpeg
    an mp3 with an empty tag. Any other command fails the test. yt-dlp fails on the URL GONE,
    ffmpeg on an mp3 whose name has ``Broken`` (after writing half of it)."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, args, *_, check=False, **__):
        args = [str(a) for a in args]
        if args[1:3] == ["-m", "yt_dlp"]:
            thumbnail = "--write-thumbnail" in args
            out = Path(args[args.index("-o") + 1].replace("%(ext)s", "jpg" if thumbnail else "m4a"))
            self.calls.append(("thumbnail" if thumbnail else "audio", args[-1], out.name))
            if args[-1] == GONE:
                return self.failed(args, check)
            out.write_bytes(f"from {args[-1]}".encode())
        elif args[0] == "ffmpeg":
            source, out = Path(args[args.index("-i") + 1]), Path(args[-1])
            assert source.exists()
            start = int(args[args.index("-ss") + 1])
            self.calls.append(("cut", source.name, out.name, start, start + int(args[args.index("-t") + 1])))
            out.write_bytes(b"")
            if "Broken" in out.name:
                return self.failed(args, check)
            ID3().save(out)
        else:
            raise AssertionError(f"unexpected command: {args}")
        return subprocess.CompletedProcess(args, 0)

    @staticmethod
    def failed(args, check):
        if check:
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 1)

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
    assert [(x.mp3, x.part, x.start, x.end) for x in s.songs] == [
        ("1. Groove.mp3", 1, 10, 73),  # start + length + 3 s
        ("2. Bassline.mp3", 1, 100, 150),  # ends where the - song starts; no / in file names
        ("3. - Bass reprise.mp3", 1, 150, 183),  # length_true; the next song is in another part
        ("4. - Other.mp3", 2, 5, 28),
    ]
    assert s.songs[1].label == "2. Bass/line"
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
        download.check_timings(s)
    assert download.download_songs(tmp_path, [s]) == [
        f"{s.name}: timing bug: 2. Early [60 : 643], length 580 s, https://youtu.be/AAAAAAAAAAA?t=60"]
    assert tools.of("cut") == []


def test_a_cut_inside_an_earlier_cut_is_a_warning(tmp_path, tools, capsys):
    s = download.stream_of("20250310_sunday-stream-time", stream(songs=[
        song(name="Long", start="1m00s", length="10'00"), song(name="Short", start="2m00s", length="01'00")]))
    download.download_songs(tmp_path, [s])
    assert "the cut of 2. Short [120 : 183] lies inside the cut of 1. Long [60 : 663]" in capsys.readouterr().out
    assert len(tools.of("cut")) == 2


def test_file_names_fit_in_255_bytes():
    assert download.file_name("AC/DC live", ".mp3") == "ACDC live.mp3"
    assert download.file_name("a" + "é" * 150, ".mp3") == "a" + "é" * 123 + "….mp3"  # é is 2 bytes: none cut in half
    assert len(("a" + "é" * 123 + "….mp3").encode()) == 254
    s = download.stream_of("20250310_long", stream(title="LONG " * 60, urls=[URL, URL2]))
    names = [s.part_name(1), s.part_name(2), s.folder]
    assert [n[-8:] for n in names[:2]] == ["… part 1", "… part 2"] and names[2].endswith("…")
    assert all(len(n.encode()) <= 255 - download.YT_DLP_ROOM for n in names)


def test_a_song_name_too_long_for_a_file_name(tmp_path, tools):
    assert len(LONG) == 300
    s = download.stream_of("20250310_sunday-stream-time", stream(songs=[song(name=LONG, rank="S")]))
    download.download_songs(tmp_path, [s], [["S"]])
    mp3 = tmp_path / "streams_dl" / s.folder / s.songs[0].mp3
    assert mp3.name.startswith("1. Écoute") and mp3.name.endswith("….mp3") and len(mp3.name.encode()) <= 255
    assert tags(mp3)["TIT2"] == LONG

    link = tmp_path / "mp3_playlists" / "S" / s.playlist_name(s.songs[0])
    assert link.name.startswith("250310 Écoute") and link.name.endswith("….mp3") and len(link.name.encode()) <= 255
    assert link.resolve() == mp3.resolve()
    download.copy_mp3s_to_icloud(tmp_path, [s], ["S"])
    assert tags(tmp_path / "mp3_playlists" / "icloud" / "S" / link.name)["TIT2"] == LONG

    tools.calls.clear()
    download.download_songs(tmp_path, [s], [["S"]])  # found: not cut again
    assert tools.calls == []


def test_a_failed_stream_is_reported_and_the_next_goes_on(tmp_path, tools, monkeypatch, capsys):
    records = {
        "20250301_gone": stream(title="GONE", date=dt.date(2025, 3, 1), urls=[GONE]),
        "20250302_broken": stream(title="BROKEN", date=dt.date(2025, 3, 2), songs=[
            song(name="Fine", start="10s"), song(name="Broken", start="20m00s"), song(name="Never", start="40m00s")]),
        "20250310_sunday-stream-time": stream(),
    }
    monkeypatch.setattr(cli, "load_valid", lambda what: list(records.items()))
    monkeypatch.setattr(config, "load", lambda: {"downloads": str(tmp_path)})
    assert cli.main(["download", "--all"]) == 1
    assert [c[1] for c in tools.of("cut")] == ["1. Fine.mp3", "2. Broken.mp3", "1. First groove.mp3"]
    assert sorted(p.name for p in (tmp_path / "streams_dl" / "250302 BROKEN").glob("*.mp3")) == ["1. Fine.mp3"]
    out = capsys.readouterr().out
    gone = f"250301 GONE: yt-dlp failed on {GONE} (exit 1)"
    broken = "250302 BROKEN: ffmpeg failed on 2. Broken.mp3 (exit 1)"
    assert f"✗ {gone}" in out and f"✗ {broken}" in out
    assert "✓ 2 songs cut" in out
    assert out.endswith(f"✗ failed, the rest was done:\n  {gone}\n  {broken}\n")
