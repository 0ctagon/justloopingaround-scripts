"""The studio API: saving, conflicts, history, drafts, Done, overview, local-only access."""

from __future__ import annotations

import datetime as dt
import os
import shutil

import pytest
import yaml
from conftest import TODAY, URL, make_client, song, stream, write
from fastapi.testclient import TestClient

from datafactory import build, config, model
from datafactory.studio import store as store_module
from datafactory.studio.server import create_app
from datafactory.studio.store import Paths, Store

SID = "20250310_sunday-stream-time"


def log_text(paths) -> str:
    """The feed of the test's one studio session."""
    [file] = paths.log.glob("*.txt")
    return file.read_text(encoding="utf-8")


def save(client, sid, body_stream, base):
    return client.put(f"/api/streams/{sid}", json={"base": base, "stream": body_stream})


def test_round_trip_leaves_every_real_file_byte_identical(tmp_path):
    """Load and save each db/ file through the API, on a copy: nothing changes, nothing is kept."""
    if not any(config.DB.glob("*.yaml")):
        pytest.skip("no db/ files on this machine")
    paths = Paths(tmp_path / "db", tmp_path / "backlog.yaml", tmp_path / "thumbnails.yaml", tmp_path / "history",
                  tmp_path / "studio-log")
    shutil.copytree(config.DB, paths.db)
    client = make_client(paths)
    before = {p.name: p.read_bytes() for p in paths.db.glob("*.yaml")}
    for name in sorted(before):
        sid = name.removesuffix(".yaml")
        got = client.get(f"/api/streams/{sid}").json()
        r = save(client, sid, got["stream"], got["hash"])
        assert r.status_code == 200, (sid, r.text)
        assert r.json()["saved"] is False and r.json()["hash"] == got["hash"], sid
    assert {p.name: p.read_bytes() for p in paths.db.glob("*.yaml")} == before
    assert not paths.history.exists() and not paths.log.exists()


def test_an_edit_changes_only_that_field_and_keeps_the_previous_version(client, paths):
    path = write(paths, SID, stream())
    old = path.read_text(encoding="utf-8")
    got = client.get(f"/api/streams/{SID}").json()
    got["stream"]["songs"][0]["comment"]["en"] = "huge bass"
    r = save(client, SID, got["stream"], got["hash"])
    assert r.status_code == 200 and r.json()["saved"] is True
    new = path.read_text(encoding="utf-8")
    assert new == old.replace("en: big bass", "en: huge bass")
    [kept] = list((paths.history / SID).glob("*.yaml"))
    assert kept.read_text(encoding="utf-8") == old
    [line] = log_text(paths).splitlines()
    assert line.endswith(f'  {SID}  song 1 (First groove) comment.en: "big bass" → "huge bass"')


def test_a_file_changed_on_disk_is_not_overwritten(client, paths):
    path = write(paths, SID, stream())
    got = client.get(f"/api/streams/{SID}").json()
    path.write_text(path.read_text(encoding="utf-8").replace("big bass", "edited in VS Code"), encoding="utf-8")
    got["stream"]["title"] = "NEW TITLE"
    r = save(client, SID, got["stream"], got["hash"])
    assert r.status_code == 409
    body = r.json()
    assert body["hash"] != got["hash"]
    assert body["stream"]["songs"][0]["comment"]["en"] == "edited in VS Code"  # the disk version, to reload
    assert "edited in VS Code" in path.read_text(encoding="utf-8")
    # "overwrite": save again on top of the disk version
    r = save(client, SID, got["stream"], body["hash"])
    assert r.status_code == 200
    assert "NEW TITLE" in path.read_text(encoding="utf-8")


def test_a_draft_saves_with_missing_fields(client, paths):
    write(paths, SID, stream(ranked=None, draft=True, songs=[]))
    got = client.get(f"/api/streams/{SID}").json()
    got["stream"]["songs"] = [{"name": "Half done", "start": "12m30s", "rank": "", "genre": {"fr": "trap", "en": ""}}]
    r = save(client, SID, got["stream"], got["hash"])
    assert r.status_code == 200
    body = r.json()
    assert [i for i in body["issues"] if i["level"] == "error"] == []
    assert body["todo"]["songs"] == [["rank", "length", "tempo", "genre.en", "comment"]]
    saved = yaml.safe_load((paths.db / f"{SID}.yaml").read_text(encoding="utf-8"))
    assert saved["songs"] == [{"name": "Half done", "start": "12m30s", "genre": {"fr": "trap"}}]  # empty values dropped
    assert "ranked" not in saved


