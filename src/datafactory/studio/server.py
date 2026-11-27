"""The studio API, served with the pages on 127.0.0.1 only.

Run with ``datafactory studio`` (or ``datafactory work``). Every stream response carries the
file's hash; a save sends it back, and gets 409 if the file changed on disk meanwhile. What each
save changes goes to the feed (feed.py). The action buttons run the CLI commands (actions.py).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import socket
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Body, FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from datafactory import backup, build, check, config, deploy, ids, model
from datafactory.studio.actions import Actions, Busy, Job, cli_command
from datafactory.studio.feed import Feed, changes
from datafactory.studio.store import Broken, Conflict, Paths, Store, from_json

HOST = "127.0.0.1"
PORT = 8765
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
STATIC = Path(__file__).parent / "static"
_RANK_COLORS = re.compile(r"const rankColors = \{(.*?)\};", re.S)
_COLOR_PAIR = re.compile(r'"([^"]+)":\s*\[\s*"(#[0-9A-Fa-f]{3,8})",\s*"(#[0-9A-Fa-f]{3,8})"\s*\]')


def rank_colors(settings: dict) -> dict[str, str]:
    """The website's rank colors (``rankColors`` in its looper.js; the second color of each pair
    is the main one), so the rank buttons look like the site. {} without the clone."""
    try:
        text = (deploy.website(settings) / deploy.LOOPER).read_text(encoding="utf-8")
    except (deploy.DeployError, OSError):
        return {}
    m = _RANK_COLORS.search(text)
    return {rank: main for rank, _, main in _COLOR_PAIR.findall(m[1])} if m else {}


def issues(path: Path, stream: Any) -> list[dict]:
    """What ``check`` says about a stream file (drafts may miss fields), as JSON."""
    return [dataclasses.asdict(p) for p in check.problems(check.File(path, stream))]


def stream_response(store: Store, sid: str, stream: dict, h: str, **extra) -> JSONResponse:
    return JSONResponse(jsonable_encoder({
        "id": sid, "hash": h, "stream": stream,
        "issues": issues(store.path(sid), stream),
        "todo": model.completeness(stream),
        **extra,
    }))


def conflict(store: Store, sid: str, e: Conflict) -> JSONResponse:
    """409: the file changed on disk. The page then offers to reload it or to overwrite it."""
    body: dict[str, Any] = {"error": "conflict", "hash": e.current}
    if e.current is not None:
        try:
            body["stream"] = store.read(sid)[0]
        except Broken as b:
            body["broken"] = str(b)
    return JSONResponse(jsonable_encoder(body), status_code=409)


def overview(store: Store, settings: dict) -> dict:
    """Everything the overview page shows."""
    streams, broken = [], []
    for sid in store.ids():
        try:
            streams.append((sid, store.read(sid)[0]))
        except Broken as e:
            broken.append({"id": sid, "error": str(e)})
    errors = {sid: sum(p["level"] == "error" for p in issues(store.path(sid), s)) for sid, s in streams}
    published = [(sid, s) for sid, s in streams if not s.get("draft") and not errors[sid]]
    try:
        backlog, backlog_error = store.backlog(), None
    except Broken as e:
        backlog, backlog_error = [], str(e)
    stats = build.stats(build.albums(published, store.thumbnails()), backlog, streams)

    drafts = []
    for sid, s in streams:
        if s.get("draft"):
            todo = model.completeness(s)
            mtime = store.path(sid).stat().st_mtime
            drafts.append({"id": sid, "title": s.get("title"), "date": s.get("date"),
                           "songs": len(todo["songs"]), "complete": todo["complete"], "percent": todo["percent"],
                           "errors": errors[sid], "edited": dt.datetime.fromtimestamp(mtime).isoformat(timespec="seconds")})
    ranked = [{"id": sid, "title": s.get("title"), "date": s.get("date"), "ranked": s.get("ranked"),
               "platform": model.platform_of(s), "public": s.get("public", False),
               "songs": len(s.get("songs") or []),
               "names": [str(x.get("name")) for x in s.get("songs") or [] if isinstance(x, dict)],
               "errors": errors[sid]}
              for sid, s in streams if not s.get("draft")]
    left = {id(e) for e in build.backlog_left(backlog, streams)}  # not started, not skipped
    entries = [(i, e) for i, e in enumerate(backlog) if isinstance(e, dict)]
    last = backup.last(settings)
    return {
        "counts": {"streams": stats["streams"], "songs": stats["songs"], "music": stats["music"],
                   "drafts": len(drafts), "errors": sum(1 for n in errors.values() if n), "broken": len(broken)},
        "estimate": dict(zip(("streams", "songs", "seconds"), stats["backlog"])),
        "backup": {"last": last, "warning": backup.age_warning(settings)},
        "backlog": [{"index": i, **e} for i, e in entries if id(e) in left],
        "skipped": [{"index": i, **e} for i, e in entries if e.get("skip")],
        "drafts": drafts,
        "ranked": ranked,
        "broken": broken,
        "backlog_error": backlog_error,
    }


# --- new streams and the backlog ------------------------------------------------------


def video_ids(urls: Any) -> set[str]:
    return {v.id for v in map(model.parse_video_url, urls if isinstance(urls, list) else []) if v}


def canonical_urls(urls: Any) -> list[str]:
    """The canonical URLs of 1+ videos of one platform, each once. ValueError otherwise."""
    if not isinstance(urls, list) or not urls:
        raise ValueError("give at least one video URL")
    videos: list[model.Video] = []
    for url in urls:
        video = model.parse_video_url(url)
        if video is None:
            raise ValueError(f"not a YouTube or Twitch video URL: {url}")
        if any(v.id == video.id for v in videos):
            raise ValueError(f"the same video twice: {url}")
        videos.append(video)
    if len({v.platform for v in videos}) > 1:
        raise ValueError("every part must be on the same platform")
    return [model.video_url(v.platform, v.id) for v in videos]


def stream_using(store: Store, urls: list[str]) -> str | None:
    """The ID of a db/ stream that has one of these videos, or None."""
    wanted = video_ids(urls)
    for sid in store.ids():
        try:
            if video_ids(store.read(sid)[0].get("urls")) & wanted:
                return sid
        except (Broken, KeyError, AttributeError):
            continue
    return None


def backlog_entry(backlog: list, urls: list[str]) -> dict | None:
    """The backlog entry that has one of these videos, or None."""
    wanted = video_ids(urls)
    return next((e for e in backlog if isinstance(e, dict) and video_ids(e.get("urls")) & wanted), None)


def new_stream(store: Store, urls: Any, title: str | None = None, date: str | None = None,
               public: bool | None = None, today: dt.date | None = None,
               tz: dt.tzinfo | None = None) -> tuple[str, dict]:
    """Start a stream: a draft file for 1+ video URLs, ``ranked`` today. The
    title is the one given, else its backlog entry's, else yt-dlp's; the date the one given, else
    the day the stream started in ``tz`` (yt-dlp; ``build.video_info``); ``public`` the one given, else its backlog entry's. Returns (ID, record). Raises
    ValueError (bad input, yt-dlp failed) or FileExistsError (a db/ stream has one of the videos,
    or the file exists)."""
    urls = canonical_urls(urls)
    if used := stream_using(store, urls):
        raise FileExistsError(f"already in db/{used}.yaml")
    try:
        entry = backlog_entry(store.backlog(), urls) or {}
    except Broken:
        entry = {}
    title = model.tidy(title or "") or model.tidy(str(entry.get("title") or ""))
    day = (date or "").strip()
    if not title or not day:
        try:
            info = build.video_info(urls[0], tz)
        except RuntimeError as e:
            raise ValueError(f"yt-dlp couldn't read {urls[0]} ({e}): give the title and date by hand") from None
        title = title or model.tidy(info["title"] or "")
        day = day or info["date"] or ""
    if not title:
        raise ValueError("no title")
    try:
        day = dt.date.fromisoformat(day)
    except ValueError:
        raise ValueError(f"not a date (YYYY-MM-DD): {day or '(empty)'}") from None
    record: dict[str, Any] = {"title": title, "date": day, "ranked": today or dt.date.today(), "urls": urls}
    if entry.get("public") if public is None else public:
        record["public"] = True
    record.update(draft=True, songs=[])
    sid = ids.stream_id(day, title)
    try:
        store.save(sid, record, None)
    except Conflict:
        raise FileExistsError(f"db/{sid}.yaml exists already") from None
    return sid, record


def created(record: dict) -> str:
    """The feed line of a new draft."""
    parts = len(record["urls"])
    return f"created as a draft: {record['title']}, {record['date']}" + (f", {parts} parts" if parts > 1 else "")


def translations(store: Store, field: str, fr: str) -> list[str]:
    """The EN texts used before with this FR text (same text, ignoring case and spaces at the
    ends) in a {fr, en} field (genre, free tempo text), most used first."""
    key = fr.strip().casefold()
    counts: Counter[str] = Counter()
    if not key:
        return []
    for sid in store.ids():
        try:
            songs = store.read(sid)[0].get("songs")
        except (Broken, KeyError, AttributeError):
            continue
        for song in songs if isinstance(songs, list) else []:
            value = song.get(field) if isinstance(song, dict) else None
            if not isinstance(value, dict):
                continue
            fr_, en = value.get("fr"), value.get("en")
            if isinstance(fr_, str) and isinstance(en, str) and en.strip() and fr_.strip().casefold() == key:
                counts[en.strip()] += 1
    return [en for en, _ in counts.most_common()]


def create_app(store: Store | None = None, today: Callable[[], dt.date] = dt.date.today,
               settings: Callable[[], dict] = config.load, echo: bool = False,
               root: Path = config.ROOT, command: Callable[[tuple[str, ...]], list[str]] = cli_command) -> FastAPI:
    """echo: also print the feed of changes (in the terminal running studio). The actions run
    ``command`` in ``root`` (tests: a harmless command in a temporary folder)."""
    store = store or Store(Paths.default())
    feed = Feed(store.paths.log, echo)

    def logged(job: Job) -> None:
        """Actions that write files go to the feed (check writes nothing)."""
        if job.name != "check":
            feed.write(job.command, [f"done in {job.seconds:g} s" if job.exit == 0 else
                                     f"stopped (exit {job.exit}) after {job.seconds:g} s: its output is in the "
                                     f"overview's log panel"])

    actions = Actions(root, command, logged)
    app = FastAPI(title="studio", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.feed = store, feed  # datafactory work creates a draft before serving

    @app.middleware("http")
    async def local_only(request, call_next):
        """Answer only pages of studio itself: no other host name (DNS rebinding), and no
        changes requested by a page from another site."""
        host = urllib.parse.urlsplit(f"//{request.headers.get('host', '')}").hostname
        if host not in LOCAL_NAMES:
            return PlainTextResponse("studio only answers on localhost", status_code=403)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin and urllib.parse.urlsplit(origin).hostname not in LOCAL_NAMES:
            return PlainTextResponse("not from studio", status_code=403)
        return await call_next(request)

    def zone() -> dt.tzinfo | None:
        try:
            return config.timezone(settings())
        except ValueError as e:
            raise HTTPException(500, str(e)) from None

    def read(sid: str) -> tuple[dict, str]:
        try:
            return store.read(sid)
        except KeyError:
            raise HTTPException(404, f"no stream {sid}") from None
        except Broken as e:
            raise HTTPException(422, f"{sid}.yaml: {e}") from None

    @app.get("/api/constants")
    def get_constants():
        """What the forms offer: the ranks and tempos of model.py, and the site's rank colors."""
        return {"ranks": model.RANKS, "tempos": model.TEMPOS, "colors": rank_colors(settings())}

    @app.get("/api/meta")
    def get_meta(url: str):
        """A video URL checked before it becomes a part: its platform, ID and canonical URL, plus
        what yt-dlp says about it (title, date, duration), or yt-dlp's error."""
        video = model.parse_video_url(url)
        if video is None:
            raise HTTPException(422, "not a YouTube or Twitch video URL")
        canonical = model.video_url(video.platform, video.id)
        try:
            info, error = build.video_info(canonical, zone()), None
        except RuntimeError as e:
            info, error = None, str(e)
        return {"platform": video.platform, "id": video.id, "url": canonical, "info": info, "error": error}

    @app.get("/stream/{sid}")
    def stream_page(sid: str):
        return FileResponse(STATIC / "stream.html")

    @app.get("/changes")
    def changes_page():
        return FileResponse(STATIC / "changes.html")

    @app.get("/api/feed")
    def get_feed(session: str | None = None, since: int = 0):
        """The feed of changes: a session's lines (this session by default), from line ``since`` on."""
        name = session or feed.session
        try:
            entries = feed.entries(name)
        except KeyError:
            raise HTTPException(404, f"no studio session {name}") from None
        return {"current": feed.session, "sessions": feed.sessions(), "session": name,
                "count": len(entries), "entries": entries[max(since, 0):]}

    @app.get("/api/overview")
    def get_overview():
        return JSONResponse(jsonable_encoder(overview(store, settings())))

    @app.get("/api/streams/{sid}")
    def get_stream(sid: str):
        stream, h = read(sid)
        return stream_response(store, sid, stream, h)

    @app.put("/api/streams/{sid}")
    def put_stream(sid: str, base: str | None = Body(...), stream: dict = Body(...)):
        """Save the whole stream. Fills ``ranked`` once a song is complete."""
        try:
            exists = store.exists(sid)
        except KeyError:
            exists = False
        if not exists:
            raise HTTPException(404, f"no stream {sid}")
        record = from_json(stream)
        filled = model.fill_ranked(record, today())
        try:
            old = store.read(sid)[0]
        except (Broken, KeyError):
            old = None
        try:
            h, written = store.save(sid, record, base)
        except Conflict as e:
            feed.write(sid, ["not saved: the file changed outside studio (the page asks which version to keep)"])
            return conflict(store, sid, e)
        if written:
            feed.write(sid, changes(old, record) or ["rewritten in the canonical layout (no value changed)"])
        return stream_response(store, sid, record, h, saved=written, filled_ranked=filled)

    @app.post("/api/streams/{sid}/done")
    def done(sid: str, base: str = Body(..., embed=True)):
        """Strict validation, then ``draft`` cleared. 422 with the problems if anything is missing."""
        stream, h = read(sid)
        if h != base:
            return conflict(store, sid, Conflict(h))
        final = {k: v for k, v in stream.items() if k != "draft"}
        errors = [p for p in issues(store.path(sid), final) if p["level"] == "error"]
        if errors:
            feed.write(sid, [f"Done refused: {len(errors)} things to fix first"])
            return JSONResponse(jsonable_encoder({"error": "incomplete", "issues": errors}), status_code=422)
        try:
            h, _ = store.save(sid, final, base)
        except Conflict as e:
            return conflict(store, sid, e)
        feed.write(sid, ["Done: no longer a draft (on the site after the next build and deploy)"])
        return stream_response(store, sid, final, h, saved=True)

    @app.post("/api/streams")
    def create_stream(urls: list[str] = Body(...), title: str | None = Body(None), date: str | None = Body(None),
                      public: bool | None = Body(None)):
        """Start: a draft file for the URLs (title and date from yt-dlp when not given). Returns its ID."""
        try:
            sid, record = new_stream(store, urls, title, date, public, today(), zone())
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        except FileExistsError as e:
            raise HTTPException(409, str(e)) from None
        feed.write(sid, [created(record)])
        return {"id": sid}

    @app.delete("/api/streams/{sid}")
    def delete_stream(sid: str):
        """Delete a draft; a ranked stream is never deleted here. Its last version stays in the history."""
        stream, _ = read(sid)
        if not isinstance(stream, dict) or stream.get("draft") is not True:
            raise HTTPException(409, "only a draft can be deleted in studio")
        kept = store.delete(sid)
        feed.write(sid, [f"draft deleted (its last version is in {config.rel(kept)})"])
        return {"kept": config.rel(kept)}

    @app.get("/api/translate")
    def translate(field: Literal["genre", "tempo"], fr: str = ""):
        """The known EN translations of a FR genre or free tempo text, most used first."""
        return {"en": translations(store, field, fr)}

    def read_backlog() -> list:
        try:
            return store.backlog()
        except Broken as e:
            raise HTTPException(422, f"{e}: fix it in VS Code first") from None

    @app.post("/api/backlog")
    def add_to_backlog(urls: list[str] = Body(...), title: str = Body(...), public: bool = Body(False)):
        """Add a stream to rank at the end of backlog.yaml."""
        try:
            urls = canonical_urls(urls)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        title = model.tidy(title)
        if not title:
            raise HTTPException(422, "no title")
        if used := stream_using(store, urls):
            raise HTTPException(409, f"already in db/{used}.yaml")
        backlog = read_backlog()
        if entry := backlog_entry(backlog, urls):
            raise HTTPException(409, f"already in the backlog: {entry.get('title')}")
        entry = {"title": title, "urls": urls, **({"public": True} if public else {})}
        store.save_backlog([*backlog, entry])
        feed.write(store.paths.backlog.name, [f"added: {title} ({', '.join(urls)})" + (", public" if public else "")])
        return entry

    @app.post("/api/backlog/skip")
    def skip_backlog(url: str = Body(...), skip: bool = Body(...), reason: str = Body("")):
        """Skip a backlog entry (it then never counts as left to rank), with a reason; or un-skip it."""
        backlog = read_backlog()
        entry = backlog_entry(backlog, [url])
        if entry is None:
            raise HTTPException(404, f"no backlog entry has {url}")
        reason = model.tidy(reason)
        if skip:
            entry["skip"] = reason or True
        else:
            entry.pop("skip", None)
        store.save_backlog(backlog)
        feed.write(store.paths.backlog.name, [f"{entry.get('title')}: " + (
            f"skipped ({reason})" if skip and reason else "skipped" if skip else "un-skipped")])
        return entry

    @app.post("/api/actions/{name}")
    def run_action(name: str):
        """Start check, build, deploy, uploaded (deploy --uploaded), backup or plots. 409 while
        another one runs. The output comes with GET /api/actions."""
        try:
            job = actions.start(name)
        except KeyError:
            raise HTTPException(404, f"no action {name}") from None
        except Busy as e:
            raise HTTPException(409, f"{e} is still running: wait for it to end") from None
        return job.view()

    @app.get("/api/actions")
    def get_actions(since: int = 0):
        """The running or last action with its output from line ``since`` on, and what the
        upload dialog says: when dist/ was prepared and when the last upload was recorded."""
        dist = root / "dist"
        try:
            recorded = deploy.load_uploaded(root / deploy.UPLOADED.relative_to(config.ROOT))
        except (OSError, ValueError, KeyError):
            recorded = None
        return {"job": actions.job.view(since) if actions.job else None,
                "dist": dt.datetime.fromtimestamp(dist.stat().st_mtime).isoformat(timespec="seconds")
                if dist.is_dir() else None,
                "uploaded": recorded[1] if recorded else None}

    if STATIC.is_dir():
        app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


def port_in_use(port: int, host: str = HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) == 0


def run(port: int = PORT, app: FastAPI | None = None) -> None:
    import uvicorn

    uvicorn.run(app or create_app(echo=True), host=HOST, port=port, log_level="warning")
