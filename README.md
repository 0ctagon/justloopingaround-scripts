# justloopingaround-scripts

Data pipeline for my [Marc Rebillet livestream website](https://justloopingaround.com/): the song database, the JSON the site reads, the [statistics](https://justloopingaround.com/statistics) plots, and local song downloads.

> **Being restructured.** The database is moving from Excel (`.xlsm`) to YAML files, one per stream, built into a single JSON for the site. The old scripts (`do_database.py`, `do_plots.py`, `dl_songs.py`) are in the git history before the "restructure into datafactory" commit.

## Layout

```
src/datafactory/   Python package
  cli.py             the datafactory command
  model.py           stream records: validation, canonical YAML writer
  check.py           check and check --fix
  build.py           the site's JSON, stats, changes since the previous build
  deploy.py          dist/: the site with its data, and the files to upload
  ids.py             stream IDs and file names (YYYYMMDD_title-slug)
  legacy_df.py       stream records as the DataFrame the plots and downloads use
  plots.py           statistics plots
  download.py        local song downloads
  backup.py          dated copies of the data
  config.py          project folders, config.local.yaml
  term.py            terminal colors and prompts
schema/
  stream.schema.json editor help for the stream files (autocomplete, errors)
tools/
  migrate_xlsm.py    one-shot migration from the old Excel files to YAML
  check_equivalence.py  compares the YAML data with what the old scripts produced
```

## Setup

Requires [uv](https://docs.astral.sh/uv/), and `ffmpeg` for downloads.

```sh
uv sync
```

Settings for the machine go in `config.local.yaml`:

```yaml
website: ../website                 # clone of the website repo (deploy copies it into dist/)
backup_dir: ~/backups/datafactory   # datafactory backup writes YYYY-MM-DD/ folders here
downloads: downloads                # datafactory download writes here
download_skip: []                   # stream IDs to download without cutting them into songs
```

## Commands

```sh
uv run datafactory check            # validate db/*.yaml, list every problem with its context
                                    #   --overlap-check: also songs that start before the previous one ends
uv run datafactory check --fix      # go through the problems one by one, write the answers
uv run datafactory build            # check, then write out/db.json, print stats and changes
uv run datafactory deploy           # fill dist/ (website + out/db.json + plots), list the files to upload
uv run datafactory deploy --uploaded  # after the upload: the next deploy lists only what changed since
uv run datafactory plots            # statistics plots into plots/
uv run datafactory download STREAM  # download a stream, cut it into one mp3 per song
uv run datafactory backup           # copy db/, data/ and backlog.yaml into the backup folder
```

`STREAM` is a stream ID (`20250310_we-outside`), its beginning (a date like `20250310`) or a title. `download --help` lists the playlist, thumbnail and copy options.
