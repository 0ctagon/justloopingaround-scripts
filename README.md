# justloopingaround-scripts

Data pipeline for my [Marc Rebillet livestream website](https://justloopingaround.com/): the song database, the JSON the site reads, the [statistics](https://justloopingaround.com/statistics) plots, and local song downloads.

> **Being restructured.** The database is moving from Excel (`.xlsm`) to YAML files, one per stream, built into a single JSON for the site. The old scripts (`do_database.py`, `do_plots.py`, `dl_songs.py`) are in the git history before the "restructure into datafactory" commit.

## Layout

```
src/datafactory/   Python package
  plots.py           statistics plots
  download.py        local song downloads
```

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
```

