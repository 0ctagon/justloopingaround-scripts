"""Stream IDs: slugs of titles; and finding streams by ID, date or title (download's STREAM)."""

from __future__ import annotations

import datetime as dt
import subprocess

import pytest
from conftest import stream

from datafactory import cli, ids


@pytest.mark.parametrize("title, slug", [
    ("SUNDAY STREAM TIME", "sunday-stream-time"),
    ("Don't Stop, Mr. Loop", "dont-stop-mr-loop"),  # ' , . are dropped
    ("LOOPS & BEATS (PART 2) / LIVE!", "loops-beats-part-2-live"),  # other punctuation is a -
    ("  ¿¡ WEIRD   spacing ?!  ", "weird-spacing"),
    ("CAFÉ CRÈME À L'ÉCOLE", "cafe-creme-a-lecole"),  # accents folded
    ("5,000 LOOPS", "5000-loops"),
])
def test_slugs(title, slug):
    assert ids.slugify(title) == slug


def test_slugs_are_cut_to_50_characters_at_a_word():
    words = "ABCDEFGHI " * 6  # abcdefghi-abcdefghi-…: 59 characters
    assert ids.slugify(words) == "-".join(["abcdefghi"] * 5)  # 49: the sixth word would pass 50
    assert ids.slugify("A" * 50 + " B") == "a" * 50
    assert ids.slugify("A" * 60) == "a" * 50  # one word: cut in it
    assert len(ids.slugify("THE LONGEST TITLE EVER WRITTEN FOR A LOOPING LIVE STREAM ON A SUNDAY")) <= 50


def test_stream_ids():
    assert ids.stream_id(dt.date(2025, 3, 10), "Don't Stop, Mr. Loop") == "20250310_dont-stop-mr-loop"
    assert ids.stream_id(dt.date(2025, 3, 10), "!!!") == "20250310"  # nothing left of the title


STREAMS = [
    ("20250310_sunday-stream-time", stream()),
    ("20250310_sunday-stream-time-part-2", stream(title="SUNDAY STREAM TIME PART 2")),
    ("20250401_loop-night", stream(title="LOOP NIGHT", date=dt.date(2025, 4, 1))),
    ("20250402_loop-night-again", stream(title="LOOP NIGHT AGAIN", date=dt.date(2025, 4, 2))),
    ("20250501_draft-loops", stream(title="DRAFT LOOPS", date=dt.date(2025, 5, 1), draft=True)),
]


@pytest.mark.parametrize("name, sid", [
    ("20250310_sunday-stream-time", "20250310_sunday-stream-time"),  # an ID, even when it starts another
    ("db/20250401_loop-night.yaml", "20250401_loop-night"),  # a file name
    ("20250402", "20250402_loop-night-again"),  # the beginning of an ID: a date
    ("loop night", "20250401_loop-night"),  # a whole title, even when another one has it
    ("Again", "20250402_loop-night-again"),  # part of a title
])
def test_a_stream_is_found_by_id_date_or_title(name, sid):
    assert cli.select(STREAMS, [name], False) == [sid]


@pytest.mark.parametrize("name, message", [
    ("sunday", "'sunday': 2 streams match: 20250310_sunday-stream-time, 20250310_sunday-stream-time-part-2"),
    ("202504", "'202504': 2 streams match: 20250401_loop-night, 20250402_loop-night-again"),
    ("zzz-no-such-stream", "'zzz-no-such-stream': no stream matches"),
    ("draft loops", "'draft loops': no stream matches"),  # drafts are never chosen
])
def test_several_or_no_matches_are_refused(name, message):
    with pytest.raises(SystemExit, match=message):
        cli.select(STREAMS, [name], False)


def test_several_names_and_all():
    assert cli.select(STREAMS, ["again", "20250310_sunday-stream-time"], False) == [
        "20250402_loop-night-again", "20250310_sunday-stream-time"]
    assert cli.select(STREAMS, [], True) == [sid for sid, _ in STREAMS[:4]]


def test_download_stops_on_a_name_that_matches_several(project, monkeypatch, capsys):
    def no_tools(*args, **kwargs):
        raise AssertionError("download started")

    monkeypatch.setattr(subprocess, "run", no_tools)
    for sid, record in STREAMS:
        project.write(sid, record)
    assert cli.main(["download", "sunday"]) == 2
    assert "✗ 'sunday': 2 streams match: " in capsys.readouterr().err
