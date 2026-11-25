#!/usr/bin/env python3
"""Equivalence check (PHASE1 step 6): the new data must show what the site shows today.

Old side: the old pipeline's own code (utils.py and the date/tempo helpers of
database.py, loaded from the old scripts folder) run on the xlsm files the site
was last built from, giving the JSON the site reads today, in FR and in EN.

New side: db/*.yaml through build.albums() (the code `datafactory build` uses),
then localized to FR and EN the way the site will do it (localizeAlbums).

Every difference is sorted into the allowed kinds of SPEC §3.5. A difference
that the xlsm used by the migration already has is an edit made in Excel since
the last deploy (the old pipeline is also run on those files to tell). Anything
else is unexpected, and the check fails.

Usage:
    uv run tools/check_equivalence.py [--all]

    --all    list every allowed difference (by default long lists are cut)

Exit code: 0 clean, 1 unexpected differences, 2 the check could not run.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import math
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from datafactory import build, model, term
from datafactory.term import fail, ok, paint, warn

ROOT = Path(__file__).resolve().parent.parent
FIXES = ROOT / "legacy" / "migration_fixes.yaml"
LANGS = ("fr", "en")
OLD_HELPERS = {"num_to_months", "num_to_months_EN", "tempo_txt_dict", "get_date_verbose", "get_date_short"}
NONE = build.NONE
LIST_CAP = 6  # lines per allowed kind without --all

# Allowed kinds of difference (SPEC §3.5), in the order of PHASE1 step 6.
KINDS = {
    "edit": "changed in the xlsm since the last deploy (e.g. the 2 rank changes)",
    "url_repaired": "broken URL, now fixed",
    "chorus_link": "chorus note moved into links",
    "url_canonical": "canonical URL: same video and time, other URL shape",
    "url_t_added": "t= added: the old URL had none (start 0)",
    "order": "order of same-day albums",
    "rank_free": "free rank text displayed, rank_true = the old rank (D24)",
    "merge": "split albums merged into one stream (title without PT n, comments joined)",
    "spaces": "stray spaces trimmed (datafactory check --fix, PHASE1 step 7)",
}
UNEXPECTED = "unexpected"


# --- old side ------------------------------------------------------------------


def first_existing(paths: list[str], what: str) -> Path:
    for p in paths:
        path = ROOT / Path(p).expanduser()  # relative to the datafactory folder, unless absolute
        if path.exists():
            return path.resolve()
    raise SystemExit(f"{what} not found (tried: {', '.join(paths)}); see inputs in {rel(FIXES)}")


def load_old_code(folder: Path) -> tuple[Any, dict]:
    """(utils module, helpers of database.py). Only the listed helpers of database.py are
    run: the rest of that file needs libraries and files this check doesn't use."""
    spec = importlib.util.spec_from_file_location("old_utils", folder / "utils.py")
    utils = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(utils)
    src = folder / "database.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    keep = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name in OLD_HELPERS)
            or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in OLD_HELPERS for t in n.targets))]
    helpers: dict = {}
    exec(compile(ast.Module(keep, []), str(src), "exec"), helpers)
    missing = OLD_HELPERS - helpers.keys()
    if missing:
        raise SystemExit(f"{src}: {', '.join(sorted(missing))} not found")
    return utils, helpers


