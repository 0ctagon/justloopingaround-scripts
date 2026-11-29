"""``datafactory deploy``: dist/, the site as it goes on the server.

dist/ is the website clone (without .git, other dot files and README.md), with
its pages rendered from ``templates/`` and the texts of ``text/<language>.yaml``
(the templates and texts themselves stay out), ``js/looper.js`` pointed at the
DB file, ``out/db.json`` at that path, and the plots in ``img/stats/``. Each
page links to the site's files with their versions (``?v=``), and looper.js to
the DB with its version, so browsers fetch a file again as soon as it changes. The
upload is manual: deploy lists the files that differ from what is on the
server, and ``deploy --uploaded`` records dist/ as uploaded, so that the next
deploy lists only what changed since.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html.parser
import json
import os
import posixpath
import re
import runpy
import shutil
import traceback
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import jinja2
import yaml

from datafactory import config, model

LOOPER = "js/looper.js"
STATS = "img/stats"
DB_URL = 'const dbUrl = "";'  # in js/looper.js, filled in here
UPLOADED = config.OUT / "deployed.json"  # dist/ as recorded by deploy --uploaded
TEMPLATES = "templates"  # in the website clone: one template per page
TEXTS = "text"  # in the website clone: <language>.yaml, the texts of the pages in that language


class DeployError(Exception):
    pass


class PageError(DeployError):
    """The website's pages can't be rendered: one line per problem."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


# --- inputs -----------------------------------------------------------------------------


def db_location(settings: dict) -> str:
    """Where the site reads its DB: a path from the site root, set as ``database`` in the
    Python file that ``db_location`` (config.local.yaml) names."""
    file = config.path(settings, "db_location")
    help_ = "db_location in config.local.yaml names a Python file that sets database = <DB file path from the site root>"
    if file is None or not file.is_file():
        raise DeployError(help_)
    value = runpy.run_path(str(file)).get("database")
    if not isinstance(value, str) or not value or value.startswith("/") or ".." in Path(value).parts:
        raise DeployError(f"{config.rel(file)}: no valid database. {help_}")
    return value


def website(settings: dict) -> Path:
    folder = config.path(settings, "website")
    if folder is None or not (folder / LOOPER).is_file():
        raise DeployError("website in config.local.yaml must be the website clone (with js/looper.js)")
    return folder


_RANK_COLORS = re.compile(r"const rankColors = \{(.*?)\};", re.S)
_COLOR_PAIR = re.compile(r'"([^"]+)":\s*\[\s*"(#[0-9A-Fa-f]{6})",\s*"(#[0-9A-Fa-f]{6})"\s*\]')


def rank_colors(settings: dict) -> dict[str, str]:
    """The site's rank colors, used by the terminal, studio and the plots: ``rankColors`` in the
    clone's looper.js, rank -> the main color of its pair (the second), as ``#RRGGBB``."""
    text = (website(settings) / LOOPER).read_text(encoding="utf-8")
    m = _RANK_COLORS.search(text)
    colors = {rank: main for rank, _, main in _COLOR_PAIR.findall(m[1])} if m else {}
    missing = [rank for rank in model.RANKS if rank not in colors]
    if missing:
        raise DeployError(f"rankColors in {LOOPER} of the website clone has no #RRGGBB pair for {', '.join(missing)}")
    return colors


def site_files(root: Path, skip_root: tuple[str, ...] = ("README.md",)) -> list[str]:
    """The files of a copy of the site, as relative POSIX paths, sorted. Dot files and dot
    folders are left out (``.git``, ``.htaccess``: never part of an upload)."""
    out = []
    for parent, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            rel = (Path(parent) / name).relative_to(root).as_posix()
            if rel not in skip_root:
                out.append(rel)
    return sorted(out)


def website_files(site: Path) -> list[str]:
    """The files of the website clone that go into dist/ as they are: not the templates and texts."""
    return [rel for rel in site_files(site) if rel.split("/")[0] not in (TEMPLATES, TEXTS)]


# --- checks -----------------------------------------------------------------------------

