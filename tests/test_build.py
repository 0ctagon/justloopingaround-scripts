"""datafactory build: the album JSON, the stats, the changes since the previous db.json, the
thumbnails (yt-dlp is always a fake)."""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest
from conftest import URL, song, stream

from datafactory import build, cli, model

URL2 = "https://www.youtube.com/watch?v=BBBBBBBBBBB"
TWITCH = "https://www.twitch.tv/videos/123456789"
LINK = {"url": "https://example.com/the-loop", "text": {"fr": "la boucle", "en": "the loop"}}
SID = "20250310_sunday-stream-time"


def twitch_stream(**changes) -> dict:
    return stream(**{"title": "TWITCH TIME", "date": dt.date(2025, 4, 1), "urls": [TWITCH], "public": True,
                     "songs": [song(name="Low", rank="S", length="12'00"),
                               song(name="High", rank="C", start="2h00m00s", length="cut", length_true="01'30")],
                     **changes})


def test_album_json():
    record = stream(urls=[URL, URL2], comment={"fr": "en direct", "en": "live"}, songs=[
        song(),
        song(name="Second", part=2, start="5m03s", rank="S - D", rank_true="S", length="cut", length_true="03'00",
             tempo="fast then slow", tempo_true="fast", chorus="la la", links=[LINK]),
    ])
    album = build.album_json(SID, record, {"AAAAAAAAAAA": "https://img.example/a.jpg"})
    first = {"name": "First groove", "url": "https://youtu.be/AAAAAAAAAAA?t=3730", "rank": "B+", "length": "09'40",
             "tempo": "medium", "genre": {"fr": "funk", "en": "funk"},
             "comment": {"fr": "grosse basse", "en": "big bass"}, "choree": "-"}
    assert album == {
        "id": SID, "platform": "youtube", "public": False, "title": "SUNDAY STREAM TIME", "date": "2025-03-10",
        "ranked": "2025-07-12", "comment": {"fr": "en direct", "en": "live"},
        "picture_link": "https://img.example/a.jpg",
        "songs": [first, {**first, "name": "Second", "url": "https://youtu.be/BBBBBBBBBBB?t=303", "rank": "S - D",
                          "rank_true": "S", "length": "cut", "length_true": "03'00", "tempo": "fast then slow",
                          "tempo_true": "fast", "choree": "la la", "links": [LINK]}],
    }
    # the site's key order; *_true and links only when set
    assert list(album["songs"][1]) == ["name", "url", "rank", "rank_true", "length", "length_true", "tempo",
                                       "tempo_true", "genre", "comment", "choree", "links"]
    assert list(album["songs"][0]) == ["name", "url", "rank", "length", "tempo", "genre", "comment", "choree"]

    bare = build.album_json(SID, stream(songs=[song(chorus=None)]), {})
    assert (bare["comment"], bare["picture_link"]) == ("-", None)


def test_stats_false_is_in_the_json_only_when_false():
    left_out = build.album_json(SID, stream(stats=False), {})
    assert left_out["stats"] is False
    assert list(left_out)[:5] == ["id", "platform", "public", "stats", "title"]
    for record in (stream(), stream(stats=True)):
        assert "stats" not in build.album_json(SID, record, {})


@pytest.mark.parametrize("url, start, song_url", [
    (URL, "1h02m10s", "https://youtu.be/AAAAAAAAAAA?t=3730"),
    ("https://youtu.be/AAAAAAAAAAA?t=99", "5m03s", "https://youtu.be/AAAAAAAAAAA?t=303"),
    ("https://www.youtube.com/live/AAAAAAAAAAA", "45", "https://youtu.be/AAAAAAAAAAA?t=45"),
    (TWITCH, "1h02m10s", "https://www.twitch.tv/videos/123456789?t=1h2m10s"),
    (TWITCH + "?t=5m", "0s", "https://www.twitch.tv/videos/123456789?t=0h0m0s"),
])
def test_song_urls_are_canonical_with_t(url, start, song_url):
    album = build.album_json(SID, stream(urls=[url], songs=[song(start=start)]), {})
    assert album["songs"][0]["url"] == song_url
    assert album["platform"] == ("twitch" if "twitch" in url else "youtube")


def test_albums_newest_first_same_day_by_id_drafts_left_out():
    streams = [
        (SID, stream()),
        ("20250501_draft", stream(title="DRAFT", date=dt.date(2025, 5, 1), draft=True)),
        ("20250401_twitch-time", twitch_stream()),
        ("20250310_another-stream", stream(title="ANOTHER STREAM")),
    ]
    assert [a["id"] for a in build.albums(streams, {})] == ["20250401_twitch-time", "20250310_another-stream", SID]


