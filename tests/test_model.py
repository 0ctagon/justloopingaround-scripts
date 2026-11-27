"""model.py: atomic write, completeness, the ``ranked`` default."""

from __future__ import annotations

import datetime as dt

from conftest import TODAY, song, stream

from datafactory import model


def test_write_stream_is_atomic_and_returns_the_text(tmp_path):
    path = tmp_path / "20250310_sunday-stream-time.yaml"
    text = model.write_stream(path, stream())
    assert path.read_text(encoding="utf-8") == text
    text2 = model.write_stream(path, stream(title="OTHER"))
    assert path.read_text(encoding="utf-8") == text2 != text
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # no temporary file left


def test_complete_song_has_nothing_to_do():
    assert model.song_todo(song()) == []


def test_song_todo_lists_missing_fields_in_form_order():
    assert model.song_todo({"name": "x"}) == ["start", "rank", "length", "tempo", "genre", "comment"]
    assert model.song_todo(song(genre={"fr": "funk"})) == ["genre.en"]
    assert model.song_todo(song(tempo="medium into fast")) == ["tempo_true"]
    assert model.song_todo(song(tempo="medium into fast", tempo_true="medium")) == []
    assert model.song_todo(song(rank="S - D")) == ["rank_true"]
    assert model.song_todo(song(length="cut")) == ["length_true"]
    assert model.song_todo(song(part=2), n_parts=1) == ["part"]


def test_completeness_counts_songs_and_percent():
    s = stream(ranked=None, draft=True, songs=[song(), {"name": "x", "start": "5m"}])
    todo = model.completeness(s)
    assert todo["stream"] == ["ranked"]
    assert todo["complete"] == 1
    assert todo["songs"][1] == ["rank", "length", "tempo", "genre", "comment"]
    # 9 + 2 filled slots out of 18 (genre and comment count for 2 each)
    assert todo["percent"] == 100 * (9 + 2) // 18
    assert model.completeness(stream(songs=[]))["percent"] == 0


def test_ranked_default_fills_today_once_a_song_is_complete():
    s = stream(ranked=None, draft=True, songs=[{"name": "x"}])
    assert not model.fill_ranked(s, TODAY)
    assert "ranked" not in s
    s["songs"].append(song())
    assert model.fill_ranked(s, TODAY)
    assert s["ranked"] == TODAY


def test_ranked_default_never_changes_a_date():
    s = stream(ranked=dt.date(2025, 1, 1))
    assert not model.fill_ranked(s, TODAY)
    assert s["ranked"] == dt.date(2025, 1, 1)
