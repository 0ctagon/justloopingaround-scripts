# justloopingaround-scripts

Data pipeline for my [Marc Rebillet livestream website](https://justloopingaround.com/): the song database, the JSON the site reads, the [statistics](https://justloopingaround.com/statistics) plots, and local song downloads.

The database is one YAML file per stream in `db/` (format: `schema/stream.schema.json`), built into a single JSON for the site. It used to be Excel (`.xlsm`) files; the old scripts (`do_database.py`, `do_plots.py`, `dl_songs.py`) are in the git history before the "restructure into datafactory" commit.

## Setup

Requires [uv](https://docs.astral.sh/uv/), and `ffmpeg` for downloads.

```sh
uv sync
```

Settings for the machine go in `config.local.yaml`:

```yaml
website: ../website                 # clone of the website repo (deploy copies it into dist/, plots take its rank colors)
backup_dir: ~/backups/datafactory   # datafactory backup writes YYYY-MM-DD/ folders here
stream_timezone: America/New_York   # a stream's date is the day it started in this time zone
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
                                    #   the pages are rendered from the website's templates/ and text/
uv run datafactory deploy --uploaded  # after the upload: the next deploy lists only what changed since
uv run datafactory plots            # statistics plots into plots/
uv run datafactory download STREAM  # download a stream, cut it into one mp3 per song
uv run datafactory backup           # copy db/, data/ and backlog.yaml into the backup folder
uv run datafactory studio           # local web app to rank and edit streams, at http://localhost:8765/
uv run datafactory work             # start a ranking session: alarm, pick a stream, studio opens on it in Firefox
                                    #   --mute: no alarm; --no-browser: print the address instead
uv run datafactory new URL [URL …]  # create a draft from a stream's video URLs, one per part (--title, --date, --public)
uv run pytest                       # tests
```

`STREAM` is a stream ID (`20250310_we-outside`), its beginning (a date like `20250310`) or a title. `download --help` lists the playlist, thumbnail and copy options.

## Updating the website

After editing `db/*.yaml` or the website clone (commit and push website changes first: deploy copies the clone as it is):

```sh
uv run datafactory build            # stops on check errors (fix them with check --fix)
uv run datafactory plots
uv run datafactory deploy           # fills dist/, lists the files to upload, in upload order
uv run python -m http.server -d dist 8000   # optional: try it at http://localhost:8000 (add .html to page URLs, e.g. /tierlist.html)
```

1. Upload. `deploy` prints a numbered *to upload* list of paths inside `dist/`. In the FTP client, copy each one from `dist/` to the same path on the server, replacing the old file, from top to bottom. The order keeps the live site working during the upload: the DB file comes first, then the scripts that read it, and the pages last. The pages link to each script, stylesheet and image with `?v=` and the start of its SHA-256, so browsers fetch a changed file at once; a new DB therefore also changes `js/looper.js`, which names it, and the pages that load that script.
2. Check the live site in a private window (no cached files).
3. Delete old files. If the `deploy` output has an *on the server, not in dist/* section (files that are no longer part of the site, e.g. a file removed from the website clone), delete those paths on the server. No section: nothing to delete. Running `deploy` again prints the same lists.
4. Record the upload (after it, `deploy` compares with this state and the lists above are gone):
   ```sh
   uv run datafactory deploy --uploaded
   ```
5. Back up:
   ```sh
   uv run datafactory backup
   ```

No upload recorded yet (new machine, or `out/deployed.json` lost): download the server's files by FTP into a folder and run `uv run datafactory deploy --server FOLDER` instead of `deploy`. It compares with that copy.
