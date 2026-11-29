"""The ``datafactory`` command: check, build, deploy, plots, download, backup, studio,
work, new."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import sys
from pathlib import Path

from datafactory import backup, build, check, config, deploy, term
from datafactory.term import fail, ok, paint, warn

LIST_CAP = 10  # lines per kind of change in the build diff


def header(what: str) -> None:
    print(paint("datafactory", "bold") + paint(f" · {what}", "grey"))


def load_valid(what: str) -> list[tuple[str, dict]] | None:
    """``[(id, stream)]`` of db/, or None (after listing the errors) when it has errors."""
    files = check.load(config.DB)
    if not files:
        raise SystemExit(f"no stream files in {config.rel(config.DB)}")
    errors, warnings = check.counts(files)
    if errors:
        check.report(files, warnings_too=False)
        print()
        print(fail(f"{what} stopped: {errors} errors in db/ (fix them with datafactory check --fix)"))
        return None
    n_warn = sum(warnings.values())
    print(ok(f"check: {len(files)} files, 0 errors")
          + (paint(f", {n_warn} warnings (datafactory check lists them)", "grey") if n_warn else ""))
    return [(f.path.stem, f.stream) for f in files]


def site_rank_colors() -> dict[str, str]:
    """The site's rank colors for the terminal; {} without the website clone (ranks then print
    without color)."""
    try:
        return deploy.rank_colors(config.load())
    except deploy.DeployError:
        return {}


def backup_reminder() -> None:
    message = backup.age_warning(config.load())
    if message:
        print(warn(message))


# --- check -----------------------------------------------------------------------------


def cmd_check(args) -> int:
    header("check db/" + (" --fix" if args.fix else ""))
    files = check.load(args.db)
    if not files:
        raise SystemExit(f"no stream files in {config.rel(args.db)}")
    if args.fix:
        fixer = check.Fixer(files)
        errors = [(f, p) for f in files for p in fixer.pending(f, "error")]
        spaces = sum(len(fixer.pending(f, "warning")) for f in files)
        if not errors and not spaces:
            print(ok("nothing to fix") + paint(" (datafactory check lists the other warnings)", "grey"))
            return 0
        by_hand = sum(not check.fixable(f, p) for f, p in errors)
        print(f"{paint(len(errors), 'bold')} errors"
              + (paint(f" ({by_hand} only fixable by editing the file, listed at the end)", "grey") if by_hand else "")
              + f", then {paint(spaces, 'bold')} warnings with a proposed fix. For each: type the value, "
              f"{paint('s', 'bold')} to skip, {paint('q', 'bold')} to stop. Every answer is written at once.")
        fixer.run()
        check.recap(fixer, files)
        return 1 if check.counts(files)[0] else 0
    errors, warnings = check.report(files, overlaps=args.overlap_check)
    print()
    print(f"{len(files)} files: {check.summary(errors, warnings)}")
    if errors:
        print(paint("  datafactory check --fix goes through them one by one", "grey"))
    backup_reminder()
    return 1 if errors else 0


# --- build -----------------------------------------------------------------------------


def cmd_build(args) -> int:
    header("build")
    streams = load_valid("build")
    if streams is None:
        return 1
    drafts = [sid for sid, s in streams if s.get("draft")]
    if drafts:
        print(warn(f"{len(drafts)} drafts are not published: {', '.join(drafts)}"))

    thumbs = build.load_thumbnails(config.THUMBNAILS)
    missing = build.missing_thumbnails(streams, thumbs)
    failed = []
    for vid, url in missing:
        term.status(paint(f"  thumbnail of {url} (yt-dlp) …", "grey"))
        try:
            thumbs[vid] = build.fetch_thumbnail(url)
            term.done(ok(f"thumbnail added: {url}"))
        except RuntimeError as e:
            failed.append(url)
            term.done(fail(f"no thumbnail for {url}: {e}"))
    if len(failed) < len(missing):
        build.save_thumbnails(config.THUMBNAILS, thumbs)
    if failed:
        print(fail(f"build stopped: {len(failed)} streams have no thumbnail (offline?). Run it again later."))
        return 1

    albums = build.albums(streams, thumbs)
    out = config.OUT / "db.json"
    previous, previous_time = None, None
    if out.exists():
        try:
            previous = json.loads(out.read_text(encoding="utf-8"))["albums"]
            previous_time = dt.datetime.fromtimestamp(out.stat().st_mtime)
        except (ValueError, KeyError):
            previous = None
    text = build.to_json(albums)
    config.OUT.mkdir(exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(out)
    raw = text.encode("utf-8")
    print(ok(f"wrote {config.rel(out)}: {len(raw) / 1000:.0f} KB "
             f"{paint(f'({len(gzip.compress(raw)) / 1000:.0f} KB gzipped)', 'grey')}"))

    backlog = None
    if config.BACKLOG.exists():
        import yaml

        backlog = yaml.safe_load(config.BACKLOG.read_text(encoding="utf-8")) or []
    colors = site_rank_colors()
    print_stats(build.stats(albums, backlog, streams), colors)
    print_diff(previous, albums, previous_time, colors)
    backup_reminder()
    return 0


def print_stats(st: dict, colors: dict[str, str]) -> None:
    print()
    print(term.rule("stats", "cyan"))
    k = st["kinds"]
    print(term.field("streams", f"{paint(st['streams'], 'bold')}  "
                     + paint(f"{k['youtube']} YouTube, {k['public']} public, {k['twitch']} Twitch", "grey"), 11))
    ranks = "  ".join(f"{term.rank(r, colors)} {n}" for r, n in st["ranks"].items())
    print(term.field("songs", f"{paint(st['songs'], 'bold')}  {ranks}", 11))
    print(term.field("music", f"{build.hours(st['music'])} ranked, {build.hours(st['per_stream'])} per stream "
                     f"on average", 11))
    if st["longest_stream"]:
        _, title, sec = st["longest_stream"]
        print(term.field("", paint(f"longest stream: {build.hours(sec)}, {title}", "grey"), 11))
    print(term.field("per song", f"{build.mmss(st['song_avg'])} on average, {st['songs_per_stream']:.1f} "
                     f"per stream", 11))
    if st["longest_song"]:
        name, title, sec = st["longest_song"]
        print(term.field("", paint(f"longest song: {build.mmss(sec)}, {name} ({title})", "grey"), 11))
    if st["most_songs"]:
        _, title, n = st["most_songs"]
        print(term.field("", paint(f"most songs: {n}, {title}", "grey"), 11))
    if "backlog" in st:
        left, songs, sec = st["backlog"]
        print(term.field("backlog", f"{left} streams to rank" + (paint(f", about {songs:.0f} songs and "
                                                                       f"{build.hours(sec)} of music", "grey")
                                                                 if left else ""), 11))


def print_diff(previous: list[dict] | None, albums: list[dict], when: dt.datetime | None,
               colors: dict[str, str]) -> None:
    print()
    if previous is None:
        print(term.rule("changes", "cyan"))
        print(paint("  first build: nothing to compare with", "grey"))
        return
    print(term.rule(f"changes since the previous build ({when:%Y-%m-%d %H:%M})", "cyan"))
    d = build.diff(previous, albums)

    def listing(label: str, items: list, line) -> None:
        for i, x in enumerate(items):
            if i == LIST_CAP - 1 and len(items) > LIST_CAP:
                print(term.field("", paint(f"… {len(items) - i} more", "grey"), 11))
                break
            print(term.field(label if i == 0 else "", line(x), 11))

    listing(paint("+ streams", "green"), d["streams_added"],
            lambda a: f"{a['title']} " + paint(f"· {a['date']} · {len(a['songs'])} songs", "grey"))
    listing(paint("- streams", "red"), d["streams_removed"], lambda a: f"{a['title']} {paint('· ' + a['date'], 'grey')}")
    listing(paint("+ songs", "green"), d["songs_added"], lambda t: f"{t[1]['name']} {paint('· ' + t[0]['title'], 'grey')}")
    listing(paint("- songs", "red"), d["songs_removed"], lambda t: f"{t[1]['name']} {paint('· ' + t[0]['title'], 'grey')}")
    listing("renamed", d["songs_renamed"],
            lambda t: f"{paint(repr(t[1]['name']), 'red')} {paint('→', 'grey')} {paint(repr(t[2]['name']), 'green')} "
                      + paint(f"· {t[0]['title']}", "grey"))
    listing("ranks", d["ranks"],
            lambda t: f"{t[2]['name']} {paint('· ' + t[0]['title'], 'grey')}  "
                      f"{term.rank(t[1]['rank'], colors)} {paint('→', 'grey')} {term.rank(t[2]['rank'], colors)}")
    edits = []
    if d["songs_edited"]:
        detail = ", ".join(f"{f} {n}" for f, n in sorted(d["song_edits"].items(), key=lambda x: -x[1]))
        n = d["songs_edited"]
        edits.append(f"{n} song{'s' if n > 1 else ''} {paint(f'({detail})', 'grey')}")
    if d["stream_edits"]:
        detail = ", ".join(f"{f} {n}" for f, n in sorted(d["stream_edits"].items(), key=lambda x: -x[1]))
        edits.append(f"streams {paint(f'({detail})', 'grey')}")
    if edits:
        print(term.field("edited", "; ".join(edits), 11))
    old_st, new_st = build.stats(previous), build.stats(albums)
    for key, label in (("longest_stream", "longest stream"), ("most_songs", "most songs")):
        if old_st[key] and new_st[key] and old_st[key][0] != new_st[key][0]:
            print(term.field(paint("record", "yellow", "bold"), f"new {label}: {new_st[key][1]}", 11))
    if not any(d[k] for k in ("streams_added", "streams_removed", "songs_added", "songs_removed", "songs_renamed", "ranks",
                              "songs_edited", "stream_edits")):
        print(paint("  no change", "grey"))


# --- deploy ------------------------------------------------------------------------------


def cmd_deploy(args) -> int:
    header("deploy" + (" --uploaded" if args.uploaded else ""))
    dist = config.ROOT / "dist"
    if args.uploaded:
        if not dist.is_dir():
            raise SystemExit("no dist/ yet: run datafactory deploy first")
        n = deploy.record_uploaded(dist)
        print(ok(f"recorded the {n} files of dist/ as uploaded ")
              + paint(f"({config.rel(deploy.UPLOADED)}): the next deploy lists what changes after this", "grey"))
        return 0

    settings = config.load()
    try:
        location = deploy.db_location(settings)
        site = deploy.website(settings)
    except deploy.DeployError as e:
        raise SystemExit(str(e)) from None
    server_copy = None
    if args.server:
        server_copy = args.server.expanduser().resolve()
        if not server_copy.is_dir():
            raise SystemExit(f"--server: not a folder: {args.server}")

    streams = load_valid("deploy")
    if streams is None:
        return 1
    db_json = config.OUT / "db.json"
    albums = build.albums(streams, build.load_thumbnails(config.THUMBNAILS))
    if not db_json.exists() or db_json.read_text(encoding="utf-8") != build.to_json(albums):
        print(fail(f"deploy stopped: {config.rel(db_json)} is "
                   + ("missing" if not db_json.exists() else "not what db/ builds now")
                   + ": run datafactory build first"))
        return 1
    print(ok(f"{config.rel(db_json)} is up to date"))

    files = deploy.website_files(site)
    problems = deploy.stream_references(site, files, albums)
    if problems:
        for p in problems:
            print(fail(p))
        print(fail(f"deploy stopped: the website names {len(problems)} streams or songs that db/ doesn't have "
                   f"(a stream ID is its db/ file name)"))
        return 1

    plots = sorted(config.PLOTS.glob("*.png"))
    if not plots:
        print(warn(f"no plots in {config.rel(config.PLOTS)}/: {deploy.STATS}/ keeps the website's images "
                   f"(datafactory plots draws them)"))
    try:
        pages = deploy.render_pages(site)
        deploy.assemble(site, files, pages, dist, location, db_json, plots)
    except deploy.PageError as e:
        for p in e.problems:
            print(fail(p))
        print(fail(f"deploy stopped: the website's pages can't be made from its {deploy.TEMPLATES}/ and "
                   f"{deploy.TEXTS}/"))
        return 1
    except deploy.DeployError as e:
        raise SystemExit(str(e)) from None
    print(ok(f"wrote {config.rel(dist)}/: the website ({config.rel(site)}"
             + (f", {len(pages)} pages from its {deploy.TEMPLATES}/" if pages else "") + "), the DB"
             + (f" and {len(plots)} plots" if plots else "")))

    current = deploy.snapshot(dist, skip_root=())
    if server_copy:
        server, against = deploy.snapshot(server_copy), f"the server copy {config.rel(server_copy)}"
    else:
        recorded = deploy.load_uploaded()
        server, against = (recorded[0], f"the last upload ({recorded[1].replace('T', ' ')})") if recorded else (None, None)
    print()
    if server is None:
        print(term.rule("to upload", "cyan"))
        print(f"  everything: {len(current)} files " + paint("(no upload recorded yet; --server DIR compares with a "
                                                         "copy of the server)", "grey"))
        print(term.field("the DB", location, 8))
    else:
        changes = deploy.compare(current, server, location)
        print(term.rule(f"to upload: compared with {against}", "cyan"))
        if not changes.upload:
            print(paint("  nothing: dist/ is what the server has", "grey"))
        for i, (path, kind) in enumerate(changes.upload, 1):
            note = paint(f"  {kind}" + (", the DB" if path == location else ""), "grey")
            print(f"  {paint(f'{i:>3}.', 'grey')} {path}{note}")
        if changes.gone:
            print()
            print(term.rule("on the server, not in dist/", "yellow"))
            for path in changes.gone:
                print(f"       {path}")
            print(paint("  no longer part of the site: delete them on the server once the new site works, "
                        "before deploy --uploaded", "grey"))
        print(paint(f"  ({changes.same} files unchanged)", "grey"))
    print()
    first = ("Upload all of dist/ to the server (the DB first, then js/, the pages last)" if server is None else
             "Copy each file above from dist/ to the same path on the server (FTP, replacing it), top to bottom")
    print(paint(f"{first}, then run ", "grey") + paint("datafactory deploy --uploaded", "bold")
          + paint(" so the next deploy lists only what changes after this.", "grey"))
    print(paint("Try it first: uv run python -m http.server -d dist 8000", "grey"))
    return 0


# --- plots, download, backup -------------------------------------------------------------


def cmd_plots(args) -> int:
    header("plots")
    try:
        colors = deploy.rank_colors(config.load())
    except deploy.DeployError as e:
        print(fail(f"plots stopped: {e}"))
        return 1
    streams = load_valid("plots")
    if streams is None:
        return 1
    term.status(paint("  drawing …", "grey"))
    from datafactory import plots

    written, table = plots.make_all(streams, config.PLOTS, colors)
    term.done(ok(f"wrote {len(written)} plots in {config.rel(config.PLOTS)}/ "
                 + paint(f"({len(table)} songs of {table['stream'].nunique()} streams: no interludes, "
                         f"no stats: false streams)", "grey")))
    return 0


def select(streams: list[tuple[str, dict]], names: list[str], everything: bool) -> list[str]:
    """Stream IDs from IDs, file names, ID beginnings (a date) or titles."""
    published = [(sid, s) for sid, s in streams if not s.get("draft")]
    if everything:
        return [sid for sid, _ in published]
    out = []
    for name in names:
        key = Path(name).stem if name.endswith(".yaml") else name
        tests = (lambda sid, s: sid == key, lambda sid, s: sid.startswith(key),
                 lambda sid, s: s["title"].lower() == key.lower(), lambda sid, s: key.lower() in s["title"].lower())
        for test in tests:
            found = [sid for sid, s in published if test(sid, s)]
            if found:
                break
        if len(found) != 1:
            more = f"{len(found)} streams match: {', '.join(found[:8])}" if found else "no stream matches"
            raise SystemExit(f"{name!r}: {more}")
        out.append(found[0])
    return out


def cmd_download(args) -> int:
    header("download")
    if not args.streams and not args.all:
        raise SystemExit("name the streams (ID, date like 20250310, or title), or use --all")
    playlists = [split_ranks(p) for p in args.playlist or []]
    icloud = split_ranks(args.icloud) if args.icloud else None
    streams = load_valid("download")
    if streams is None:
        return 1
    ids = select(streams, args.streams, args.all)
    settings = config.load()
    folder = config.path(settings, "downloads", "downloads")
    skip = set(settings.get("download_skip") or [])
    from datafactory import download

    records = dict(streams)
    chosen = [download.stream_of(sid, records[sid]) for sid in ids]
    folder.mkdir(parents=True, exist_ok=True)
    print(ok(f"{len(ids)} streams: {', '.join(ids) if len(ids) <= 5 else ''}"
             + paint(f" (in {config.rel(folder)})", "grey")))
    songs = args.songs or bool(playlists) or not (args.thumbnails or icloud)
    failures = []
    if songs:
        failures += download.download_songs(folder, chosen, playlists, skip)
    if args.thumbnails or icloud:
        failures += download.download_thumbnails(folder, chosen)
    if icloud:
        download.copy_thumbnails_to_icloud(folder, chosen)
        download.copy_mp3s_to_icloud(folder, chosen, icloud)
    if failures:
        print(fail("failed, the rest was done:"))
        for line in failures:
            print(f"  {line}")
        return 1
    return 0


def split_ranks(text: str) -> list[str]:
    from datafactory import model

    ranks = [r.strip() for r in text.split(",") if r.strip()]
    bad = [r for r in ranks if r not in model.RANKS]
    if bad or not ranks:
        raise SystemExit(f"{text!r}: ranks are {' '.join(model.RANKS)}, separated by commas (e.g. S,A+)")
    return ranks


def cmd_backup(args) -> int:
    header("backup")
    final, replaced, copied = backup.run(config.load())
    print(ok(f"copied {', '.join(copied)} to {config.rel(final)}")
          + (paint(" (replaced the backup made earlier today)", "grey") if replaced else ""))
    return 0


# --- studio -----------------------------------------------------------------------------


def cmd_studio(args) -> int:
    from datafactory.studio import server
    from datafactory.studio.feed import LOG_KEEP
    from datafactory.studio.store import Paths

    header("studio")
    url = f"http://localhost:{args.port}/"
    if server.port_in_use(args.port):
        print(warn(f"port {args.port} is already in use: studio is probably running already, at {url}"))
        return 1
    print(ok(f"studio: {url}") + paint("  (Ctrl+C stops it)", "grey"))
    print(paint(f"Every change is printed below and kept in {config.rel(Paths.default().log)}/ "
                f"(one file per session, last {LOG_KEEP} kept).", "grey"), flush=True)
    server.run(args.port)
    return 0


def cmd_work(args) -> int:
    from datafactory.studio import work

    header("work")
    return work.work(args.port, args.mute, args.browser)


def cmd_new(args) -> int:
    from datafactory.studio import work

    header("new")
    return work.new(args.urls, args.title, args.date, True if args.public else None, args.port)


# --- main ---------------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="datafactory", description="Data pipeline for justloopingaround.com.")
    sub = ap.add_subparsers(dest="command", required=True, metavar="command")

    p = sub.add_parser("check", help="validate db/*.yaml", description="Validate every db/*.yaml and list the problems.")
    p.add_argument("--fix", action="store_true",
                   help="go through the problems one by one and write the answers into the files")
    p.add_argument("--overlap-check", "--overlap_check", dest="overlap_check", action="store_true",
                   help="also warn about songs that start before the previous one has ended")
    p.add_argument("--db", type=Path, default=config.DB, help=argparse.SUPPRESS)  # tests: a broken copy
    p.set_defaults(run=cmd_check)

    p = sub.add_parser("build", help="check, then write out/db.json and print stats",
                       description="Check, add missing thumbnails (yt-dlp), write out/db.json, print the stats "
                                   "and the changes since the previous build.")
    p.set_defaults(run=cmd_build)

    p = sub.add_parser("deploy", help="prepare dist/ for the upload and list the files to upload",
                       description="Copy the website clone (website in config.local.yaml) into dist/ with "
                                   "out/db.json and the plots, then list the files that differ from the server. "
                                   "Needs an up-to-date datafactory build.")
    p.add_argument("--server", type=Path, metavar="DIR",
                   help="compare with this copy of the server instead of the last recorded upload")
    p.add_argument("--uploaded", action="store_true",
                   help="after uploading: record dist/ as what the server has")
    p.set_defaults(run=cmd_deploy)

    p = sub.add_parser("plots", help="draw the statistics plots into plots/")
    p.set_defaults(run=cmd_plots)

    p = sub.add_parser("download", help="download streams and cut them into mp3s",
                       description="Download streams and cut them into one mp3 per song, in the downloads folder "
                                   "(downloads in config.local.yaml; default downloads/). Streams listed in "
                                   "download_skip are downloaded but not cut.")
    p.add_argument("streams", nargs="*", metavar="stream", help="stream ID, date (20250310) or title")
    p.add_argument("--all", action="store_true", help="every published stream")
    p.add_argument("--songs", action="store_true", help="cut the songs (the default when no other action is given)")
    p.add_argument("--playlist", action="append", metavar="RANKS",
                   help="also link the songs of these ranks into mp3_playlists/ (repeatable), e.g. --playlist S,A+")
    p.add_argument("--thumbnails", action="store_true", help="download the stream thumbnails")
    p.add_argument("--icloud", metavar="RANKS", help="copy the songs of these ranks, with covers, into mp3_playlists/icloud/")
    p.set_defaults(run=cmd_download)

    p = sub.add_parser("backup", help="copy db/, data/ and backlog.yaml into the backup folder",
                       description="Copy db/, data/ and backlog.yaml into <backup_dir>/YYYY-MM-DD/ "
                                   "(backup_dir in config.local.yaml).")
    p.set_defaults(run=cmd_backup)

    p = sub.add_parser("studio", help="start studio, the local web app (127.0.0.1 only)",
                       description="Start the studio server on 127.0.0.1. Open the address it prints in Firefox.")
    p.add_argument("--port", type=int, default=8765, help="default: 8765")
    p.set_defaults(run=cmd_studio)

    p = sub.add_parser("work", help="start a ranking session: alarm, pick a stream, studio opens on it",
                       description="Play the alarm, list the drafts in progress and the backlog streams left to "
                                   "rank, then start studio (unless it is running) and open Firefox on the pick. "
                                   "A backlog stream becomes a draft first (title and date shown for a check).")
    p.add_argument("--mute", action="store_true", help="no alarm")
    p.add_argument("--no-browser", dest="browser", action="store_false", help="print the address, don't open Firefox")
    p.add_argument("--port", type=int, default=8765, help="default: 8765")
    p.set_defaults(run=cmd_work)

    p = sub.add_parser("new", help="create a draft from a stream's video URL(s)",
                       description="Create a draft in db/ from a stream's video URLs (one per part, in order), "
                                   "like Start in studio: the title is the backlog's or yt-dlp's, the date the day "
                                   "the stream started (yt-dlp); both are shown for a check unless given.")
    p.add_argument("urls", nargs="+", metavar="url", help="a YouTube or Twitch video URL, one per part")
    p.add_argument("--title", help="the title (default: the backlog entry's, else yt-dlp's)")
    p.add_argument("--date", metavar="YYYY-MM-DD", help="the day the stream started (default: from yt-dlp)")
    p.add_argument("--public", action="store_true", help="a public stream (default: as in the backlog entry)")
    p.add_argument("--port", type=int, default=8765, help=argparse.SUPPRESS)  # a running studio logs it
    p.set_defaults(run=cmd_new)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except KeyboardInterrupt:
        print("\n" + fail("interrupted"), file=sys.stderr)
        return 130
    except SystemExit as e:
        if isinstance(e.code, str):
            print(fail(e.code), file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