def test_ranked_is_filled_when_the_first_song_is_complete_then_left_alone(client, paths):
    write(paths, SID, stream(ranked=None, draft=True, songs=[{"name": "x"}]))
    got = client.get(f"/api/streams/{SID}").json()
    got["stream"]["songs"].append(song())
    body = save(client, SID, got["stream"], got["hash"]).json()
    assert body["filled_ranked"] is True and body["stream"]["ranked"] == TODAY.isoformat()
    body["stream"]["ranked"] = "2025-12-31"
    body = save(client, SID, body["stream"], body["hash"]).json()
    assert body["filled_ranked"] is False and body["stream"]["ranked"] == "2025-12-31"
    assert "ranked: 2025-12-31\n" in (paths.db / f"{SID}.yaml").read_text(encoding="utf-8")


def test_done_refuses_an_incomplete_stream(client, paths):
    path = write(paths, SID, stream(ranked=None, draft=True, songs=[song(comment=None)]))
    before = path.read_bytes()
    h = client.get(f"/api/streams/{SID}").json()["hash"]
    r = client.post(f"/api/streams/{SID}/done", json={"base": h})
    assert r.status_code == 422
    assert {i["field"] for i in r.json()["issues"]} == {"ranked", "comment"}
    assert path.read_bytes() == before


def test_done_publishes_a_complete_stream(client, paths):
    write(paths, SID, stream(draft=True))
    h = client.get(f"/api/streams/{SID}").json()["hash"]
    r = client.post(f"/api/streams/{SID}/done", json={"base": h})
    assert r.status_code == 200
    assert "draft" not in yaml.safe_load((paths.db / f"{SID}.yaml").read_text(encoding="utf-8"))
    assert client.post(f"/api/streams/{SID}/done", json={"base": h}).status_code == 409  # stale hash


def test_overview(client, paths):
    write(paths, SID, stream())
    write(paths, "20250311_music-time", stream(title="MUSIC TIME", date=dt.date(2025, 3, 11),
                                                urls=["https://youtu.be/BBBBBBBBBBB"], public=True))
    write(paths, "20250312_draft", stream(title="DRAFT", ranked=None, draft=True,
                                         urls=["https://youtu.be/CCCCCCCCCCC"], songs=[{"name": "x", "start": "soon"}]))
    (paths.db / "20250313_broken.yaml").write_text("title: [unclosed\n", encoding="utf-8")
    paths.backlog.write_text(yaml.safe_dump([
        {"title": "DONE", "urls": ["https://www.youtube.com/watch?v=BBBBBBBBBBB"]},
        {"title": "IN PROGRESS", "urls": ["https://www.youtube.com/watch?v=CCCCCCCCCCC"]},
        {"title": "TO DO", "urls": ["https://www.youtube.com/watch?v=DDDDDDDDDDD"]},
        {"title": "NEVER", "urls": ["https://www.youtube.com/watch?v=EEEEEEEEEEE"], "skip": "short"},
    ]), encoding="utf-8")
    o = client.get("/api/overview").json()
    assert o["counts"] == {"streams": 2, "songs": 2, "music": 2 * 580, "drafts": 1, "errors": 1, "broken": 1}
    assert [e["title"] for e in o["backlog"]] == ["TO DO"]
    assert [(e["title"], e["index"]) for e in o["skipped"]] == [("NEVER", 3)]
    assert o["estimate"] == {"streams": 1, "songs": 1.0, "seconds": 580.0}
    [d] = o["drafts"]
    assert (d["id"], d["songs"], d["complete"], d["errors"]) == ("20250312_draft", 1, 0, 1)  # the invalid start
    assert {r["id"] for r in o["ranked"]} == {SID, "20250311_music-time"}
    assert o["broken"][0]["id"] == "20250313_broken"
    assert client.get("/api/streams/20250313_broken").status_code == 422