class OldPipeline:
    """The old xlsm -> JSON pipeline (do_database.py + output_newdatabase_JSON), without
    the thumbnail download and the file writing. On the xlsm of the last deploy it gives
    back the deployed JSON files exactly."""

    def __init__(self, folder: Path):
        import pandas as pd

        self.pd = pd
        self.utils, self.helpers = load_old_code(folder)
        thumbs = folder / "data" / "thumbnails.yaml"
        self.thumbs = yaml.safe_load(thumbs.read_text(encoding="utf-8")) if thumbs.exists() else {}
        self._frames: dict[tuple[str, bool], Any] = {}

    def _frame(self, path: Path, en: bool):
        key = (digest(path), en)
        if key not in self._frames:
            with contextlib.chdir(path.parent):  # the old code finds the platform in the file name
                self._frames[key] = self.utils.get_df_from_xls(path.name, EN=en)
        return self._frames[key]

    def albums(self, files: list[Path], lang: str) -> list[dict]:
        en = lang == "en"
        verbose, short, tempo = (self.helpers[k] for k in ("get_date_verbose", "get_date_short", "tempo_txt_dict"))
        with contextlib.redirect_stdout(io.StringIO()), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = self.pd.concat([self._frame(f, en) for f in files], ignore_index=True)
            df = self.utils.get_unique_IDs(df)
        albums: list[dict] = []
        cur: dict = {"title": None}
        for song in df.itertuples():
            if song.live_title != cur["title"]:
                if cur["title"] is not None:
                    albums.append(cur)
                cur = {"id": song.htmlID, "title": song.live_title, "date": verbose(song.date_DT, en),
                       "date_DT": song.date_DT, "date_short": short(song.htmlID),
                       "when_ranked": verbose(song.when_ranked_DT, en), "comment": song.live_comment,
                       "picture_link": self.thumbs.get(song.htmlID), "songs": []}
            cur["songs"].append({"name": song.name, "rank": song.rank, "genre": song.genre,
                                 "length": song.length, "tempo": tempo[song.tempo], "comment": song.comment,
                                 "choree": song.choral, "url": song.URL})
        if cur["title"] is not None:
            albums.append(cur)
        albums.sort(key=lambda a: a["date_DT"])
        for a in albums:
            del a["date_DT"]
        albums.reverse()
        return albums