_OBJECT = re.compile(r"\{[^{}]*\}")  # an innermost {...}: the entries of hallOfFameCategories, jukeboxSongsList
_STRING = r'"((?:[^"\\]|\\.)*)"'
_ID = re.compile(r"\b(id|albumId)\s*:\s*" + _STRING)
_NAME = re.compile(r"\b(overlayName|name)\s*:\s*" + _STRING)
# the song named in an entry: a hall of fame entry ({id, name, overlayName}) shows `name` and opens
# the stream on the song `overlayName` (no overlayName: the whole stream); a song ({albumId, name}) is `name`
_SONG_FIELD = {"id": "overlayName", "albumId": "name"}


def _js_string(raw: str) -> str:
    return json.loads('"' + raw.replace("\\'", "'") + '"')


def stream_references(root: Path, files: list[str], albums: list[dict]) -> list[str]:
    """Streams and songs named in the site's scripts (hall of fame, the jukebox's first song)
    that the DB doesn't have: one line per problem, ``file:line: what``."""
    songs = {a["id"]: {s["name"] for s in a["songs"]} for a in albums}
    problems = []
    for rel in files:
        if not rel.endswith(".js"):
            continue
        text = (root / rel).read_text(encoding="utf-8")
        for obj in _OBJECT.finditer(text):
            ids = _ID.findall(obj.group())
            if not ids:
                continue
            where = f"{rel}:{text.count(chr(10), 0, obj.start()) + 1}"
            key, sid = ids[0][0], _js_string(ids[0][1])
            if sid not in songs:
                problems.append(f"{where}: no stream {sid}")
                continue
            name = dict(_NAME.findall(obj.group())).get(_SONG_FIELD[key])
            if name is not None and _js_string(name) not in songs[sid]:
                problems.append(f"{where}: no song {_js_string(name)!r} in {sid}")
    return problems


# --- pages ------------------------------------------------------------------------------


def _load_texts(site: Path, file: Path) -> dict:
    rel = file.relative_to(site).as_posix()
    try:
        texts = yaml.safe_load(file.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise PageError([f"{rel}: not valid YAML: {e}"]) from None
    if not isinstance(texts, dict):
        raise PageError([f"{rel}: must be a mapping of texts"])
    folder, pages = texts.get("folder"), texts.get("pages")
    problems = []
    if not isinstance(folder, str) or folder.startswith("/") or ".." in PurePosixPath(folder).parts:
        problems.append(f"{rel}: folder must be where these pages go in the site (. for its root)")
    if not isinstance(pages, list) or not all(isinstance(p, str) for p in pages):
        problems.append(f"{rel}: pages must list the pages in this language (templates/<page>.html)")
    else:
        problems += [f"{rel}: no {TEMPLATES}/{p}.html for the page {p}" for p in pages
                     if not (site / TEMPLATES / f"{p}.html").is_file()]
    if problems:
        raise PageError(problems)
    return texts


def text_problems(ref_name: str, ref: dict, name: str, other: dict, where: str = "") -> list[str]:
    """Every text file has the keys of the first one, in the same order: one line per difference."""
    problems = [f"{name} has no {where}{k} ({ref_name} has it)" for k in ref if k not in other]
    problems += [f"{ref_name} has no {where}{k} ({name} has it)" for k in other if k not in ref]
    a, b = [k for k in ref if k in other], [k for k in other if k in ref]
    if a != b:
        i = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
        problems.append(f"{name}: {where}{b[i]} comes where {ref_name} has {where}{a[i]} "
                        f"(the text files keep their keys in the same order)")
    for k in a:
        if isinstance(ref[k], dict) and isinstance(other[k], dict):
            problems += text_problems(ref_name, ref[k], name, other[k], f"{where}{k}.")
        elif isinstance(ref[k], dict) or isinstance(other[k], dict):
            problems.append(f"{name}: {where}{k} is {'not ' if isinstance(ref[k], dict) else ''}a group of texts "
                            f"as in {ref_name}")
    return problems


def _template_line(e: Exception, site: Path) -> str:
    if isinstance(e, jinja2.TemplateSyntaxError) and e.filename:
        return f"{Path(e.filename).relative_to(site).as_posix()}:{e.lineno}"
    templates = str(site / TEMPLATES)
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename.startswith(templates)]
    return f"{Path(frames[-1].filename).relative_to(site).as_posix()}:{frames[-1].lineno}" if frames else TEMPLATES