def test_unknown_streams(client, paths):
    assert client.get("/api/streams/20990101_nothing").status_code == 404
    assert client.get("/api/streams/not-an-id").status_code == 404
    assert save(client, "20990101_nothing", {"title": "NOTHING"}, None).status_code == 404


def test_history_keeps_the_last_copies(client, paths, monkeypatch):
    monkeypatch.setattr(store_module, "HISTORY_KEEP", 3)
    monkeypatch.setattr(store_module, "HISTORY_EVERY", dt.timedelta(0))  # a copy at each save
    write(paths, SID, stream())
    got = client.get(f"/api/streams/{SID}").json()
    s, h = got["stream"], got["hash"]
    for i in range(5):
        s["title"] = f"TITLE {i}"
        h = save(client, SID, s, h).json()["hash"]
    kept = sorted((paths.history / SID).glob("*.yaml"))
    assert len(kept) == 3
    assert "title: TITLE 3\n" in kept[-1].read_text(encoding="utf-8")


def test_only_local_pages_are_answered(client, paths):
    write(paths, SID, stream())
    assert client.get("/api/overview", headers={"host": "evil.example"}).status_code == 403
    got = client.get(f"/api/streams/{SID}").json()
    r = client.put(f"/api/streams/{SID}", json={"base": got["hash"], "stream": got["stream"]},
                   headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.put(f"/api/streams/{SID}", json={"base": got["hash"], "stream": got["stream"]},
                   headers={"origin": "http://localhost:8765"})
    assert r.status_code == 200


def test_empty_links_are_dropped(client, paths):
    write(paths, SID, stream(draft=True))
    got = client.get(f"/api/streams/{SID}").json()
    got["stream"]["songs"][0]["links"] = [{"url": "", "text": {"fr": "", "en": ""}}]
    r = save(client, SID, got["stream"], got["hash"])
    assert r.status_code == 200 and r.json()["saved"] is False  # nothing to write: the file is unchanged


def test_constants_give_the_form_values_and_the_site_rank_colors(client, paths, tmp_path):
    site = tmp_path / "site"
    (site / "js").mkdir(parents=True)
    (site / "js" / "looper.js").write_text(
        'const x = 1;\nconst rankColors = {\n    "S": ["#FFCC00", "#FF9900"],\n    "A+": ["#F0B2FF", "#D94AFF"],\n};\n',
        encoding="utf-8")
    c = create_app(Store(paths), settings=lambda: {"website": str(site)})
    got = TestClient(c, base_url="http://localhost").get("/api/constants").json()
    assert got["ranks"] == list(model.RANKS) and got["tempos"] == list(model.TEMPOS)
    assert got["colors"] == {"S": "#FF9900", "A+": "#D94AFF"}
    assert client.get("/api/constants").json()["colors"] == {}  # no website clone: no colors


def test_the_stream_page_is_served_for_any_stream_path(client):
    r = client.get(f"/stream/{SID}")
    assert r.status_code == 200 and "stream.js" in r.text


def test_the_feed_logs_conflicts_and_done(client, paths):
    path = write(paths, SID, stream(draft=True, songs=[song(comment=None)]))
    h = client.get(f"/api/streams/{SID}").json()["hash"]
    client.post(f"/api/streams/{SID}/done", json={"base": h})
    mine = client.get(f"/api/streams/{SID}").json()["stream"]
    mine["songs"][0]["comment"] = {"fr": "grosse basse", "en": "big bass"}
    path.write_text(path.read_text(encoding="utf-8").replace("funk", "disco"), encoding="utf-8")
    assert save(client, SID, mine, h).status_code == 409
    h = client.get(f"/api/streams/{SID}").json()["hash"]
    assert save(client, SID, mine, h).status_code == 200  # "keep studio's version"
    h = client.get(f"/api/streams/{SID}").json()["hash"]
    client.post(f"/api/streams/{SID}/done", json={"base": h})
    log = [line.split(f"  {SID}  ")[1] for line in log_text(paths).splitlines()]
    assert log == [
        "Done refused: 1 things to fix first",
        "not saved: the file changed outside studio (the page asks which version to keep)",
        'song 1 (First groove) genre.fr: "disco" → "funk"',
        'song 1 (First groove) genre.en: "disco" → "funk"',
        'song 1 (First groove) comment.fr: (empty) → "grosse basse"',
        'song 1 (First groove) comment.en: (empty) → "big bass"',
        "Done: no longer a draft (on the site after the next build and deploy)",
    ]


def test_history_copies_are_spaced_out(client, paths):
    """Autosave writes every few seconds: copies are kept for the file before studio's first save,
    for a version changed outside studio, and otherwise once every HISTORY_EVERY."""
    path = write(paths, SID, stream())
    s = client.get(f"/api/streams/{SID}").json()["stream"]

    def edit(title):
        s["title"] = title
        assert save(client, SID, s, client.get(f"/api/streams/{SID}").json()["hash"]).status_code == 200

    for i in range(5):
        edit(f"TITLE {i}")
    assert len(list((paths.history / SID).glob("*.yaml"))) == 1  # the file before studio's first save
    path.write_text(path.read_text(encoding="utf-8").replace("big bass", "edited in VS Code"), encoding="utf-8")
    edit("AFTER VS CODE")
    copies = sorted((paths.history / SID).glob("*.yaml"))
    assert len(copies) == 2 and "edited in VS Code" in copies[-1].read_text(encoding="utf-8")
    edit("SOON AFTER")
    assert len(list((paths.history / SID).glob("*.yaml"))) == 2
    old = (dt.datetime.now() - store_module.HISTORY_EVERY).timestamp()
    os.utime(copies[-1], (old, old))
    edit("10 MINUTES LATER")
    assert len(list((paths.history / SID).glob("*.yaml"))) == 3


def test_the_feed_api_gives_this_session_and_new_lines_only(client, paths):
    write(paths, SID, stream())
    first = client.get("/api/feed").json()
    assert first["entries"] == [] and first["sessions"] == [first["current"]] == [first["session"]]
    got = client.get(f"/api/streams/{SID}").json()
    got["stream"]["title"] = "NEW"
    save(client, SID, got["stream"], got["hash"])
    feed = client.get("/api/feed").json()
    assert [(e["stream"], e["change"]) for e in feed["entries"]] == [(SID, 'title: "SUNDAY STREAM TIME" → "NEW"')]
    assert client.get("/api/feed", params={"since": 1}).json()["entries"] == []
    assert client.get("/api/feed", params={"session": "../db"}).status_code == 404
    page = client.get("/changes")
    assert page.status_code == 200 and "/api/feed" in page.text


def test_meta_checks_a_part_url_with_yt_dlp(client, monkeypatch):
    asked = []

    def fake_info(url, tz=None):
        asked.append(url)
        if url.endswith("BBBBBBBBBBB"):
            raise RuntimeError("Private video")
        return {"title": "PART TWO", "date": "2025-03-10", "duration": 5400, "thumbnail": None}

    monkeypatch.setattr(build, "video_info", fake_info)
    got = client.get("/api/meta", params={"url": "https://youtu.be/AAAAAAAAAAA?t=60"}).json()
    assert got == {"platform": "youtube", "id": "AAAAAAAAAAA", "url": URL, "error": None,
                   "info": {"title": "PART TWO", "date": "2025-03-10", "duration": 5400, "thumbnail": None}}
    got = client.get("/api/meta", params={"url": "https://www.youtube.com/live/BBBBBBBBBBB"}).json()
    assert got["url"] == "https://www.youtube.com/watch?v=BBBBBBBBBBB" and got["info"] is None
    assert got["error"] == "Private video"
    r = client.get("/api/meta", params={"url": "https://example.com/watch?v=AAAAAAAAAAA"})
    assert r.status_code == 422
    assert asked == [URL, "https://www.youtube.com/watch?v=BBBBBBBBBBB"]  # yt-dlp only gets canonical video URLs


def test_video_info_reads_what_yt_dlp_gives(monkeypatch):
    monkeypatch.setattr(build, "_ytdlp_info", lambda url: {"title": "T", "upload_date": "20250310", "duration": 5399.6})
    assert build.video_info(URL) == {"title": "T", "date": "2025-03-10", "timezone": None, "duration": 5400,
                                     "thumbnail": None}
    monkeypatch.setattr(build, "_ytdlp_info", lambda url: {})
    assert build.video_info(URL) == {"title": None, "date": None, "timezone": None, "duration": None, "thumbnail": None}


def test_the_date_is_the_day_the_stream_started_in_the_stream_timezone(monkeypatch):
    started = dt.datetime(2025, 3, 10, 1, 30, tzinfo=dt.timezone.utc).timestamp()  # 21:30 the day before in New York
    monkeypatch.setattr(build, "_ytdlp_info", lambda url: {"upload_date": "20250310", "release_timestamp": started})
    tz = config.timezone({"stream_timezone": "America/New_York"})
    assert (build.video_info(URL, tz)["date"], build.video_info(URL, tz)["timezone"]) == ("2025-03-09", "America/New_York")
    assert build.video_info(URL)["date"] == "2025-03-10"  # no time zone set: the upload day
    assert config.timezone({}) is None
    with pytest.raises(ValueError, match="not a time zone"):
        config.timezone({"stream_timezone": "Mars/Olympus"})


def test_start_creates_a_draft_from_its_backlog_entry(client, paths, monkeypatch):
    asked = []

    def fake_info(url, tz=None):
        asked.append(url)
        if url.endswith("BBBBBBBBBBB"):
            raise RuntimeError("Private video")
        return {"title": "Sunday stream time!!", "date": "2025-03-09", "duration": 5400, "thumbnail": None}

    monkeypatch.setattr(build, "video_info", fake_info)
    paths.backlog.write_text("# streams to rank\n" + yaml.safe_dump([
        {"title": "SUNDAY STREAM TIME", "urls": [URL], "public": True},
        {"title": "OTHER", "urls": ["https://www.youtube.com/watch?v=BBBBBBBBBBB"]},
    ], sort_keys=False), encoding="utf-8")
    r = client.post("/api/streams", json={"urls": ["https://youtu.be/AAAAAAAAAAA?t=5"]})
    assert r.status_code == 200 and r.json() == {"id": "20250309_sunday-stream-time"}
    assert asked == [URL]  # the date; the title is the backlog's
    assert (paths.db / "20250309_sunday-stream-time.yaml").read_text(encoding="utf-8") == (
        model.SCHEMA_HEADER + f"title: SUNDAY STREAM TIME\ndate: 2025-03-09\nranked: {TODAY}\nurls:\n  - {URL}\npublic: true\n"
        "draft: true\nsongs: []\n")
    o = client.get("/api/overview").json()
    assert [d["id"] for d in o["drafts"]] == ["20250309_sunday-stream-time"]
    assert [e["title"] for e in o["backlog"]] == ["OTHER"]
    assert "created as a draft: SUNDAY STREAM TIME, 2025-03-09" in log_text(paths)
    # the same video again
    r = client.post("/api/streams", json={"urls": [URL], "title": "X", "date": "2025-01-01"})
    assert r.status_code == 409 and "20250309_sunday-stream-time" in r.json()["detail"]
    # yt-dlp fails: title and date by hand
    r = client.post("/api/streams", json={"urls": ["https://youtu.be/BBBBBBBBBBB"]})
    assert r.status_code == 422 and "Private video" in r.json()["detail"]
    r = client.post("/api/streams", json={"urls": ["https://youtu.be/BBBBBBBBBBB"], "date": "2025-02-30"})
    assert r.status_code == 422 and "not a date" in r.json()["detail"]
    r = client.post("/api/streams", json={"urls": ["https://youtu.be/BBBBBBBBBBB"], "title": " Other  one ",
                                          "date": "2025-02-01", "public": False})
    assert r.json() == {"id": "20250201_other-one"}
    assert asked == [URL, "https://www.youtube.com/watch?v=BBBBBBBBBBB"]  # nothing asked when both are given
    for bad in ([], ["https://example.com/x"], [URL, "https://www.twitch.tv/videos/123"]):
        assert client.post("/api/streams", json={"urls": bad, "title": "T", "date": "2025-01-01"}).status_code == 422


def test_backlog_add_skip_and_unskip(client, paths):
    write(paths, SID, stream())
    paths.backlog.write_text("# streams to rank\n# second comment line\n- title: FIRST\n  urls:\n"
                             "    - https://www.youtube.com/watch?v=BBBBBBBBBBB\n", encoding="utf-8")
    twitch = "https://www.twitch.tv/videos/1000000013"
    r = client.post("/api/backlog", json={"urls": [f"{twitch}?t=1h2m3s"], "title": " LATE  NIGHT ", "public": True})
    assert r.status_code == 200 and r.json() == {"title": "LATE NIGHT", "urls": [twitch], "public": True}
    assert client.post("/api/backlog", json={"urls": [twitch], "title": "AGAIN"}).json()["detail"] == (
        "already in the backlog: LATE NIGHT")
    assert client.post("/api/backlog", json={"urls": [URL], "title": "RANKED"}).json()["detail"] == (
        f"already in db/{SID}.yaml")
    assert client.post("/api/backlog", json={"urls": [twitch.replace("13", "14")], "title": " "}).status_code == 422
    r = client.post("/api/backlog/skip", json={"url": twitch, "skip": True, "reason": " short  stream "})
    assert r.json()["skip"] == "short stream"
    assert paths.backlog.read_text(encoding="utf-8") == (
        "# streams to rank\n# second comment line\n- title: FIRST\n  urls:\n"
        "    - https://www.youtube.com/watch?v=BBBBBBBBBBB\n"
        f"- title: LATE NIGHT\n  urls:\n    - {twitch}\n  public: true\n  skip: short stream\n")
    o = client.get("/api/overview").json()
    assert [e["title"] for e in o["backlog"]] == ["FIRST"] and [e["title"] for e in o["skipped"]] == ["LATE NIGHT"]
    assert client.post("/api/backlog/skip", json={"url": twitch, "skip": True}).json()["skip"] is True
    assert "skip" not in client.post("/api/backlog/skip", json={"url": twitch, "skip": False}).json()
    assert client.post("/api/backlog/skip", json={"url": URL, "skip": True}).status_code == 404
    assert [e["title"] for e in client.get("/api/overview").json()["backlog"]] == ["FIRST", "LATE NIGHT"]
    assert log_text(paths).count("  backlog.yaml  ") == 4
    # a broken backlog.yaml is never written over
    paths.backlog.write_text("- title: [unclosed\n", encoding="utf-8")
    assert client.post("/api/backlog", json={"urls": [twitch.replace("13", "14")], "title": "T"}).status_code == 422
    assert paths.backlog.read_text(encoding="utf-8") == "- title: [unclosed\n"
    assert client.get("/api/overview").json()["backlog_error"].startswith("backlog.yaml")


def test_translations_are_the_en_texts_used_before(client, paths):
    genre = lambda fr, en: {"fr": fr, "en": en}  # noqa: E731
    write(paths, SID, stream(songs=[
        song(genre=genre("inspiré", "inspiring")), song(genre=genre("Inspiré ", "inspired")),
        song(genre=genre("inspiré", "inspiring")), song(genre=genre("inspiré piano", "inspired piano")),
        song(tempo={"fr": "lent puis rapide", "en": "slow into fast"}, tempo_true="slow"),
        song(tempo="medium into fast", tempo_true="medium")]))
    tr = lambda field, fr: client.get("/api/translate", params={"field": field, "fr": fr}).json()["en"]  # noqa: E731
    assert tr("genre", "  INSPIRÉ") == ["inspiring", "inspired"]
    assert tr("genre", "insp") == [] and tr("genre", "") == []
    assert tr("tempo", "lent puis rapide") == ["slow into fast"]
    assert tr("tempo", "medium into fast") == []  # one text for both languages: no translation
    assert client.get("/api/translate", params={"field": "chorus", "fr": "x"}).status_code == 422


def test_only_drafts_are_deleted_and_a_copy_is_kept(client, paths):
    write(paths, SID, stream())
    draft = "20250312_draft"
    path = write(paths, draft, stream(title="DRAFT", ranked=None, draft=True, songs=[]))
    text = path.read_text(encoding="utf-8")
    assert client.delete(f"/api/streams/{SID}").status_code == 409
    assert (paths.db / f"{SID}.yaml").exists()
    r = client.delete(f"/api/streams/{draft}")
    assert r.status_code == 200 and not path.exists()
    [kept] = (paths.history / draft).glob("*.yaml")
    assert kept.read_text(encoding="utf-8") == text
    assert "draft deleted" in log_text(paths)
    assert client.delete(f"/api/streams/{draft}").status_code == 404
    assert client.get("/api/overview").json()["drafts"] == []
