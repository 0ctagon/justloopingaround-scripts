"""Statistics plots for the website's statistics page (img/stats/*.png).

``make_all(streams, folder, colors)`` builds one table of the songs the plots count, then
draws every plot from it, each in its own process. ``colors`` are the site's rank colors
(``deploy.rank_colors``).
"""

from __future__ import annotations

import calendar
import datetime as dt
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import seaborn as sns
import plothist  # noqa: F401 (its import sets the plot style)
import numpy as np
import pandas as pd

from datafactory import model

rank_list = ["S", "A+", "A", "B+", "B", "C+", "C", "D"]

# Stream kinds (model.kind), in plot order, with their labels and colors
kinds = ["youtube", "twitch", "public"]
kind_labels = ["YouTube", "Twitch", "Live"]
custom_colors = [
    (255 / 255, 99 / 255, 71 / 255),
    (128 / 255, 54 / 255, 255 / 255),
    (0 / 255, 180 / 255, 160 / 255),
]


def _month(date: dt.date) -> dt.datetime:
    return dt.datetime(date.year, date.month, 1)


def table(streams: list[tuple[str, dict]]) -> pd.DataFrame:
    """One row per song the plots count: published streams whose ``stats`` isn't false,
    without interludes. Columns: stream (ID), month and ranked_month (first day of the
    month), kind, rank (``rank_true`` or ``rank``), seconds (the song's length)."""
    rows = []
    for sid, s in streams:
        if s.get("draft") or s.get("stats") is False:
            continue
        month, ranked = _month(s["date"]), _month(s["ranked"])
        kind = model.kind(model.platform_of(s), s.get("public", False))
        for song in s["songs"]:
            rank = song.get("rank_true", song["rank"])
            if rank != "I":
                rows.append({"stream": sid, "month": month, "ranked_month": ranked, "kind": kind,
                             "rank": rank, "seconds": model.song_seconds(song) or 0})
    return pd.DataFrame(rows, columns=["stream", "month", "ranked_month", "kind", "rank", "seconds"])


def _per_stream(df: pd.DataFrame) -> pd.Series:
    """Number of streams per month."""
    return df.drop_duplicates("stream").groupby("month").size()


def _monthly_bars(values: pd.Series, ylabel: str, colormap, path: Path, figsize=None) -> None:
    """One bar per month (as wide as the month), colored by its value."""
    dates = values.index
    normalized = (values - values.min()) / (values.max() - values.min())
    fig, ax = plt.subplots(figsize=figsize)
    widths = [calendar.monthrange(date.year, date.month)[1] for date in dates]
    ax.bar(dates, values, color=colormap(normalized), width=widths)
    ax.set_xlabel("Date")
    ax.set_ylabel(ylabel)
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    plt.xticks(rotation=45)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def make_song_length(df: pd.DataFrame, folder: Path) -> None:
    """Mean song length per month, in whole minutes."""
    minutes = (df["seconds"] // 60).groupby(df["month"]).mean()
    _monthly_bars(minutes, "Mean song length / stream (min)", plt.cm.YlOrRd,
                  folder / "live_song_length.png", figsize=(7, 5))


def make_stream_length(df: pd.DataFrame, folder: Path) -> None:
    """Mean stream length per month (music only), in whole minutes."""
    minutes = df.groupby("month")["seconds"].sum() / _per_stream(df) // 60
    _monthly_bars(minutes, "Mean stream length (min)", plt.cm.YlOrRd,
                  folder / "live_stream_length.png", figsize=(7, 5))


def make_song_number(df: pd.DataFrame, folder: Path) -> None:
    """Mean number of songs per stream, per month."""
    songs = df.groupby("month").size() / _per_stream(df)
    _monthly_bars(songs, "Mean song number / stream", plt.cm.Wistia, folder / "live_song_number.png")


def make_rank_nsong(df: pd.DataFrame, folder: Path, colors: dict[str, str]) -> None:
    """Number of songs per rank, in the site's rank colors."""
    values = [(df["rank"] == rank).sum() for rank in rank_list]
    fig, ax = plt.subplots()
    ax.bar(rank_list, values, color=[colors[rank] for rank in rank_list])
    ax.set_xlabel("Rank")
    ax.set_ylabel("Number of songs")
    fig.savefig(folder / "rank_nsong.png", bbox_inches="tight")
    plt.close(fig)


def make_nstreams(df: pd.DataFrame, folder: Path) -> None:
    """Number of streams per month, stacked by kind."""
    counts = (df.drop_duplicates("stream").groupby(["month", "kind"]).size()
              .unstack(fill_value=0).reindex(columns=kinds, fill_value=0))
    dates = counts.index
    widths = [calendar.monthrange(date.year, date.month)[1] - 7 for date in dates]
    fig, ax = plt.subplots()
    bottom = np.zeros(len(dates))
    for kind, color in zip(kinds, custom_colors):
        ax.bar(dates, counts[kind], bottom=bottom, color=color, width=widths, edgecolor="black", linewidth=0.4)
        bottom += counts[kind].to_numpy()
    ax.set_xlabel("Date")
    ax.set_ylabel("Number of streams")
    ax.set_ylim(0, max(bottom) + 1)
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    plt.xticks(rotation=45)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=color) for color in custom_colors], kind_labels,
              loc="upper right")
    fig.savefig(folder / "nstreams_stacked_bar_plot.png", bbox_inches="tight")
    plt.close(fig)


