"""datafactory work and new: alarm, picker, new drafts (on temporary folders, never db/)."""

from __future__ import annotations

import datetime as dt
import os
import time

import pytest
import yaml
from conftest import URL, make_app, stream, write

from datafactory import build
from datafactory.studio import server, work
from datafactory.studio.store import Store

URL_B = "https://www.youtube.com/watch?v=BBBBBBBBBBB"
URL_C = "https://www.youtube.com/watch?v=CCCCCCCCCCC"


def answers(*replies):
    """A fake prompt: each call returns the next reply (EOFError once they run out)."""
    asked = []
    queue = list(replies)

    def ask(prompt):
        asked.append(prompt)
        if not queue:
            raise EOFError
        return queue.pop(0)

    ask.asked = asked
    return ask


def no_ytdlp(url, tz=None):
    raise AssertionError("yt-dlp must not be asked")


def test_the_alarm_uses_the_first_player_installed(tmp_path):
    mp3 = tmp_path / "alarm.mp3"
    assert work.alarm_command(mp3, lambda name: "/usr/bin/" + name)[:2] == ["ffplay", "-nodisp"]
    assert work.alarm_command(mp3, lambda name: name == "pw-play" or None) == ["pw-play", str(mp3)]
    assert work.alarm_command(mp3, lambda name: None) is None
    message, proc = work.play_alarm(tmp_path / "none.mp3")
    assert "missing" in message and proc is None


def test_the_picker_lists_drafts_first_then_the_backlog_left(paths):
    old = write(paths, "20250301_old-draft", stream(title="OLD DRAFT", ranked=None, draft=True, urls=[URL_B]))
    write(paths, "20250302_new-draft", stream(title="NEW DRAFT", ranked=None, draft=True,
                                             urls=["https://youtu.be/DDDDDDDDDDD"], songs=[]))
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    write(paths, "20250310_sunday-stream-time", stream())
    paths.backlog.write_text(yaml.safe_dump([
        {"title": "RANKED", "urls": [URL]},
        {"title": "STARTED", "urls": [URL_B]},
        {"title": "TO DO", "urls": [URL_C, "https://youtu.be/EEEEEEEEEEE"], "public": True},
        {"title": "NEVER", "urls": ["https://youtu.be/FFFFFFFFFFF"], "skip": True},
    ]), encoding="utf-8")
    drafts, left = work.choices(Store(paths))
    assert [(c.title, c.sid) for c in drafts] == [("NEW DRAFT", "20250302_new-draft"), ("OLD DRAFT", "20250301_old-draft")]
    assert drafts[0].detail == "2025-03-10 · 0 songs · 0% · edited just now"
    assert drafts[1].detail.endswith("100% · edited 2 h ago")
    assert [(c.title, c.detail) for c in left] == [("TO DO", "youtube · 2 parts · public")]
    ask = answers("x", "4", "3")
    assert work.pick(drafts, left, ask).title == "TO DO" and len(ask.asked) == 3
    assert work.pick(drafts, left, answers("")) is None  # Enter: the overview
    assert work.pick(drafts, left, answers()) is None  # no input at all


def test_a_new_draft_shows_the_title_and_date_for_a_check(paths, monkeypatch):
    seen = []

    def fake_info(url, tz=None):
        seen.append(url)
        return {"title": "Sunday stream time!!", "date": "2025-03-09", "timezone": "America/New_York",
                "duration": 5400, "thumbnail": None}

    monkeypatch.setattr(build, "video_info", fake_info)
    paths.backlog.write_text(yaml.safe_dump([{"title": "SUNDAY STREAM TIME", "urls": [URL], "public": True}]),
                             encoding="utf-8")
    store = Store(paths)
    ask = answers("", "2025-02-30", "2025-03-08")  # keep the title; a wrong date is asked again
    details = work.draft_details(store, ["https://youtu.be/AAAAAAAAAAA"], None, None, None, None, ask)
    assert details == {"urls": [URL], "title": "SUNDAY STREAM TIME", "date": "2025-03-08", "public": True}
    assert seen == [URL] and "[SUNDAY STREAM TIME]" in ask.asked[0] and "[2025-03-09]" in ask.asked[1]
    # given on the command line: neither asked nor looked up
    monkeypatch.setattr(build, "video_info", no_ytdlp)
    ask = answers()
    assert work.draft_details(store, [URL_B], "Other", "2025-01-02", False, None, ask)["title"] == "Other"
    assert ask.asked == []
    # created directly (studio isn't running), with its feed line
    app = make_app(paths)
    sid = work.create(store, details, None, app.state.feed)
    assert sid == "20250308_sunday-stream-time"
    text = (paths.db / f"{sid}.yaml").read_text(encoding="utf-8")
    assert "draft: true" in text and "public: true" in text and f"ranked: {dt.date.today()}" in text
    assert "created as a draft: SUNDAY STREAM TIME, 2025-03-08" in next(paths.log.glob("*.txt")).read_text()
    with pytest.raises(FileExistsError, match=sid):
        work.draft_details(store, [URL], None, None, None, None, answers())
    with pytest.raises(ValueError, match="not a YouTube or Twitch"):
        work.draft_details(store, ["https://example.com/v"], "T", "2025-01-01", None, None, None)


def test_work_creates_the_backlog_pick_and_opens_its_page(paths, monkeypatch):
    paths.backlog.write_text(yaml.safe_dump([{"title": "TO DO", "urls": [URL_C]}]), encoding="utf-8")
    monkeypatch.setattr(build, "video_info", lambda url, tz=None: {
        "title": "to do", "date": "2025-04-01", "timezone": None, "duration": None, "thumbnail": None})
    monkeypatch.setattr(server, "port_in_use", lambda port: False)
    monkeypatch.setattr(server, "create_app", lambda echo=False: make_app(paths))
    served, events, ups = [], [], []
    monkeypatch.setattr(work, "play_alarm", lambda: ("alarm", FakeAlarm(events)))
    monkeypatch.setattr(work, "when_up", lambda port, then: ups.append(then))
    monkeypatch.setattr(work, "open_browser", lambda url: events.append(url))

    def run(port, app=None):  # studio answers
        served.append(port)
        events.append("studio up")
        ups.pop()()

    monkeypatch.setattr(server, "run", run)
    assert work.work(8799, mute=False, browser=True, ask=answers("1", "", "")) == 0
    assert (paths.db / "20250401_to-do.yaml").is_file() and served == [8799]
    assert events == ["studio up", "alarm stopped", "http://localhost:8799/stream/20250401_to-do"]
    # Enter: the overview, nothing created
    events.clear()
    assert work.work(8799, mute=True, browser=True, ask=answers("")) == 0
    assert events == ["studio up", "http://localhost:8799/"]
    # the alarm also stops when work ends without starting studio (here: Ctrl+C at the number)
    events.clear()

    def interrupted(prompt):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        work.work(8799, mute=False, browser=True, ask=interrupted)
    assert events == ["alarm stopped"]


class FakeAlarm:
    """The alarm player's process: playing until terminate(), which is noted in ``events``."""

    def __init__(self, events):
        self.events, self.code = events, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15
        self.events.append("alarm stopped")