def render_pages(site: Path) -> dict[str, str]:
    """The website's pages, path in the site -> HTML: for each ``text/<language>.yaml``, every page it
    lists in ``pages`` rendered from ``templates/<page>.html`` into its ``folder``. A template gets
    ``t`` (the language's texts), ``p`` (the texts under the page's name, if any), ``page``, ``lang``,
    ``root`` (the way back to the site's root), ``folders`` (language -> its folder, as a URL prefix)
    and ``translated`` (the page exists in another language). No templates/ and no text/: no pages."""
    if not (site / TEMPLATES).is_dir() and not (site / TEXTS).is_dir():
        return {}
    files = sorted((site / TEXTS).glob("*.yaml"))
    if not (site / TEMPLATES).is_dir() or not files:
        raise PageError([f"the website clone needs both {TEMPLATES}/ and {TEXTS}/<language>.yaml for its pages"])
    names = {f.stem: f.relative_to(site).as_posix() for f in files}
    languages = {f.stem: _load_texts(site, f) for f in files}
    first = files[0].stem
    problems = [line for lang in languages if lang != first
                for line in text_problems(names[first], languages[first], names[lang], languages[lang])]
    if problems:
        raise PageError(problems)
    folders = {lang: "".join(f"{part}/" for part in PurePosixPath(t["folder"]).parts) for lang, t in languages.items()}
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(site / TEMPLATES), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    pages = {}
    for lang, t in languages.items():
        for page in t["pages"]:
            context = {"t": t, "page": page, "lang": lang, "root": "../" * folders[lang].count("/"),
                       "folders": folders,
                       "translated": any(page in o["pages"] for other, o in languages.items() if other != lang)}
            if isinstance(t.get(page), dict):
                context["p"] = t[page]
            try:
                pages[f"{folders[lang]}{page}.html"] = env.get_template(f"{page}.html").render(context)
            except jinja2.TemplateError as e:
                raise PageError([f"{_template_line(e, site)}: {e.message} (rendering {page} with {names[lang]})"]) \
                    from None
    return pages


# --- dist/ ------------------------------------------------------------------------------


def fill_db_url(looper_js: str, location: str) -> str:
    n = looper_js.count(DB_URL)
    if n != 1:
        raise DeployError(f"{LOOPER} must contain {DB_URL} exactly once (found {n})")
    encoded = base64.b64encode(location.encode("utf-8")).decode("ascii")
    return looper_js.replace(DB_URL, f'const dbUrl = "{encoded}", extractDb = atob;')


def version(path: Path) -> str:
    """A file's version in its address (``?v=``): the start of its SHA-256, so it changes with the file."""
    return _digest(path)[:8]


_LINK_ATTRIBUTES = ("src", "href")
_ATTRIBUTE = re.compile(r"""(\s*)([^\s"'<>/=]+)(?:(\s*=\s*)("[^"]*"|'[^']*'|[^\s"'=<>`]+))?""")


def _local_file(root: Path, page: str, link: str) -> str | None:
    """The file of the site a link of a page names, as a path from the site's root: only a relative
    link without query or fragment to a file that is not a page."""
    if not link or link.startswith(("/", "#")) or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", link) or any(
            c in link for c in "?#&\\"):
        return None
    rel = posixpath.normpath(posixpath.join(posixpath.dirname(page), link))
    if rel.startswith("../") or rel == ".." or rel.endswith(".html") or not (root / rel).is_file():
        return None
    return rel