def test_stats():
    albums = build.albums([(SID, stream()), ("20250401_twitch-time", twitch_stream()),
                           ("20250402_public", stream(title="PUBLIC", date=dt.date(2025, 4, 2), public=True))], {})
    backlog = [{"urls": ["https://youtu.be/EEEEEEEEEEE"]},  # left to rank
               {"urls": ["https://youtu.be/FFFFFFFFFFF"], "skip": True},
               {"urls": [URL]}]  # ranked already
    st = build.stats(albums, backlog, [(SID, stream())])
    assert st["streams"] == 3 and st["songs"] == 4
    assert st["kinds"] == {"youtube": 1, "public": 1, "twitch": 1}  # a public Twitch stream counts as Twitch
    assert st["ranks"] == {"S": 1, "A+": 0, "A": 0, "B+": 2, "B": 0, "C+": 0, "C": 1, "D": 0, "I": 0}
    assert st["music"] == 580 + 720 + 90 + 580  # length_true when set
    assert st["longest_stream"] == ("20250401_twitch-time", "TWITCH TIME", 810)
    assert st["longest_song"] == ("Low", "TWITCH TIME", 720)
    assert st["most_songs"] == ("20250401_twitch-time", "TWITCH TIME", 2)
    assert st["backlog"] == (1, 4 / 3, 1970 / 3)
    assert build.stats(build.albums([(SID, stream(songs=[song(rank="S - D", rank_true="A")]))], {}))["ranks"]["A"] == 1


def test_diff():
    old = build.albums([(SID, stream(songs=[song(), song(name="Second"), song(name="Gone"), song(name="Kept")])),
                        ("20250401_twitch-time", twitch_stream())], {})
    # a song gone and a song added at the same place would be a rename
    new = build.albums([(SID, stream(comment={"fr": "en direct", "en": "live"}, songs=[
        song(rank="S"), song(name="Second (renamed)", length="10'00"), song(name="Kept"),
        song(name="Added", start="2h00m00s")])),
        ("20250402_new", stream(title="NEW", date=dt.date(2025, 4, 2)))], {})
    d = build.diff(old, new)
    names = lambda pairs: [(a["id"], s["name"]) for a, s in pairs]  # noqa: E731
    assert [a["id"] for a in d["streams_added"]] == ["20250402_new"]
    assert [a["id"] for a in d["streams_removed"]] == ["20250401_twitch-time"]
    assert names(d["songs_added"]) == [(SID, "Added")]
    assert names(d["songs_removed"]) == [(SID, "Gone")]
    assert [(x["name"], y["name"]) for _, x, y in d["songs_renamed"]] == [("Second", "Second (renamed)")]
    assert [(x["rank"], y["rank"]) for _, x, y in d["ranks"]] == [("B+", "S")]
    assert (d["songs_edited"], d["song_edits"], d["stream_edits"]) == (1, {"length": 1}, {"comment": 1})
    assert not any(build.diff(new, new)[k] for k in ("streams_added", "streams_removed", "songs_added",
                                                     "songs_removed", "songs_renamed", "ranks", "songs_edited"))


# --- through the command -----------------------------------------------------------------


@pytest.fixture
def thumbnails(project) -> None:
    """Every published stream of these tests has its thumbnail in the cache."""
    build.save_thumbnails(project.root / "data" / "thumbnails.yaml", {
        "AAAAAAAAAAA": "https://img.example/a.jpg", "123456789": "https://img.example/t.jpg"})


def test_build_writes_the_json_and_prints_the_stats(project, thumbnails, capsys):
    project.write(SID, stream())
    project.write("20250401_twitch-time", twitch_stream())
    project.write("20250501_draft", stream(title="DRAFT", date=dt.date(2025, 5, 1), draft=True,
                                           urls=["https://youtu.be/DDDDDDDDDDD"]))
    (project.root / "backlog.yaml").write_text(model.dump_yaml([{"urls": ["https://youtu.be/EEEEEEEEEEE"]}]),
                                               encoding="utf-8")
    assert cli.main(["build"]) == 0
    text = (project.root / "out" / "db.json").read_text(encoding="utf-8")
    assert "\n" not in text
    albums = json.loads(text)["albums"]
    assert [a["id"] for a in albums] == ["20250401_twitch-time", SID]
    assert [a["picture_link"] for a in albums] == ["https://img.example/t.jpg", "https://img.example/a.jpg"]

    out = capsys.readouterr().out
    assert "! 1 drafts are not published: 20250501_draft\n" in out
    assert re.search(r"✓ wrote out/db\.json: \d+ KB \(\d+ KB gzipped\)\n", out)
    assert "\n".join([
        "  streams    2  1 YouTube, 0 public, 1 Twitch",
        "  songs      3  S 1  A+ 0  A 0  B+ 1  B 0  C+ 0  C 1  D 0  I 0",
        "  music      23m10s ranked, 11m35s per stream on average",
        "             longest stream: 13m30s, TWITCH TIME",
        "  per song   07'43 on average, 1.5 per stream",
        "             longest song: 12'00, Low (TWITCH TIME)",
        "             most songs: 2, TWITCH TIME",
        "  backlog    1 streams to rank, about 2 songs and 11m35s of music",
    ]) in out
    assert "  first build: nothing to compare with\n" in out