def digest(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


# --- new side --------------------------------------------------------------------

MONTHS = {
    "fr": ("Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre",
           "Octobre", "Novembre", "Décembre"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"),
}


def verbose_date(iso: str, lang: str) -> str:
    """'2025-03-10' -> '10th March 2025' / '10 Mars 2025'."""
    d = dt.date.fromisoformat(iso)
    suffix = ""
    if lang == "en":
        suffix = {1: "st", 21: "st", 31: "st", 2: "nd", 22: "nd", 3: "rd", 23: "rd"}.get(d.day, "th")
    return f"{d.day}{suffix} {MONTHS[lang][d.month - 1]} {d.year}"


def pick(value: Any, lang: str) -> Any:
    return value[lang] if isinstance(value, dict) else value


def localize(albums: list[dict], lang: str) -> list[dict]:
    """What localizeAlbums (looper.js, PHASE1 step 8) does: pick the language, verbose
    dates, *_true defaults. The other field names stay those of the old JSON."""
    out = []
    for a in albums:
        la = dict(a, date=verbose_date(a["date"], lang), date_short=a["date"],
                  when_ranked=verbose_date(a["ranked"], lang), comment=pick(a["comment"], lang), songs=[])
        del la["ranked"]
        for s in a["songs"]:
            ls = dict(s, genre=pick(s["genre"], lang), comment=pick(s["comment"], lang), tempo=pick(s["tempo"], lang))
            ls.setdefault("rank_true", ls["rank"])
            ls.setdefault("length_true", ls["length"])
            ls.setdefault("tempo_true", ls["tempo"])
            if "links" in ls:
                ls["links"] = [dict(link, text=pick(link["text"], lang)) for link in ls["links"]]
            la["songs"].append(ls)
        out.append(la)
    return out


# --- comparison ------------------------------------------------------------------


@dataclass
class Diff:
    kind: str
    key: tuple  # stable across comparisons: (new album id or old id, song index or None, field)
    where: str
    field: str
    old: Any
    new: Any
    langs: set = field(default_factory=set)


def video(url: Any) -> model.Video | None:
    return model.parse_video_url(url.strip()) if isinstance(url, str) else None


def repaired(url: Any) -> model.Video | None:
    """The video of a malformed URL such as '*https:/youtu.be/…', if it has one."""
    if not isinstance(url, str):
        return None
    m = re.search(r"(https?):/+(\S+)", url)
    return model.parse_video_url(f"{m[1]}://{m[2]}") if m else None


def norm(value: Any) -> Any:
    """Old cell values: NaN (empty cell) -> None, numbers -> text, as the JSON shows them."""
    if isinstance(value, float):
        return None if math.isnan(value) else (str(int(value)) if value.is_integer() else str(value))
    return value


def ws(value: Any) -> Any:
    """Text with stray spaces removed (model.tidy), to compare text that check --fix trimmed."""
    return model.tidy(value) if isinstance(value, str) else value


PT = re.compile(r"\s*\bPT\.?\s*\d+\s*$", re.I)


class Compare:
    """One comparison of the new albums (localized) with one set of old albums, in one language."""

    def __init__(self, lang: str, old: list[dict], new: list[dict], public_overrides: dict[str, bool]):
        self.lang, self.old, self.new = lang, old, new
        self.public_overrides = public_overrides
        self.diffs: list[Diff] = []
        self.groups: dict[str, list[dict]] = {}  # new id -> matched old albums, in part order
        self.unmatched_old: list[dict] = []
        self.match_of: dict[int, str] = {}  # id(old album) -> new id

    def add(self, kind, key, where, fieldname, old, new):
        self.diffs.append(Diff(kind, key, where, fieldname, old, new, {self.lang}))

    def run(self) -> "Compare":
        self.match()
        by_id = {a["id"]: a for a in self.new}
        for a in self.new:
            group = self.groups.get(a["id"])
            if not group:
                self.add(UNEXPECTED, (a["id"], None, "album"), where(a), "album", None, "not in the old data")
                continue
            self.album(a, group)
        for o in self.unmatched_old:
            self.add(UNEXPECTED, (o["id"], None, "album"), f"{o['title']} ({o['date_short']})", "album",
                     f"old album {o['id']}", "not in the new data")
        self.order(by_id)
        return self

    def match(self) -> None:
        """Old album -> the new stream of the same date whose songs use its first song's video."""
        new_videos = {a["id"]: {v.id for v in map(video, (s["url"] for s in a["songs"])) if v} for a in self.new}
        for o in self.old:
            vids = [v for v in (video(s["url"]) or repaired(s["url"]) for s in o["songs"]) if v]
            cands = [a for a in self.new if vids and a["date_short"] == o["date_short"]
                     and vids[0].id in new_videos[a["id"]]]
            if len(cands) > 1:
                cands = [a for a in cands if a["title"] == o["title"]]
            if len(cands) != 1:
                self.unmatched_old.append(o)
                continue
            self.match_of[id(o)] = cands[0]["id"]
            self.groups.setdefault(cands[0]["id"], []).append(o)
            o["_video"] = vids[0].id
        for nid, group in self.groups.items():
            a = next(x for x in self.new if x["id"] == nid)
            parts: list[str] = []  # video IDs in the order the new songs use them
            for v in map(video, (s["url"] for s in a["songs"])):
                if v and v.id not in parts:
                    parts.append(v.id)
            group.sort(key=lambda o: parts.index(o["_video"]))

    def album(self, a: dict, group: list[dict]) -> None:
        w = where(a)
        key = lambda f, i=None: (a["id"], i, f)  # noqa: E731
        merged = len(group) > 1
        first = group[0]
        if merged:
            titles = {PT.sub("", o["title"]) for o in group}
            want = titles.pop() if len(titles) == 1 else None
            kind = "merge" if ws(a["title"]) == ws(want) else UNEXPECTED
            self.add(kind, key("title"), w, "title", " + ".join(o["title"] for o in group), a["title"])
            comments = [o["comment"] for o in group if norm(o["comment"]) not in (None, NONE)]
            want = "; ".join(comments) if comments else NONE
            if a["comment"] != NONE or want != NONE:
                kind = "merge" if ws(a["comment"]) == ws(want) else UNEXPECTED
                self.add(kind, key("comment"), w, "comment", " + ".join(str(o["comment"]) for o in group), a["comment"])
        else:
            self.same(key("title"), w, "title", first["title"], a["title"])
            self.same(key("comment"), w, "comment", norm(first["comment"]), a["comment"])
        for f in ("date", "date_short", "when_ranked"):
            for o in group:
                self.same(key(f), w, f, o[f], a[f])
        old_pic = (first["picture_link"] or "").strip() or None
        self.same(key("picture_link"), w, "picture_link", old_pic, a["picture_link"])
        # the old site read platform and public from the ID letters (+ special cases, now data)
        old_platform = "twitch" if any("t" in o["id"] for o in group) else "youtube"
        old_public = any("l" in o["id"] or self.public_overrides.get(o["id"], False) for o in group)
        self.same(key("platform"), w, "platform (old: ID letters)", old_platform, a["platform"])
        self.same(key("public"), w, "public (old: ID letters)", old_public, a["public"])

        olds = [s for o in group for s in o["songs"]]
        if len(olds) != len(a["songs"]):
            self.add(UNEXPECTED, key("songs"), w, "number of songs", len(olds), len(a["songs"]))
        for i, (o, n) in enumerate(zip(olds, a["songs"])):
            self.song(a, i, o, n)

    def same(self, key, w, f, old, new, kind=UNEXPECTED) -> None:
        if old != new:
            if kind == UNEXPECTED and isinstance(new, str) and ws(old) == new:
                kind = "spaces"
            self.add(kind, key, w, f, old, new)

    def song(self, a: dict, i: int, o: dict, n: dict) -> None:
        w = f"{where(a)} / {i + 1} {n['name']}"
        key = lambda f: (a["id"], i, f)  # noqa: E731
        self.same(key("name"), w, "name", norm(o["name"]), n["name"])
        self.same(key("rank"), w, "rank (rank_true)", o["rank"], n["rank_true"])
        if n["rank"] != n["rank_true"]:
            self.add("rank_free" if n["rank_true"] == o["rank"] else UNEXPECTED, key("rank_display"), w,
                     "rank (displayed)", o["rank"], n["rank"])
        self.same(key("genre"), w, "genre", norm(o["genre"]), n["genre"])
        self.same(key("length"), w, "length", norm(o["length"]), n["length"])
        self.same(key("tempo"), w, "tempo (tempo_true)", o["tempo"], n["tempo_true"])
        self.same(key("comment"), w, "comment", norm(o["comment"]), n["comment"])
        oc, nc = norm(o["choree"]), n["choree"]
        if oc != nc:
            moved = any(isinstance(oc, str) and link["text"] in oc
                        and ws(oc.replace(link["text"], "").strip(" ()")) == ws(nc) for link in n.get("links", []))
            kind = "chorus_link" if moved else "spaces" if ws(oc) == nc else UNEXPECTED
            self.add(kind, key("chorus"), w, "chorus", oc, nc)
        ov, nv = video(o["url"]), video(n["url"])
        if ov is None:
            rv = repaired(o["url"])
            fixed = rv is not None and nv is not None and (rv.platform, rv.id, rv.t or 0) == (nv.platform, nv.id, nv.t)
            self.add("url_repaired" if fixed else UNEXPECTED, key("url"), w, "url", o["url"], n["url"])
        elif nv is None or (ov.platform, ov.id, ov.t or 0) != (nv.platform, nv.id, nv.t):
            self.add(UNEXPECTED, key("url"), w, "url", o["url"], n["url"])
        elif ov.t is None:
            self.add("url_t_added", key("url"), w, "url", o["url"], n["url"])
        elif o["url"] != n["url"]:
            self.add("url_canonical", key("url"), w, "url", o["url"], n["url"])

    def order(self, by_id: dict) -> None:
        """Same-day albums may come in another order; nothing else may move."""
        old_order: list[str] = []
        for o in self.old:
            nid = self.match_of.get(id(o))
            if nid and nid not in old_order:
                old_order.append(nid)
        new_order = [a["id"] for a in self.new if a["id"] in old_order]
        if old_order == new_order:
            return

        def runs(ids):
            out: list[tuple[str, list[str]]] = []
            for i in ids:
                d = by_id[i]["date_short"]
                if out and out[-1][0] == d:
                    out[-1][1].append(i)
                else:
                    out.append((d, [i]))
            return out

        ro, rn = runs(old_order), runs(new_order)
        if [d for d, _ in ro] != [d for d, _ in rn] or any(sorted(x) != sorted(y) for (_, x), (_, y) in zip(ro, rn)):
            self.add(UNEXPECTED, ("order", None, "order"), "album order", "order", "old order",
                     "the new order differs beyond same-day albums")
            return
        for (d, x), (_, y) in zip(ro, rn):
            if x != y:
                titles = lambda ids: " | ".join(by_id[i]["title"] for i in ids)  # noqa: E731
                self.add("order", ("order", None, d), f"albums of {d}", "order", titles(x), titles(y))


def where(a: dict) -> str:
    return f"{a['title']} ({a['date_short']})"


def combine(deployed: Compare, migration: Compare | None) -> list[Diff]:
    """Diffs against the deployed data. One the migration's xlsm doesn't have is an xlsm edit;
    one only the migration's xlsm has means an edit got lost."""
    if migration is None:
        return deployed.diffs
    mig = {d.key: d for d in migration.diffs}
    dep = {d.key for d in deployed.diffs}
    out = []
    for d in deployed.diffs:
        if d.key not in mig:
            d.kind = "edit"
        out.append(d)
    for k, d in mig.items():
        if k not in dep:
            out.append(Diff(UNEXPECTED, k, d.where, d.field, f"xlsm used by the migration: {d.old!r}",
                            f"new data: {d.new!r} (= the deployed value: the edit is missing)", set(d.langs)))
    return out


def merge_langs(diffs: list[Diff]) -> list[Diff]:
    """Same difference in FR and EN -> one line."""
    out: dict[tuple, Diff] = {}
    for d in diffs:
        k = (d.kind, d.key, repr(d.old), repr(d.new))
        if k in out:
            out[k].langs |= d.langs
        else:
            out[k] = d
    return list(out.values())


# --- output ------------------------------------------------------------------------


def rel(p: Path) -> str:
    p = p.resolve()
    if p.is_relative_to(ROOT):
        return str(p.relative_to(ROOT))
    try:
        return str(Path("..") / p.relative_to(ROOT.parent))
    except ValueError:
        return str(p)


def short(v: Any, full: bool, n: int = 70) -> str:
    s = v if isinstance(v, str) else repr(v)
    return s if full or len(s) <= n else s[: n - 1] + "…"


def show(d: Diff, full: bool = True) -> str:
    """'FR EN  album / song: field  old → new'. Long values are cut unless full."""
    tag = paint(" ".join(lang.upper() for lang in LANGS if lang in d.langs).ljust(5), "blue")
    return (f"{tag} {d.where}: {paint(d.field, 'magenta')}  "
            f"{paint(short(d.old, full), 'red')} {paint('→', 'grey')} {paint(short(d.new, full), 'green')}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--all", action="store_true", help="list every allowed difference")
    ap.add_argument("--db", type=Path, default=ROOT / "db", help=argparse.SUPPRESS)  # tests: a changed copy
    args = ap.parse_args()

    cfg = yaml.safe_load(FIXES.read_text(encoding="utf-8")) if FIXES.exists() else None
    if not cfg:
        raise SystemExit(f"{rel(FIXES)} not found: run the migration first (PHASE1 step 5)")
    inputs = cfg.get("inputs") or {}
    sources = inputs.get("sources") or []
    old_dir = first_existing(inputs.get("old_pipeline") or [], "old scripts folder (inputs.old_pipeline)")
    mig_files = [ROOT / s["file"] for s in sources]
    dep_files = [old_dir / Path(s["file"]).name for s in sources]
    for f in mig_files + dep_files:
        if not f.exists():
            raise SystemExit(f"{rel(f)} not found")
    public_overrides = {oid: e["public"] for oid, e in (cfg.get("streams") or {}).items()
                        if isinstance(e, dict) and isinstance(e.get("public"), bool)}

    print(paint("datafactory", "bold") + paint(" · equivalence check, old pipeline vs new data (PHASE1 step 6)", "grey"))

    # new data
    streams = build.load_streams(args.db)
    if not streams:
        raise SystemExit("db/ is empty: run the migration first (PHASE1 step 5)")
    errors = [f"{sid}: {p.where(s)}: {p.message}" for sid, s in streams
              for p in model.validate_stream(s) if p.level == "error"]
    if errors:
        print("  " + fail(f"db/ has {len(errors)} validation errors; build would refuse it:"))
        for e in errors[:20]:
            print(term.field("", e))
        return 2
    drafts = [sid for sid, s in streams if s.get("draft")]
    thumbs = build.load_thumbnails(ROOT / "data" / "thumbnails.yaml")
    new = build.albums(streams, thumbs)
    n_songs = sum(len(a["songs"]) for a in new)
    print("  " + ok(f"new data: {paint(len(new), 'bold')} streams, {paint(n_songs, 'bold')} songs "
                    f"{paint('(db/ through build.albums)', 'grey')}"))
    if drafts:
        print("  " + warn(f"{len(drafts)} drafts are not published, so not compared: {', '.join(drafts)}"))

    # old pipeline
    term.status(f"  {paint('loading the old pipeline from', 'grey')} {rel(old_dir)} …")
    old = OldPipeline(old_dir)
    changed = [f.name for f, g in zip(mig_files, dep_files) if digest(f) != digest(g)]
    term.done("  " + ok(f"old pipeline: {rel(old_dir)} {paint('(utils.py, database.py helpers, its xlsm and thumbnails)', 'grey')}"))
    print(term.field("", f"{paint('deployed xlsm', 'grey')}  {', '.join(rel(f) for f in dep_files)}"))
    print(term.field("", f"{paint('migration xlsm', 'grey')} {', '.join(rel(f) for f in mig_files)}"
                         + (f"  {paint('(differs: ' + ', '.join(changed) + ')', 'yellow')}" if changed
                            else f"  {paint('(same files)', 'grey')}")))

    diffs: list[Diff] = []
    for lang in LANGS:
        term.status(f"  {paint('running the old pipeline', 'grey')} {lang.upper()} …")
        dep_albums = old.albums(dep_files, lang)
        mig_albums = old.albums(mig_files, lang) if changed else None
        local = localize(new, lang)
        dep = Compare(lang, dep_albums, local, public_overrides).run()
        mig = Compare(lang, mig_albums, local, public_overrides).run() if changed else None
        diffs += combine(dep, mig)
        n_old = sum(len(a["songs"]) for a in dep_albums)
        n_merged = sum(len(g) > 1 for g in dep.groups.values())
        term.done("  " + ok(f"{lang.upper()}: old {paint(len(dep_albums), 'bold')} albums, {paint(n_old, 'bold')} songs "
                            f"{paint('→', 'grey')} new {len(local)} streams"
                            + (f" {paint(f'({n_merged} merged)', 'grey')}" if n_merged else "")))

    pos = {a["id"]: i for i, a in enumerate(new)}  # list in album and song order
    diffs = sorted(merge_langs(diffs), key=lambda d: (pos.get(d.key[0], len(pos)),
                                                      -1 if d.key[1] is None else d.key[1]))
    allowed = [d for d in diffs if d.kind != UNEXPECTED]
    bad = [d for d in diffs if d.kind == UNEXPECTED]

    print()
    print(term.rule("allowed differences (SPEC §3.5)", "cyan"))
    for kind, label in KINDS.items():
        items = [d for d in allowed if d.kind == kind]
        if not items:
            print(f"  {paint('·'.rjust(4), 'grey')}  {paint(label + ': not seen', 'grey')}")
            continue
        print(f"  {paint(str(len(items)).rjust(4), 'cyan', 'bold')}  {label}")
        shown = items if args.all or len(items) <= LIST_CAP else items[: LIST_CAP - 1]
        for d in shown:
            print(f"        {show(d, args.all or kind == 'edit')}")
        if len(shown) < len(items):
            print(f"        {paint(f'… {len(items) - len(shown)} more (--all lists them)', 'grey')}")
    print()
    if bad:
        print(term.rule(f"unexpected differences: {len(bad)}", "red"))
        for d in bad:
            print(f"  {show(d)}")
        print()
        print("  " + fail(f"{len(bad)} unexpected differences: not clean. Fix the migration (rules or "
                          "migration_fixes.yaml), re-run it (step 5), then this check."))
        return 1
    print(term.rule("clean", "green"))
    print("  " + ok("only the allowed differences: the gate is passed (PHASE1 step 6)"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n" + fail("interrupted"), file=sys.stderr)
        sys.exit(130)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(fail(e.code), file=sys.stderr)
            sys.exit(2)
        raise