class _Tags(html.parser.HTMLParser):
    """The start tags of a page as written, with where each starts (none from inside a script or a comment)."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags: list[tuple[tuple[int, int], str]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((self.getpos(), self.get_starttag_text()))

    handle_startendtag = handle_starttag


def version_links(root: Path, page: str, text: str, versions: dict[str, str]) -> str:
    """A page with ``?v=<version>`` after each ``src`` and ``href`` that names a file of the site
    (a script, the stylesheet, an image), so a browser fetches the file again once it changes and
    keeps its copy while it doesn't. ``versions`` caches each file's version."""
    parser = _Tags()
    parser.feed(text)
    parser.close()
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    out, done = [], 0
    for (line, column), tag in parser.tags:
        at = starts[line - 1] + column
        name_end = re.match(r"<[^\s/>]+", tag).end()
        pieces, pos = [tag[:name_end]], name_end
        while (m := _ATTRIBUTE.match(tag, pos)) and m.end() > pos:
            value = m[4]
            rel = None
            if value is not None and m[2].lower() in _LINK_ATTRIBUTES:
                quote = value[0] if value[0] in "\"'" else ""
                link = value[1:-1] if quote else value
                rel = _local_file(root, page, link)
            if rel is not None:
                if rel not in versions:
                    versions[rel] = version(root / rel)
                pieces.append(f"{m[1]}{m[2]}{m[3]}{quote}{link}?v={versions[rel]}{quote}")
            else:
                pieces.append(m.group())
            pos = m.end()
        pieces.append(tag[pos:])
        out += [text[done:at], "".join(pieces)]
        done = at + len(tag)
    return "".join(out) + text[done:]


def assemble(site: Path, files: list[str], pages: dict[str, str], dist: Path, location: str, db_json: Path,
             plots: list[Path]) -> None:
    """Write dist/ from scratch (in a temporary folder first, so a failure leaves the old one). The DB
    address in looper.js and the pages' links to the site's files carry the files' versions."""
    both = sorted(set(files) & set(pages))
    if both:
        raise PageError([f"{rel}: both a file of the website clone and a page of its {TEMPLATES}/" for rel in both])
    tmp = dist.with_name(dist.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    for rel in files:
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / rel, tmp / rel)
    for rel, page in pages.items():
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text(page, encoding="utf-8")
    target = tmp / location
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db_json, target)
    looper = tmp / LOOPER
    looper.write_text(fill_db_url(looper.read_text(encoding="utf-8"), f"{location}?v={version(target)}"),
                      encoding="utf-8")
    for png in plots:
        (tmp / STATS).mkdir(parents=True, exist_ok=True)
        shutil.copy2(png, tmp / STATS / png.name)
    versions: dict[str, str] = {}
    for rel in site_files(tmp, skip_root=()):
        if rel.endswith(".html"):
            path = tmp / rel
            path.write_text(version_links(tmp, rel, path.read_text(encoding="utf-8"), versions), encoding="utf-8")
    if dist.exists():
        shutil.rmtree(dist)
    tmp.rename(dist)


# --- what to upload ---------------------------------------------------------------------


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root: Path, skip_root: tuple[str, ...] = ("README.md",)) -> dict[str, str]:
    """Relative path -> SHA-256 of every file of a copy of the site."""
    return {rel: _digest(root / rel) for rel in site_files(root, skip_root)}


def load_uploaded(path: Path | None = None) -> tuple[dict[str, str], str] | None:
    """The files recorded by the last ``deploy --uploaded`` (in ``path``, default UPLOADED) and
    when, or None."""
    path = path or UPLOADED
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["files"], data["when"]


def record_uploaded(dist: Path, path: Path | None = None) -> int:
    path = path or UPLOADED
    files = snapshot(dist, skip_root=())
    path.parent.mkdir(parents=True, exist_ok=True)
    when = dt.datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps({"when": when, "files": files}, indent=1, sort_keys=True), encoding="utf-8")
    return len(files)


@dataclass
class Changes:
    upload: list[tuple[str, str]]  # (path, "new" | "changed"), in upload order
    gone: list[str]  # on the server, not in dist/
    same: int


def compare(current: dict[str, str], server: dict[str, str] | None, location: str) -> Changes:
    """What to upload: the DB file first (the old site doesn't read it), then the scripts
    (they switch the site to the new DB), then the other files, and the pages last (a page
    names its files' new versions: they must be on the server by then)."""
    server = server or {}
    upload = [(p, "new" if p not in server else "changed") for p in current if server.get(p) != current[p]]
    upload.sort(key=lambda x: (x[0] != location, not x[0].startswith("js/"), x[0].endswith(".html"), x[0]))
    gone = sorted(p for p in server if p not in current)
    return Changes(upload, gone, sum(server.get(p) == h for p, h in current.items()))
