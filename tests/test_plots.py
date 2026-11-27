"""plots.py: the table the plots count, the files written; model.kind(); the YAML reader."""

from __future__ import annotations

import datetime as dt

import numpy as np
from conftest import SITE_COLORS, song, stream

from datafactory import model, plots

TWITCH = "https://www.twitch.tv/videos/123456789"


def streams() -> list[tuple[str, dict]]:
    """One stream of each kind over two months, plus a draft and a stats: false stream."""
    return [
        ("20250310_sunday-stream-time", stream(songs=[
            song(rank="S"), song(rank="I", name="Interlude"), song(rank="B - C", rank_true="C", length="cut",
                                                                  length_true="03'30")])),
        ("20250322_open-air", stream(date=dt.date(2025, 3, 22), public=True, songs=[song(rank="A+")])),
        ("20250405_late-night", stream(date=dt.date(2025, 4, 5), ranked=dt.date(2025, 8, 1), urls=[TWITCH],
                                       public=True, songs=[song(rank="D", length="12'05"), song(rank="B")])),
        ("20250412_excerpts", stream(date=dt.date(2025, 4, 12), stats=False, songs=[song(rank="S")])),
        ("20250420_draft", stream(date=dt.date(2025, 4, 20), draft=True, ranked=None, songs=[song(rank="S")])),
    ]


def test_table_counts_published_songs_without_interludes_or_stats_false():
    t = plots.table(streams())
    assert t["stream"].tolist() == ["20250310_sunday-stream-time"] * 2 + ["20250322_open-air"] + \
        ["20250405_late-night"] * 2
    assert t["rank"].tolist() == ["S", "C", "A+", "D", "B"]  # rank_true when set, no interlude
    assert t["seconds"].tolist() == [580, 210, 580, 725, 580]  # length_true when set
    assert t["kind"].tolist() == ["youtube", "youtube", "public", "twitch", "twitch"]
    assert t["month"].dt.strftime("%Y-%m-%d").unique().tolist() == ["2025-03-01", "2025-04-01"]
    assert t["ranked_month"].dt.strftime("%Y-%m").unique().tolist() == ["2025-07", "2025-08"]


def test_make_all_writes_every_plot(tmp_path):
    folder = tmp_path / "plots"
    written, table = plots.make_all(streams(), folder, SITE_COLORS)
    assert len(written) == 10
    assert len(table) == 5
    assert sorted(p.name for p in folder.iterdir()) == sorted(p.name for p in written)
    for path in written:
        assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_rank_bars_take_the_site_colors(tmp_path):
    plots.make_all(streams(), tmp_path, SITE_COLORS)
    pixels = (plots.plt.imread(tmp_path / "rank_nsong.png")[..., :3] * 255).round().astype(int)
    colors = {"#%02X%02X%02X" % tuple(c) for c in np.unique(pixels.reshape(-1, 3), axis=0)}
    for rank in ("S", "A+", "B", "C", "D"):  # the ranks with songs in streams()
        assert SITE_COLORS[rank] in colors


def test_kind_counts_a_public_twitch_stream_as_twitch():
    assert model.kind("twitch", True) == "twitch"
    assert model.kind("twitch", False) == "twitch"
    assert model.kind("youtube", True) == "public"
    assert model.kind("youtube", False) == "youtube"


def test_reader_keeps_an_impossible_date_as_text():
    s = model.parse_stream("date: 2024-13-29\nranked: 2024-12-29\n")
    assert s == {"date": "2024-13-29", "ranked": dt.date(2024, 12, 29)}
    assert any(p.field == "date" for p in model.validate_stream(s))