def _bars_by_kind(values: pd.DataFrame, ylabel: str, path: Path) -> None:
    """Per rank, one bar per kind of stream. ``values``: ranks x kinds."""
    group_width, n = 0.7, len(kinds)
    x = np.arange(len(rank_list))
    fig, ax = plt.subplots()
    for i, rank in enumerate(rank_list):
        for j, (kind, color) in enumerate(zip(kinds, custom_colors)):
            ax.bar(x[i] - group_width / 3 + j * group_width / n, values.loc[rank, kind],
                   width=group_width / n, color=color)
    ax.set_xlabel("Rank")
    ax.set_ylabel(ylabel)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=color) for color in custom_colors], kind_labels,
              loc="upper right")
    plt.xticks(x, rank_list)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def make_rank_streamtype(df: pd.DataFrame, folder: Path) -> None:
    """Share of each rank among the songs of each kind of stream, in percent."""
    counts = pd.crosstab(df["rank"], df["kind"]).reindex(index=rank_list, columns=kinds, fill_value=0)
    _bars_by_kind(counts * 100 / df.groupby("kind").size().reindex(kinds), "Percentage",
                  folder / "rank_nsong_streamtype.png")


def make_rank_length_streamtype(df: pd.DataFrame, folder: Path) -> None:
    """Mean song length per rank and kind of stream, in minutes."""
    means = df.groupby(["rank", "kind"])["seconds"].mean().unstack().reindex(index=rank_list, columns=kinds)
    _bars_by_kind(means / 60, "Mean song length (minute)", folder / "rank_length_streamtype.png")


RANK_GROUPS = {  # heatmap name: ranks, colormap, legend text
    "high": (["S", "A+", "A"], "YlOrRd", "S, A+ or A"),
    "mid": (["B+", "B"], "YlGn", "B+ or B"),
    "low": (["C+", "C", "D"], "Blues", "C+, C or D"),
}


def make_rank_heatmap(df: pd.DataFrame, folder: Path, group: str) -> None:
    """Per stream month (x) and ranking month (y): the share of songs with a rank of the group,
    in percent. A cell without any such song stays empty."""
    ranks, cmap, text = RANK_GROUPS[group]
    keys = [df["ranked_month"].dt.strftime("%Y-%m"), df["month"].dt.strftime("%Y-%m")]
    share = df["rank"].isin(ranks).groupby(keys).mean() * 100
    grid = share[share > 0].unstack().sort_index(axis=1)  # columns come in order of appearance

    fig, ax = plt.subplots(figsize=(23, 9))
    sns.heatmap(grid, annot=True, fmt=".0f", linewidths=0, cmap=cmap, ax=ax)
    ax.invert_yaxis()
    ax.set_axisbelow(True)
    ax.grid(True, linestyle="--", linewidth=0.5, color="gray", axis="both", zorder=0)
    cbar = ax.collections[0].colorbar
    cbar.set_label(f"Percentage of songs with rank {text} in the stream")
    cbar.ax.set_ylabel(cbar.ax.get_ylabel(), rotation=-90)
    cbar.ax.yaxis.set_label_coords(2.6, 0.5)
    ax.set_xlabel("Date of the stream")
    ax.set_ylabel("Date when I ranked the stream")
    plt.xticks(rotation=80)
    fig.savefig(folder / f"rank_heatmap_{group}.png", bbox_inches="tight")
    plt.close(fig)


def drawings(colors: dict[str, str]) -> dict[str, tuple]:
    """Every plot: file name -> (function, its arguments after the table and the folder)."""
    return {
        "live_song_length.png": (make_song_length,),
        "live_stream_length.png": (make_stream_length,),
        "live_song_number.png": (make_song_number,),
        "rank_nsong.png": (make_rank_nsong, colors),
        "rank_nsong_streamtype.png": (make_rank_streamtype,),
        "nstreams_stacked_bar_plot.png": (make_nstreams,),
        "rank_length_streamtype.png": (make_rank_length_streamtype,),
        "rank_heatmap_high.png": (make_rank_heatmap, "high"),
        "rank_heatmap_mid.png": (make_rank_heatmap, "mid"),
        "rank_heatmap_low.png": (make_rank_heatmap, "low"),
    }


def _draw(drawing: tuple, df: pd.DataFrame, folder: Path) -> None:
    make, *args = drawing
    make(df, folder, *args)


def make_all(streams: list[tuple[str, dict]], folder: Path,
             colors: dict[str, str]) -> tuple[list[Path], pd.DataFrame]:
    """Every plot of the statistics page, drawn in parallel. Returns the files written and the
    table they were drawn from."""
    df = table(streams)
    plots = drawings(colors)
    folder.mkdir(parents=True, exist_ok=True)
    # fork: the workers start with matplotlib already imported
    with ProcessPoolExecutor(len(plots), mp_context=multiprocessing.get_context("fork")) as pool:
        list(pool.map(_draw, plots.values(), repeat(df), repeat(folder)))
    return [folder / name for name in plots], df
