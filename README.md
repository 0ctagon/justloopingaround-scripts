# justloopingaround-scripts

Data pipeline for my [Marc Rebillet livestream website](https://justloopingaround.com/): the song database, the JSON the site reads, the [statistics](https://justloopingaround.com/statistics) plots, and local song downloads.

> **Being restructured.** The database is moving from Excel (`.xlsm`) to YAML files, one per stream, built into a single JSON for the site. The old scripts (`do_database.py`, `do_plots.py`, `dl_songs.py`) are in the git history before the "restructure into datafactory" commit.

## Layout

```
src/datafactory/   Python package
  model.py           stream records: validation, canonical YAML writer
  ids.py             stream IDs and file names (YYYYMMDD_title-slug)
  term.py            terminal colors and prompts for the command-line tools
  plots.py           statistics plots
  download.py        local song downloads
schema/
  stream.schema.json editor help for the stream files (autocomplete, errors)
tools/
  migrate_xlsm.py    one-shot migration from the old Excel files to YAML
```

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
```