def test_build_prints_the_changes_since_the_previous_build(project, thumbnails, capsys):
    project.write(SID, stream())
    project.write("20250401_twitch-time", twitch_stream())
    assert cli.main(["build"]) == 0
    capsys.readouterr()

    assert cli.main(["build"]) == 0
    assert "  no change\n" in capsys.readouterr().out

    project.write(SID, stream(songs=[song(rank="S"), song(name="New one", start="2h00m00s")]))
    (project.root / "db" / "20250401_twitch-time.yaml").unlink()
    assert cli.main(["build"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"━━ changes since the previous build \(\d{4}-\d\d-\d\d \d\d:\d\d\) ━", out)
    assert "\n".join([
        "  - streams  TWITCH TIME · 2025-04-01",
        "  + songs    New one · SUNDAY STREAM TIME",
        "  ranks      First groove · SUNDAY STREAM TIME  B+ → S",
        "  record     new longest stream: SUNDAY STREAM TIME",
        "  record     new most songs: SUNDAY STREAM TIME",
    ]) in out


def test_long_change_lists_are_cut(project, thumbnails, capsys):
    project.write(SID, stream())
    assert cli.main(["build"]) == 0
    project.write(SID, stream(songs=[song()] + [song(name=f"Song {i}", start=f"{2 + i}h00m00s") for i in range(12)]))
    capsys.readouterr()
    assert cli.main(["build"]) == 0
    out = capsys.readouterr().out
    assert "  + songs    Song 0 · SUNDAY STREAM TIME\n" in out
    assert "             Song 8 · SUNDAY STREAM TIME\n             … 3 more\n" in out
    assert "Song 9 " not in out


class FakeYtDlp:
    """Stands in for yt-dlp's video info: a thumbnail for every URL, except those in ``offline``."""

    def __init__(self, offline: tuple[str, ...] = ()):
        self.asked: list[str] = []
        self.offline = offline

    def __call__(self, url: str) -> dict:
        self.asked.append(url)
        if url in self.offline:
            raise RuntimeError("Unable to download webpage")
        return {"thumbnail": f" https://img.example/{model.parse_video_url(url).id}.jpg\n"}


def test_build_fetches_the_missing_thumbnails_and_keeps_them(project, monkeypatch, capsys):
    fake = FakeYtDlp()
    monkeypatch.setattr(build, "_ytdlp_info", fake)
    cache = project.root / "data" / "thumbnails.yaml"
    build.save_thumbnails(cache, {"AAAAAAAAAAA": "https://img.example/cached.jpg"})
    project.write(SID, stream())
    project.write("20250401_twitch-time", twitch_stream())
    project.write("20250501_draft", stream(title="DRAFT", date=dt.date(2025, 5, 1), draft=True,
                                           urls=["https://youtu.be/DDDDDDDDDDD"]))
    assert cli.main(["build"]) == 0
    assert fake.asked == [TWITCH]  # not the cached one, not the draft
    assert f"✓ thumbnail added: {TWITCH}\n" in capsys.readouterr().out
    assert build.load_thumbnails(cache) == {"AAAAAAAAAAA": "https://img.example/cached.jpg",
                                            "123456789": "https://img.example/123456789.jpg"}
    albums = json.loads((project.root / "out" / "db.json").read_text(encoding="utf-8"))["albums"]
    assert [a["picture_link"] for a in albums] == ["https://img.example/123456789.jpg", "https://img.example/cached.jpg"]

    assert cli.main(["build"]) == 0
    assert fake.asked == [TWITCH]  # cached now


def test_build_stops_when_a_thumbnail_cannot_be_fetched(project, monkeypatch, capsys):
    gone = "https://youtu.be/GGGGGGGGGGG"
    monkeypatch.setattr(build, "_ytdlp_info", FakeYtDlp(offline=(gone,)))
    project.write(SID, stream())
    project.write("20250401_gone", stream(title="GONE", date=dt.date(2025, 4, 1), urls=[gone]))
    assert cli.main(["build"]) == 1
    out = capsys.readouterr().out
    assert f"✗ no thumbnail for {gone}: Unable to download webpage\n" in out
    assert "✗ build stopped: 1 streams have no thumbnail (offline?). Run it again later.\n" in out
    assert not (project.root / "out" / "db.json").exists()
    # the one fetched is kept for the next run
    assert build.load_thumbnails(project.root / "data" / "thumbnails.yaml") == {
        "AAAAAAAAAAA": "https://img.example/AAAAAAAAAAA.jpg"}


def test_a_video_without_thumbnail_is_a_failure(monkeypatch):
    monkeypatch.setattr(build, "_ytdlp_info", lambda url: {"title": "no picture"})
    with pytest.raises(RuntimeError, match="yt-dlp found no thumbnail"):
        build.fetch_thumbnail(URL)
