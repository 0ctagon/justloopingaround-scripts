"""The feed of changes: one readable line per changed field."""

from __future__ import annotations

import datetime as dt

import pytest
from conftest import song, stream

from datafactory.studio.feed import LOG_KEEP, Feed, changes


def test_field_edits():
    old = stream(ranked=None, draft=True)
    new = stream(ranked=dt.date(2026, 1, 15), draft=True, title="NEW", songs=[song(rank="S - D", rank_true="D", part=1)])
    assert changes(old, new) == [
        'title: "SUNDAY STREAM TIME" → "NEW"',
        'ranked: (empty) → "2026-01-15"',
        'song 1 (First groove) rank: "B+" → "S - D"',
        'song 1 (First groove) rank_true: (empty) → "D"',
    ]  # part 1 is the default: not a change


def test_songs_added_deleted_moved():
    a, b, c = song(name="A"), song(name="B"), song(name="C")
    assert changes(stream(songs=[a, b, c]), stream(songs=[a, c])) == ["song 2 (B) deleted"]
    assert changes(stream(songs=[a, b]), stream(songs=[a, {}, b])) == ["song 2 added"]
    assert changes(stream(songs=[a, b]), stream(songs=[a, b, {"name": "D", "start": "5m03s"}])) == [
        'song 3 (D) added: name "D", start "5m03s"']
    assert changes(stream(songs=[a, b, c]), stream(songs=[b, a, c])) == ["song 2 (B) moved to 1"]


def test_no_value_changed():
    assert changes(stream(), stream()) == []
    assert changes(None, stream()) == ["the whole file was written (the previous one wasn't a valid stream)"]


def test_the_last_sessions_with_changes_are_kept(tmp_path):
    for minute in range(LOG_KEEP + 2):
        feed = Feed(tmp_path, start=dt.datetime(2026, 1, 15, 20, minute))  # a new studio session
        if minute < LOG_KEEP + 1:  # the last session changes nothing: no file
            feed.write("20250310_x", [f"change {minute}"])
    assert sorted(p.name for p in tmp_path.glob("*.txt")) == [f"2026-01-15_20{m:02}00.txt" for m in range(1, LOG_KEEP + 1)]
    assert (tmp_path / "2026-01-15_200500.txt").read_text(encoding="utf-8").endswith("  20250310_x  change 5\n")


def test_sessions_are_read_back(tmp_path):
    old = Feed(tmp_path, start=dt.datetime(2026, 1, 14, 20, 0))
    old.write("20250310_x", ['title: "A" → "B  C"'])  # a value with two spaces stays whole
    feed = Feed(tmp_path, start=dt.datetime(2026, 1, 15, 20, 0))
    assert feed.sessions() == ["2026-01-15_200000", "2026-01-14_200000"]  # this one before its first change
    assert feed.entries("2026-01-15_200000") == []
    [e] = feed.entries("2026-01-14_200000")
    assert (e["stream"], e["change"]) == ("20250310_x", 'title: "A" → "B  C"') and e["time"].startswith("20")
    for bad in ("2026-01-13_200000", "../2026-01-14_200000", "x"):
        with pytest.raises(KeyError):
            feed.entries(bad)
