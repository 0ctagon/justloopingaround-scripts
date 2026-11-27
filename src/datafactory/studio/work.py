"""``datafactory work`` (replaces GO.bat) and ``datafactory new``.

``work`` plays the alarm, lists the drafts in progress and the backlog streams left to rank,
starts studio (unless it runs already) and opens Firefox on the pick; the alarm stops once studio
is up. A backlog pick becomes a
draft first, like **Start** on the overview: the title and the date are shown for a check, since
the file name comes from them. ``new`` does that for any URL.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from datafactory import backup, build, config, model, term
from datafactory.studio import server
from datafactory.studio.store import Broken, Paths, Store
from datafactory.term import fail, ok, paint, warn

ALARM = config.ROOT / "assets" / "alarm_cut.mp3"
PLAYERS = (  # tried in this order; the first one installed plays the alarm
    ("ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"),
    ("pw-play",),
)
BROWSER = ("firefox", "--new-tab")  # Twitch only plays in Firefox here (Chromium has no H.264)
WAIT_SERVER = 15  # seconds studio may take to start before the browser opens anyway

Ask = Callable[[str], str]


# --- alarm, browser ---------------------------------------------------------------------


def alarm_command(path: Path, which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    """The command that plays ``path`` with the first player installed, or None."""
    for player in PLAYERS:
        if which(player[0]):
            return [*player, str(path)]
    return None


def play_alarm(path: Path = ALARM) -> tuple[str, subprocess.Popen | None]:
    """Start the alarm in the background. Returns (a message to print, the player's process)."""
    if not path.is_file():
        return warn(f"no alarm: {config.rel(path)} is missing"), None
    command = alarm_command(path)
    if command is None:
        return warn(f"no alarm: neither {' nor '.join(p[0] for p in PLAYERS)} is installed"), None
    # same process group: Ctrl+C in this terminal stops it too
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return ok(f"alarm playing until studio is up ({command[0]})") + paint("  --mute skips it", "grey"), proc


def stop_alarm(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()


def open_browser(url: str) -> None:
    """Open ``url`` in a new Firefox tab (in its own session: stopping studio leaves it open)."""
    if shutil.which(BROWSER[0]):
        subprocess.Popen([*BROWSER, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        webbrowser.open_new_tab(url)


def when_up(port: int, then: Callable[[], None]) -> None:
    """Run ``then`` once studio answers (in a thread, while the server starts)."""
    def wait() -> None:
        end = time.monotonic() + WAIT_SERVER
        while not server.port_in_use(port) and time.monotonic() < end:
            time.sleep(0.1)
        then()

    threading.Thread(target=wait, daemon=True).start()


# --- a running studio -------------------------------------------------------------------


def base_url(port: int) -> str:
    return f"http://localhost:{port}"


def is_studio(port: int) -> bool:
    """True when studio answers on the port (not another program)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/constants", timeout=3) as r:
            return "ranks" in json.load(r)
    except (OSError, ValueError):
        return False


def post_stream(port: int, body: dict) -> str:
    """Create a draft through the running studio (so its feed lists it). Returns its ID.
    ValueError / FileExistsError with studio's message, as new_stream() raises them."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/streams", data=json.dumps(body).encode(),
                                     headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as r:
            return json.load(r)["id"]
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("detail")
        except ValueError:
            detail = None
        message = detail if isinstance(detail, str) else f"studio answered HTTP {e.code}"
        raise (FileExistsError if e.code == 409 else ValueError)(message) from None


# --- the picker -------------------------------------------------------------------------


@dataclass
class Choice:
    title: str
    detail: str
    sid: str | None = None  # a draft
    entry: dict | None = None  # a backlog entry left to rank


def ago(when: dt.datetime, now: dt.datetime | None = None) -> str:
    minutes = round(((now or dt.datetime.now()) - when).total_seconds() / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{round(minutes / 60)} h ago"
    return f"{round(minutes / 1440)} days ago"


def choices(store: Store) -> tuple[list[Choice], list[Choice]]:
    """(drafts, most recently edited first; backlog streams left to rank, in file order)."""
    streams, drafts = [], []
    for sid in store.ids():
        try:
            stream = store.read(sid)[0]
        except Broken:
            continue
        streams.append((sid, stream))
        if stream.get("draft"):
            todo = model.completeness(stream)
            edited = dt.datetime.fromtimestamp(store.path(sid).stat().st_mtime)
            n = len(todo["songs"])
            detail = (f"{stream.get('date') or ''} · {n} song{'s' if n != 1 else ''} · {todo['percent']}% "
                      f"· edited {ago(edited)}")
            drafts.append((edited, Choice(str(stream.get("title") or sid), detail.strip(" ·"), sid=sid)))
    drafts.sort(key=lambda d: d[0], reverse=True)
    try:
        backlog = store.backlog()
    except Broken as e:
        print(warn(f"backlog not listed: {e}"))
        backlog = []
    left = []
    for entry in build.backlog_left(backlog, streams):
        videos = [v for v in map(model.parse_video_url, entry.get("urls") or []) if v]
        detail = " · ".join(filter(None, (videos[0].platform if videos else "no video URL",
                                          f"{len(videos)} parts" if len(videos) > 1 else None,
                                          "public" if entry.get("public") else None)))
        left.append(Choice(str(entry.get("title") or "(no title)"), detail, entry=entry))
    return [c for _, c in drafts], left


def show(drafts: list[Choice], left: list[Choice]) -> None:
    width = min(max((len(c.title) for c in drafts + left), default=0), 48)
    n = 0
    for label, group in (("drafts in progress", drafts), (f"backlog: {len(left)} to rank", left)):
        if not group:
            continue
        print(term.rule(label, "cyan"))
        for c in group:
            n += 1
            title = c.title if len(c.title) <= width else c.title[:width - 1] + "…"
            print(f"  {paint(f'{n:>3}', 'bold')}  {title.ljust(width)}  {paint(c.detail, 'grey')}")


def pick(drafts: list[Choice], left: list[Choice], ask: Ask = term.ask) -> Choice | None:
    """The chosen stream, or None for the overview (Enter, or no input)."""
    every = drafts + left
    if not every:
        print(paint("No draft in progress and nothing left in the backlog: opening the overview.", "grey"))
        return None
    show(drafts, left)
    while True:
        try:
            answer = ask(paint(f"Stream number (1–{len(every)}), or Enter for the overview: ", "bold")).strip()
        except EOFError:
            print()
            return None
        if not answer:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(every):
            return every[int(answer) - 1]
        print(fail(f"{answer!r}: type a number from 1 to {len(every)}, or just Enter"))


# --- a new draft ------------------------------------------------------------------------


def draft_details(store: Store, urls: list[str], title: str | None, date: str | None, public: bool | None,
                  tz: dt.tzinfo | None, ask: Ask | None = term.ask) -> dict:
    """The fields of a new draft, as Start's dialog has them: the title (given, else the backlog
    entry's, else yt-dlp's) and the date (given, else the day the stream started, from yt-dlp).
    With ``ask``, each one not given is shown for a check (Enter keeps it). Raises ValueError /
    FileExistsError like new_stream()."""
    check_title, check_date = ask is not None and not title, ask is not None and not date
    urls = server.canonical_urls(urls)
    if used := server.stream_using(store, urls):
        raise FileExistsError(f"already in db/{used}.yaml")
    try:
        entry = server.backlog_entry(store.backlog(), urls) or {}
    except Broken:
        entry = {}
    title = model.tidy(title or "") or model.tidy(str(entry.get("title") or "")) or None
    if public is None:
        public = bool(entry.get("public"))
    info = None
    if not date or not title:
        term.status(paint(f"  asking yt-dlp about {urls[0]} …", "grey"))
        try:
            info = build.video_info(urls[0], tz)
        except RuntimeError as e:
            term.done(warn(f"yt-dlp couldn't read {urls[0]}: {e}"))
        else:
            when = (f"started {info['date']} in {info['timezone']}" if info.get("timezone") else
                    f"uploaded {info['date']} (no stream_timezone in config.local.yaml: the day it started can differ)")
            length = f" · {term_clock(info['duration'])}" if info.get("duration") else ""
            term.done(ok(f"yt-dlp: {info.get('title')} · {when}{length}"))
    title = title or (model.tidy(info["title"]) if info and info.get("title") else None)
    date = date or (info["date"] if info else None)
    if check_title:
        title = asked(ask, "title", title, lambda v: model.tidy(v) or None)
    if check_date:
        date = asked(ask, "date (the day the stream started)", date, iso_date)
    if not title:
        raise ValueError("no title: give it with --title")
    if not date or iso_date(date) is None:
        raise ValueError(f"not a date (YYYY-MM-DD): {date or '(empty)'}")
    return {"urls": urls, "title": title, "date": date, "public": public}


def term_clock(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def iso_date(value: str) -> str | None:
    try:
        return dt.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def asked(ask: Ask, label: str, default: str | None, parse: Callable[[str], str | None]) -> str | None:
    """Ask for a value; Enter keeps ``default``. Asks again until ``parse`` accepts it."""
    while True:
        hint = f" [{default}]" if default else ""
        try:
            answer = ask(f"  {label}{paint(hint, 'grey')}: ").strip()
        except EOFError:
            print()
            return default
        if not answer:
            if default:
                return default
            print(fail(f"no {label.split(' ')[0]} yet: type it"))
            continue
        value = parse(answer)
        if value is not None:
            return value
        print(fail(f"{answer!r}: not a {label.split(' ')[0]} (a date is YYYY-MM-DD)"))


def create(store: Store, details: dict, port: int | None, feed=None) -> str:
    """Create the draft: through studio when it runs on ``port`` (its feed lists it), else
    directly (written to ``feed`` when given). Returns its ID."""
    if port is not None and is_studio(port):
        return post_stream(port, details)
    sid, record = server.new_stream(store, details["urls"], details["title"], details["date"], details["public"],
                                    tz=None)
    if feed is not None:
        feed.write(sid, [server.created(record)])
    return sid


# --- the commands -----------------------------------------------------------------------


def zone() -> dt.tzinfo | None:
    try:
        return config.timezone(config.load())
    except ValueError as e:
        raise SystemExit(str(e)) from None


def work(port: int, mute: bool, browser: bool, ask: Ask = term.ask) -> int:
    alarm = None
    if not mute:
        message, alarm = play_alarm()
        print(message)
    try:
        return _work(port, browser, ask, alarm)
    finally:
        stop_alarm(alarm)  # studio stopped, or never started


def _work(port: int, browser: bool, ask: Ask, alarm: subprocess.Popen | None) -> int:
    message = backup.age_warning(config.load())
    if message:
        print(warn(message))
    running = server.port_in_use(port)
    if running and not is_studio(port):
        print(fail(f"port {port} is used by another program: try --port {port + 1}"))
        return 1
    app = None if running else server.create_app(echo=True)
    store = app.state.store if app else Store(Paths.default())
    drafts, left = choices(store)
    choice = pick(drafts, left, ask)
    path = "/"
    if choice and choice.sid:
        path = f"/stream/{choice.sid}"
    elif choice and choice.entry:
        print(paint(f"New draft: {choice.title}", "bold"))
        try:
            details = draft_details(store, choice.entry.get("urls") or [], None, None, None, zone(), ask)
            sid = create(store, details, port if running else None, None if running else app.state.feed)
        except (ValueError, FileExistsError) as e:
            print(fail(str(e)))
            print(paint("Opening the overview instead: Start there shows the same dialog.", "grey"))
        else:
            print(ok(f"created db/{sid}.yaml (draft)"))
            path = f"/stream/{sid}"
    url = base_url(port) + path
    if running:
        if browser:
            open_browser(url)
        print(ok(f"studio is already running: {url}") + (paint("  (opened in Firefox)", "grey") if browser else ""))
        return 0

    def up() -> None:
        stop_alarm(alarm)
        if browser:
            open_browser(url)

    when_up(port, up)
    print(ok(f"studio: {url}") + paint("  (Ctrl+C stops it)", "grey"))
    print(paint(f"Every change is printed below and kept in {config.rel(store.paths.log)}/.", "grey"), flush=True)
    server.run(port, app)
    return 0


def new(urls: list[str], title: str | None, date: str | None, public: bool | None, port: int,
        ask: Ask | None = term.ask) -> int:
    store = Store(Paths.default())
    try:
        details = draft_details(store, urls, title, date, public, zone(), ask)
        sid = create(store, details, port)
    except (ValueError, FileExistsError) as e:
        raise SystemExit(str(e)) from None
    print(ok(f"created db/{sid}.yaml (draft)"))
    print(paint("  open it in studio: ", "grey") + f"{base_url(port)}/stream/{sid}"
          + paint("  (uv run datafactory studio, if it isn't running)", "grey"))
    return 0
