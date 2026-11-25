#!/usr/bin/env python3
"""Migrate the legacy xlsm database to YAML (PHASE1 step 5). One-shot, re-runnable.

Reads the inputs listed in legacy/migration_fixes.yaml (the 3 xlsm files,
TODO.txt, the old thumbnail cache) and writes:

    db/<YYYYMMDD_slug>.yaml       one file per stream (the folder is rewritten)
    backlog.yaml                  streams still to rank, from TODO.txt
    data/thumbnails.yaml          thumbnail cache, keyed by video ID
    legacy/migration_report.md    every rule applied, every answer given

Generic legacy rules are in this file. Every data-specific rule (rows, song
names, old IDs, value maps) is in legacy/migration_fixes.yaml. What neither
settles is asked in the terminal; each answer is saved at the end of that
file, so a re-run replays it without asking again.

Usage:
    uv run tools/migrate_xlsm.py [--no-input] [--dry-run] [--out DIR]

    --no-input   ask nothing: link labels take their default, other problems
                 are skipped (drafts); none of this is saved
    --dry-run    write nothing (db, backlog, thumbnails, report, answers)
    --out DIR    write db/, backlog.yaml, data/ and legacy/migration_report.md
                 under DIR instead of the datafactory folder
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
import textwrap
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
import yaml

from datafactory import model, term
from datafactory.ids import stream_id
from datafactory.model import LANGS, RANKS, TEMPOS
from datafactory.term import fail, ok, paint, warn

ROOT = Path(__file__).resolve().parent.parent
FIXES = ROOT / "legacy" / "migration_fixes.yaml"

# Legacy xlsm layout (SPEC §2.3): Sheet1 = FR, Sheet2 = EN, same rows, data from row 5.
SHEETS = {"fr": "Sheet1", "en": "Sheet2"}
FIRST_ROW = 5
COLS = "ABCDEFGHIJ"
COL_NAMES = {
    "A": "title/date", "B": "stream comment", "C": "song", "D": "rank", "E": "genre",
    "F": "tempo", "G": "length", "H": "comment", "I": "chorus", "J": "ranked",
}
DELETE_MARK = "DELETETHISSONG"  # rows to drop
DITTO = '"'                      # in a chorus: "same as the song above"
NO_CHORUS = "-"
RANKED_MISSING = 990101
RESERVED = {"song", "stream", "why", "skipped"}  # keys of a fix entry that are not fields


# --- small helpers -----------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    """A row of a legacy xlsm file."""

    source: str
    file: str
    row: int

    @property
    def key(self) -> str:
        return f"{self.source}:{self.row}"


@dataclass
class Cell:
    """One cell, read in both sheets."""

    fr: Any
    en: Any
    link_fr: str | None
    link_en: str | None


@dataclass
class Ask:
    """Something the rules don't settle: asked in the terminal."""

    scope: str  # "songs" | "streams"
    key: str  # answers key: "yt:79" for a song, an old ID for a stream
    field: str  # field path in the song/stream, or a migration field: url, link_text.<col>
    message: str
    value: Any = None
    context: list[tuple[str, Any]] = field(default_factory=list)  # (label, text) lines
    default: Any = None


@dataclass(eq=False)
class Item:
    """One stream being built (one old album, or several merged)."""

    record: dict
    refs: list[Ref]  # title row of each old album
    old_ids: list[str]
    titles: list[str]  # raw title of each old album
    songs: list[Ref]  # origin of each song
    raw_names: list[str]
    asks: list[Ask] = field(default_factory=list)
    skipped: set = field(default_factory=set)  # (scope, key, field)


class Log:
    """Rules applied automatically, with where."""

    def __init__(self) -> None:
        self.rules: dict[str, list[str]] = defaultdict(list)
        self.fixes: list[dict] = []  # fixes and answers applied
        self.notes: list[str] = []  # things worth a look, not errors

    def rule(self, name: str, where: str) -> None:
        self.rules[name].append(where)


def text_value(v: Any) -> Any:
    """Cell value as text: numbers become strings (5000, not 5000.0); blank -> None."""
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str) and v.strip() == "":
        return None
    return v


def set_path(obj: Any, path: str, value: Any) -> None:
    """Set comment.en / links.0.text in nested dicts and lists, creating dicts on the way."""
    keys = path.split(".")
    for i, k in enumerate(keys[:-1]):
        nxt: Any = {}
        if isinstance(obj, list):
            obj = obj[int(k)]
            continue
        if not isinstance(obj.get(k), (dict, list)):
            obj[k] = nxt
        obj = obj[k]
    last = keys[-1]
    if isinstance(obj, list):
        obj[int(last)] = value
    else:
        obj[last] = value


def resolves(fix_field: str, ask_field: str) -> bool:
    return ask_field == fix_field or ask_field.startswith(fix_field + ".")


def clean(field_name: str, v: str | None, chars: dict[str, str], where: str, log: Log) -> str | None:
    """Remove characters the old pipeline removed, logging each removal."""
    if v is None:
        return None
    for ch, label in chars.items():
        if ch in v:
            v = v.replace(ch, "")
            log.rule(f"{field_name}: {label} removed", where)
    return v


# --- reading -----------------------------------------------------------------


def read_xlsm(path: Path) -> dict[int, dict[str, Cell]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl: unsupported extensions in the xlsm
        wb = openpyxl.load_workbook(path)
    fr, en = wb[SHEETS["fr"]], wb[SHEETS["en"]]
    rows: dict[int, dict[str, Cell]] = {}
    for r in range(FIRST_ROW, max(fr.max_row, en.max_row) + 1):
        cells = {}
        for i, col in enumerate(COLS, 1):
            a, b = fr.cell(r, i), en.cell(r, i)
            cells[col] = Cell(
                a.value if not (isinstance(a.value, str) and not a.value.strip()) else None,
                b.value if not (isinstance(b.value, str) and not b.value.strip()) else None,
                a.hyperlink.target if a.hyperlink is not None else None,
                b.hyperlink.target if b.hyperlink is not None else None,
            )
        rows[r] = cells
    return rows


def split_albums(rows: dict[int, dict[str, Cell]], log: Log, src: str) -> list[tuple[int, list[int]]]:
    """[(title row, [song rows])]. A stream starts on a song row with column A set, except the
    row right after its title row, which holds the date."""
    albums: list[tuple[int, list[int]]] = []
    for r, cells in rows.items():
        is_song = cells["C"].fr is not None or cells["C"].en is not None
        if not is_song:
            extra = [c for c in COLS if c != "A" and (getattr(cells[c], "link_fr") or getattr(cells[c], "link_en"))]
            if extra:
                log.notes.append(f"{src}:{r}: hyperlink outside a song row (columns {', '.join(extra)}), ignored")
            continue
        if cells["A"].fr is not None and not (albums and r == albums[-1][0] + 1):
            albums.append((r, []))
        elif not albums:
            raise SystemExit(f"{src}:{r}: song before the first stream title")
        elif cells["J"].fr is not None:
            log.notes.append(f"{src}:{r}: ranked date (column J) on a row that is not a stream title, ignored")
        albums[-1][1].append(r)
    return albums


def parse_date(v: Any) -> dt.date | None:
    """'Mon D, YYYY' (YouTube/Live) or the Twitch code 'YYMMDDt'."""
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if not isinstance(v, str):
        return None
    m = re.fullmatch(r"(\d\d)(\d\d)(\d\d)t", v.strip())
    try:
        if m:
            return dt.date(2000 + int(m[1]), int(m[2]), int(m[3]))
        return dt.datetime.strptime(v.strip(), "%b %d, %Y").date()
    except ValueError:
        return None


def parse_ranked(v: Any) -> dt.date | None:
    """YYMMDD as an int."""
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v)
    if not isinstance(v, int) or isinstance(v, bool):
        return None
    s = f"{v:06d}"
    try:
        return dt.date(2000 + int(s[:2]), int(s[2:4]), int(s[4:]))
    except ValueError:
        return None


def repair_url(url: str) -> str | None:
    """'*https:/youtu.be/…' -> 'https://youtu.be/…' when that parses as a video URL."""
    m = re.search(r"(https?):/+(\S+)", url)
    if not m:
        return None
    fixed = f"{m[1]}://{m[2]}"
    return fixed if model.parse_video_url(fixed) else None


# --- building ----------------------------------------------------------------


class Builder:
    """Builds every stream from the cached rows, the fixes and the answers. Cheap: it runs
    again after each answer, so an answer is applied exactly like a replayed one."""

    def __init__(self, cfg: dict, answers: dict, sources: list[dict], rows: dict[str, dict]):
        self.cfg, self.answers, self.sources, self.rows = cfg, answers, sources, rows
        self.log = Log()
        self.rank_map = {str(k): v for k, v in (cfg.get("rank_map") or {}).items()}
        self.rank_true_map = {str(k): v for k, v in (cfg.get("rank_true_map") or {}).items()}
        self.tempo_map = {str(k): v for k, v in (cfg.get("tempo_map") or {}).items()}
        self.used_maps: set[tuple[str, str]] = set()

    # fixes: pre-filled entries, then answers (answers win)
    def _fix(self, scope: str, key: str, check_key: str, raw: str | None) -> dict:
        out: dict = {}
        for origin, table in (("fixes", self.cfg.get(scope) or {}), ("answers", self.answers.get(scope) or {})):
            entry = table.get(key)
            if not entry:
                continue
            if check_key in entry and raw is not None and str(entry[check_key]) != raw:
                raise SystemExit(
                    f"migration_fixes.yaml ({origin}): {scope}.{key} is for {check_key} {entry[check_key]!r}, "
                    f"but the xlsm has {raw!r} there. Fix the entry and re-run."
                )
            for k, v in entry.items():
                if k == "skipped":
                    out.setdefault("skipped", [])
                    out["skipped"] = out["skipped"] + list(v or [])
                elif k not in RESERVED:
                    out[k] = (v, origin, entry.get("why"))
        return out

    def _apply(self, target: dict, fix: dict, scope: str, key: str, where: str) -> None:
        for k, entry in fix.items():
            if k == "skipped" or k == "url" or k.startswith("link_text."):
                continue
            v, origin, why = entry
            set_path(target, k, v)
            self.log.fixes.append({"scope": scope, "key": key, "where": where, "field": k,
                                   "value": v, "origin": origin, "why": why})

    def single(self, cell: Cell, fieldname: str, asks: list, scope: str, key: str, ctx: list[str]) -> Any:
        """A value that is not translated: FR and EN cells must agree."""
        fr, en = text_value(cell.fr), text_value(cell.en)
        if fr == en or en is None:
            return fr
        if fr is None:
            return en
        asks.append(Ask(scope, key, fieldname, f"FR and EN cells differ for {fieldname} (it is not translated)",
                        None, ctx + [("FR", fr), ("EN", en)]))
        return None

    def build(self) -> list[Item]:
        items: list[Item] = []
        for src in self.sources:
            rows = self.rows[src["name"]]
            for title_row, song_rows in split_albums(rows, self.log, src["name"]):
                items.append(self.build_album(src, rows, title_row, song_rows))
        self.assign_old_ids(items)
        items = self.merge(items)
        for item in items:
            self.finish(item)
        for name, table in (("rank_map", self.rank_map), ("rank_true_map", self.rank_true_map),
                            ("tempo_map", self.tempo_map)):
            unused = [k for k in table if (name, k) not in self.used_maps]
            if unused:
                self.log.notes.append(f"{name} entries never used: {', '.join(map(repr, unused))}")
        return items

    def build_album(self, src: dict, rows: dict, title_row: int, song_rows: list[int]) -> Item:
        ref = Ref(src["name"], src["file"], title_row)
        head = rows[title_row]
        asks: list[Ask] = []
        ctx: list = []
        title = self.single(head["A"], "title", asks, "streams", ref.key, ctx)
        date_cell = rows.get(title_row + 1, {}).get("A")
        date_raw = self.single(date_cell, "date", asks, "streams", ref.key, ctx) if date_cell else None
        date = parse_date(date_raw)
        if date is None:
            asks.append(Ask("streams", ref.key, "date", "stream date not readable (expected 'Mon D, YYYY' or "
                            "the Twitch code 'YYMMDDt') on the row after the title", date_raw, ctx))
        ranked_raw = head["J"].fr
        ranked = parse_ranked(ranked_raw)
        if ranked_raw == RANKED_MISSING:
            self.log.rule(f"ranked {RANKED_MISSING} = missing", ref.key)
            ranked = None
        comment = self.translated(head["B"])
        record: dict = {"title": title, "date": date, "ranked": ranked, "urls": [],
                        "public": bool(src.get("public", False)), "comment": comment, "songs": []}
        if src.get("public"):
            self.log.rule(f"public: true (every stream of {Path(src['file']).name})", f"{ref.key} {title}")
        item = Item(record, [ref], [], [text_value(head["A"].fr) or ""], [], [], asks)

        videos: list[tuple[str, str]] = []
        prev_url: str | None = None
        prev_chorus: dict[str, str | None] = {"fr": None, "en": None}
        for r in song_rows:
            song = self.build_song(src, rows[r], Ref(src["name"], src["file"], r), item, title,
                                   videos, prev_url, prev_chorus)
            if song is not None:
                record["songs"].append(song["record"])
                prev_url = song["url"]
        record["urls"] = [model.video_url(p, v) for p, v in videos]
        if len(videos) > 1:
            self.log.rule("songs in several videos: one part per video", f"{ref.key} {title} ({len(videos)} parts)")
        return item

    def translated(self, cell: Cell, cleaner=None) -> dict | None:
        fr, en = text_value(cell.fr), text_value(cell.en)
        if cleaner:
            fr, en = cleaner(fr), cleaner(en)
        if fr is None and en is None:
            return None
        return {"fr": fr, "en": en}

    def build_song(self, src, c, ref: Ref, item: Item, title, videos, prev_url, prev_chorus) -> dict | None:
        raw_name = text_value(c["C"].fr) or text_value(c["C"].en) or ""
        where = f"{ref.key} {title} / {raw_name}"
        if raw_name == DELETE_MARK:
            self.log.rule(f"{DELETE_MARK} row dropped", f"{ref.key} {title}")
            return None
        if isinstance(c["C"].fr, (int, float)):
            self.log.rule("name: number turned into text", where)
        fix = self._fix("songs", ref.key, "song", raw_name)
        asks: list[Ask] = []
        ctx: list = []
        k = ref.key

        name = self.single(c["C"], "name", asks, "songs", k, ctx)
        name = clean("name", name, {'"': "double quotes"}, where, self.log)

        # URL -> part + start
        url = fix["url"][0] if "url" in fix else None
        if url is None:
            lf, le = c["C"].link_fr, c["C"].link_en
            if lf and le and lf != le:
                asks.append(Ask("songs", k, "url", "FR and EN song links differ", None, ctx + [("FR", lf), ("EN", le)]))
            url = lf or le
            if url is None and prev_url:
                url = prev_url
                self.log.rule("song without a link: previous song URL reused", where)
        video = model.parse_video_url(url) if url else None
        if url and video is None:
            fixed = repair_url(url)
            if fixed:
                self.log.rule("broken URL repaired", f"{where}: {url} → {fixed}")
                video = model.parse_video_url(fixed)
        if video is None and not any(a.field == "url" for a in asks):
            asks.append(Ask("songs", k, "url", "song link missing or not a YouTube/Twitch video URL", url, ctx))
        part = start = None
        if video is not None:
            pv = (video.platform, video.id)
            if pv not in videos:
                videos.append(pv)
            part = videos.index(pv) + 1
            if video.t is None:
                self.log.rule("song link without t=: the song starts at 0m00s", where)
            start = model.format_time(video.t or 0)

        # rank
        rank = self.single(c["D"], "rank", asks, "songs", k, ctx)
        if rank is not None and rank in self.rank_map:
            self.used_maps.add(("rank_map", rank))
            self.log.rule(f'rank "{rank}" → {self.rank_map[rank]}' + (" (interlude)" if self.rank_map[rank] == "I" else ""), where)
            rank = self.rank_map[rank]
        rank_true = None
        if rank is not None and rank in self.rank_true_map:
            self.used_maps.add(("rank_true_map", rank))
            rank_true = self.rank_true_map[rank]
            self.log.rule(f'rank "{rank}": kept as displayed, rank_true = {rank_true} (rank_true_map)', where)

        # tempo -> tempo (display) + tempo_true
        tempo_fr, tempo_en = (text_value(c["F"].fr), text_value(c["F"].en))
        trimmed = [t.strip() if isinstance(t, str) else t for t in (tempo_fr, tempo_en)]
        if trimmed != [tempo_fr, tempo_en]:
            self.log.rule("tempo: spaces trimmed", where)
        tempo_fr, tempo_en = trimmed
        tempo: Any = tempo_fr if tempo_fr == tempo_en or tempo_en is None else (
            tempo_en if tempo_fr is None else {"fr": tempo_fr, "en": tempo_en})
        if isinstance(tempo, dict):
            self.log.rule("tempo: FR and EN free texts differ, kept as {fr, en}", where)
        tempo_true = None
        if tempo is not None and tempo not in TEMPOS:
            derived = {self.tempo_true(t, where) for t in ([tempo] if isinstance(tempo, str) else tempo.values())}
            if len(derived) == 1:
                tempo_true = derived.pop()
            else:
                asks.append(Ask("songs", k, "tempo_true", "FR and EN tempos give different tempo_true values",
                                tempo, ctx, None))

        length = self.single(c["G"], "length", asks, "songs", k, ctx)

        genre = self.translated(c["E"])
        comment = self.translated(
            c["H"], lambda v: clean("comment", v, {"\n": "newlines", '"': "double quotes"}, where, self.log))

        # chorus: ditto marks, newlines, "-" = none; never translated
        chorus_by_lang = {}
        for lang, raw in (("fr", c["I"].fr), ("en", c["I"].en)):
            v = text_value(raw)
            if v is not None and DITTO in v:
                if prev_chorus[lang] is None:
                    asks.append(Ask("songs", k, "chorus", 'chorus says "same as above" but the song above has none',
                                    v, ctx))
                else:
                    v = v.replace(DITTO, prev_chorus[lang])
                    if lang == "fr":
                        self.log.rule('chorus " (same as above) → the previous song\'s chorus', where)
            v = clean("chorus", v, {"\n": "newlines"}, where, self.log) if lang == "fr" else (
                v.replace("\n", "") if v else v)
            prev_chorus[lang] = v
            chorus_by_lang[lang] = v
        chorus = None
        if chorus_by_lang["fr"] == chorus_by_lang["en"] or chorus_by_lang["en"] is None or chorus_by_lang["fr"] is None:
            chorus = chorus_by_lang["fr"] or chorus_by_lang["en"]
        elif "chorus" not in fix:
            asks.append(Ask("songs", k, "chorus", "FR and EN chorus cells differ (chorus is not translated)",
                            None, ctx + [("FR", chorus_by_lang["fr"]), ("EN", chorus_by_lang["en"])]))
        if chorus == NO_CHORUS:
            self.log.rule(f'chorus "{NO_CHORUS}" = no chorus', where)
            chorus = None

        # hyperlinks outside column C -> links
        links = []
        for col in COLS:
            if col == "C":
                continue
            cell = c[col]
            lurl = cell.link_fr or cell.link_en
            if not lurl:
                continue
            if cell.link_fr and cell.link_en and cell.link_fr != cell.link_en:
                self.log.notes.append(f"{where}: column {col} links differ FR/EN, FR kept")
            lv = model.parse_video_url(lurl)
            lurl = model.timed_url(lv.platform, lv.id, lv.t or 0) if lv else lurl
            self.log.rule("hyperlink outside the song name → links", f"{where} (column {col} {COL_NAMES[col]})")
            link: dict = {"url": lurl}
            fkey = f"link_text.{col}"
            if fkey in fix:
                link["text"] = dict(fix[fkey][0])
                self.log.fixes.append({"scope": "songs", "key": k, "where": where, "field": fkey,
                                       "value": fix[fkey][0], "origin": fix[fkey][1], "why": fix[fkey][2]})
            else:
                asks.append(Ask("songs", k, fkey, f"label of the link in column {col} ({COL_NAMES[col]})", None,
                                ctx + [(f"{COL_NAMES[col]} FR", text_value(cell.fr)),
                                       (f"{COL_NAMES[col]} EN", text_value(cell.en)), ("link", lurl)],
                                dict(self.cfg.get("link_text_default") or {})))
            links.append(link)

        song: dict = {"name": name, "part": part, "start": start, "rank": rank, "rank_true": rank_true,
                      "length": length,
                      "tempo": tempo, "tempo_true": tempo_true, "genre": genre, "comment": comment,
                      "chorus": chorus, "links": links or None}
        self._apply(song, fix, "songs", k, where)
        song = {key: v for key, v in song.items() if v is not None}

        for f in fix:
            asks = [a for a in asks if not resolves(f, a.field)]
        for f in fix.get("skipped", []):
            item.skipped.add(("songs", k, f))
        item.asks.extend(asks)
        item.songs.append(ref)
        item.raw_names.append(raw_name)
        return {"record": song, "url": url}

    def tempo_true(self, text: str, where: str) -> str | None:
        """The old format_tempo: the part before ' into ', then tempo_map (migration_fixes.yaml)."""
        head = text.split(" into ")[0].strip()
        if head in TEMPOS:
            self.log.rule('tempo "A into B": tempo_true = A, e.g. "medium into fast" → medium (as the old site)', where)
            return head
        if head in self.tempo_map:
            self.used_maps.add(("tempo_map", head))
            self.log.rule(f'tempo "{head}": tempo_true = {self.tempo_map[head]} (tempo_map)', where)
            return self.tempo_map[head]
        return None

    def assign_old_ids(self, items: list[Item]) -> None:
        """Old IDs: s + YYMMDD + source letter, and B, C… on same-ID collisions, in title order
        (the old get_unique_htmlID). Only used to key fixes, thumbnails and the report."""
        letters = {s["name"]: s.get("old_id_letter", "") for s in self.sources}
        base: dict[int, str] = {}
        for i, item in enumerate(items):
            d = item.record["date"]
            base[i] = f"s{d:%y%m%d}{letters[item.refs[0].source]}" if d else item.refs[0].key
        groups: dict[str, list[int]] = defaultdict(list)
        for i in sorted(base, key=lambda i: (items[i].titles[0], base[i])):
            groups[base[i]].append(i)
        for oid, members in groups.items():
            for n, i in enumerate(members, 1):
                items[i].old_ids = [oid if n == 1 else oid + chr(64 + n)]
                if n > 1:
                    self.log.rule("old ID got a B suffix (2 streams on the same day, old pipeline)", f"{items[i].old_ids[0]} {items[i].titles[0]}")
        for item in items:  # stream asks are keyed by old ID
            for a in item.asks:
                if a.scope == "streams":
                    a.key = item.old_ids[0]

    def merge(self, items: list[Item]) -> list[Item]:
        """Split albums -> one multi-part stream (SPEC §3.5 step 6). Only the groups come from
        migration_fixes.yaml; everything else is derived."""
        by_id = {i.old_ids[0]: i for i in items}
        for group in self.cfg.get("merge") or []:
            missing = [g for g in group if g not in by_id]
            if missing:
                raise SystemExit(f"migration_fixes.yaml merge: unknown old IDs {missing}")
            parts = [by_id[g] for g in group]
            first = parts[0]
            recs = [p.record for p in parts]
            asks: list[Ask] = []
            key = first.old_ids[0]
            ctx = [("merge", " + ".join(group))]
            titles = {re.sub(r"\s*\bPT\.?\s*\d+\s*$", "", r["title"] or "", flags=re.I) for r in recs}
            title = titles.pop() if len(titles) == 1 else None
            if title is None:
                asks.append(Ask("streams", key, "title", "merged albums have different titles", None,
                                ctx + [(f"album {i}", r["title"]) for i, r in enumerate(recs, 1)]))
            merged: dict = {"title": title}
            for f in ("date", "ranked"):
                values = {r[f] for r in recs}
                merged[f] = values.pop() if len(values) == 1 else None
                if merged[f] is None:
                    asks.append(Ask("streams", key, f, f"merged albums have different {f} values", None,
                                    ctx + [(f"album {i}", r[f]) for i, r in enumerate(recs, 1)]))
            merged["urls"], merged["songs"] = [], []
            for r in recs:
                offset = len(merged["urls"])
                merged["urls"] += r["urls"]
                for s in r["songs"]:
                    s = dict(s)
                    s["part"] = s.get("part", 1) + offset
                    merged["songs"].append(s)
            merged["public"] = any(r["public"] for r in recs)
            comments = [r["comment"] for r in recs if r.get("comment")]
            if comments:
                merged["comment"] = {lang: "; ".join(c[lang] for c in comments if c.get(lang)) or None
                                     for lang in LANGS}
            item = Item(merged, sum((p.refs for p in parts), []), sum((p.old_ids for p in parts), []),
                        sum((p.titles for p in parts), []), sum((p.songs for p in parts), []),
                        sum((p.raw_names for p in parts), []),
                        asks + [a for p in parts for a in p.asks],
                        set().union(*(p.skipped for p in parts)))
            for a in item.asks:
                if a.scope == "streams":
                    a.key = key
            self.log.rule("split albums merged into one stream (merge in migration_fixes.yaml)",
                          f"{' + '.join(group)} → {title} ({len(merged['urls'])} parts, {len(merged['songs'])} songs)")
            idx = items.index(first)
            items = [i for i in items if i not in parts]
            items.insert(idx, item)
        return items

    def finish(self, item: Item) -> None:
        """Stream fixes and answers (keyed by old ID), skips -> draft."""
        rec = item.record
        for oid, raw in zip(item.old_ids, item.titles):
            fix = self._fix("streams", oid, "stream", raw)
            if oid != item.old_ids[0]:  # answers of a merged stream live under its first old ID
                fix = {k: v for k, v in fix.items() if k != "skipped" and v[1] == "fixes"}
            self._apply(rec, fix, "streams", item.old_ids[0], f"{oid} {raw}")
            for f in fix:
                item.asks = [a for a in item.asks if not (a.scope == "streams" and resolves(f, a.field))]
            for f in fix.get("skipped", []):
                item.skipped.add(("streams", item.old_ids[0], f))
        for k in [k for k, v in rec.items() if v is None]:
            del rec[k]
        if isinstance(rec.get("comment"), dict) and not any(rec["comment"].values()):
            del rec["comment"]
        if item.skipped:
            rec["draft"] = True
        item.asks = [a for a in item.asks if (a.scope, a.key, a.field) not in item.skipped]


# --- problems and prompts ----------------------------------------------------


def pending(item: Item) -> list[Ask]:
    """Asks from the build, then validation errors, in stream order, without duplicates."""
    out: list[Ask] = list(item.asks)
    rec = item.record
    for p in model.validate_stream(rec):
        if p.level != "error":
            continue
        if p.song is None:
            out.append(Ask("streams", item.old_ids[0], p.field, p.message, p.value))
        else:
            out.append(Ask("songs", item.songs[p.song].key, p.field, p.message, p.value))
    seen, result = set(), []
    for a in out:
        k = (a.scope, a.key, a.field)
        if k in seen or k in item.skipped:
            continue
        # a link label ask covers the validation error on that link's text
        if a.field.startswith("links.") and any(x.key == a.key and x.field.startswith("link_text.") for x in out):
            continue
        seen.add(k)
        result.append(a)
    order = {r.key: i for i, r in enumerate(item.songs)}
    result.sort(key=lambda a: -1 if a.scope == "streams" else order.get(a.key, 0))
    return result


TR_FIELDS = ("genre", "comment")


def is_translated(field_name: str) -> bool:
    return field_name in TR_FIELDS or field_name.startswith("link_text.") or field_name.endswith(".text")


def convert(field_name: str, text: str) -> tuple[bool, Any, str]:
    """Typed answer -> (ok, value, error)."""
    leaf = field_name.split(".")[-1]
    if field_name in ("date", "ranked"):
        try:
            return True, dt.date.fromisoformat(text), ""
        except ValueError:
            return False, None, "expected YYYY-MM-DD"
    if leaf == "rank_true":
        return (text in RANKS, text, f"expected one of {' '.join(RANKS)}")
    if leaf == "tempo_true":
        return (text in TEMPOS, text, f"expected one of: {', '.join(TEMPOS)}")
    if leaf == "length_true":
        return (model.parse_length(text) is not None, text, "expected MM'SS")
    if field_name == "url":
        return (model.parse_video_url(text) is not None, text, "expected a YouTube or Twitch video URL")
    if leaf == "start":
        return (model.parse_time(text) is not None, text, "expected 1h02m10s, 5m03s or seconds")
    if leaf == "part":
        return (text.isdigit() and int(text) >= 1, int(text) if text.isdigit() else None, "expected a number")
    if leaf in ("public", "stats", "draft"):
        v = text.lower()
        return (v in ("y", "n", "yes", "no", "true", "false"), v in ("y", "yes", "true"), "expected y or n")
    if field_name == "urls":
        urls = text.split()
        return (bool(urls) and all(model.parse_video_url(u) for u in urls), urls, "expected video URLs, space-separated")
    return (text != "", text, "expected some text")


class Quit(Exception):
    pass


def allowed_values(field_name: str) -> str | None:
    leaf = field_name.split(".")[-1]
    if leaf == "rank":
        return " ".join(term.rank(r) for r in RANKS) + paint("  (or a free text: rank_true is asked next)", "grey")
    if leaf == "rank_true":
        return " ".join(term.rank(r) for r in RANKS)
    if leaf == "tempo_true":
        return paint(" · ", "grey").join(TEMPOS)
    if leaf == "length_true":
        return "MM'SS, e.g. 04'10"
    if field_name in ("date", "ranked"):
        return "YYYY-MM-DD"
    return None


def song_index(item: Item, key: str) -> int:
    return [r.key for r in item.songs].index(key)


def describe(a: Ask, item: Item) -> str:
    """'yt:163 Vegetables' / 's230328t BEST PIZZA…', for the recap."""
    if a.scope == "songs":
        return f"{paint(a.key, 'grey')} {item.raw_names[song_index(item, a.key)]}"
    return f"{paint(a.key, 'grey')} {item.titles[0]}"


def show_value(v: Any) -> str:
    if isinstance(v, dict):
        return paint(" / ", "grey").join(paint(x, "green") for x in v.values())
    return paint(v, "green")


LANG_NAMES = {"fr": "French", "en": "English"}


def explain(a: Ask) -> tuple[str, str, str]:
    """(short title, what is wrong in plain words, the question) for one ask."""
    f, msg, v = a.field, a.message, a.value
    leaf = f.split(".")[-1]
    if f.startswith("link_text."):
        col = COL_NAMES.get(leaf, f"column {leaf}")
        return ("link label",
                f"This song's {col} cell has its own hyperlink. The site can only link the song name, so the "
                "migration keeps it as an extra link shown with the song (the site displays these from phase 4). "
                "The link needs a short label, in French and in English.",
                "Label of the link?")
    if msg.startswith("FR and EN"):
        return (f"{f}: FR and EN differ",
                f"The French and English sheets disagree on the {f}, which should be the same in both. "
                "Type fr or en to keep one of them, or type the right value.",
                f"Right {f}?")
    if leaf in LANGS and msg == "missing translation":
        parent = f.rsplit(".", 1)[0]
        return (f"missing {LANG_NAMES[leaf]}", f"The {parent} has no {LANG_NAMES[leaf]} text.",
                f"{parent} in {LANG_NAMES[leaf]}?")
    if f == "rank_true":
        return ("standard rank",
                f"The rank {v!r} is not one of the 9 ranks. It stays as the displayed rank; the colors, filters, "
                "tier list, game and stats need a standard one, so the song needs a rank_true.",
                "Which rank counts?")
    if f == "tempo_true":
        return ("standard tempo",
                f"The tempo {v!r} is free text. Search, the filters and the game need one of the 5 standard "
                "tempos, so the song needs a tempo_true (the free text stays as the displayed tempo).",
                "Which standard tempo fits?")
    if f == "length_true":
        return ("real length",
                f"The length {v!r} is not a time like 09'40. The jukebox, the game and the stats need a real "
                "length, so the song needs a length_true (the text stays as the displayed length).",
                "Real length?")
    if f == "url":
        return ("song link",
                "The song link is missing or is not a YouTube or Twitch video URL" + (f" ({v!r})" if v else "")
                + ". It gives the song its video and its start time.",
                "Video URL of the song, with t= at the song start?")
    if f == "date":
        return ("stream date", "The stream date can't be read" + (f" ({v!r})" if v else "") + ".", "Stream date?")
    if f == "ranked":
        return ("ranked date", "The stream has no ranked date (column J).", "When was it ranked?")
    if msg == "required":
        return (f"missing {f}", f"The song or stream has no {f}.", f"{f}?")
    return (f, msg[:1].upper() + msg[1:] + (f" (now: {v!r})" if v is not None else "") + ".", f"{f}?")


def ask_user(a: Ask, item: Item, n: int, left: int) -> tuple[str, Any]:
    """('answer', value) or ('skip', None); raises Quit."""
    rec = item.record
    sid = stream_id(rec["date"], rec.get("title") or "") if rec.get("date") else "?"
    title, why, question = explain(a)
    print()
    print(term.rule(f"question {n} of {n + left - 1} · {title}"))
    print(term.field("stream", f"{paint(rec.get('title'), 'bold')}  {paint(rec.get('date'), 'cyan')}  "
                               f"{paint(f'db/{sid}.yaml', 'grey')}"))
    if a.scope == "songs":
        idx = song_index(item, a.key)
        ref = item.songs[idx]
        song_rec = (rec.get("songs") or [{}] * (idx + 1))[idx]
        r = song_rec.get("rank_true", song_rec.get("rank"))
        print(term.field("song", f"{paint(idx + 1, 'grey')} {paint(item.raw_names[idx], 'bold', 'yellow')}"
                                 + (f"  {term.rank(r)}" if r else "")))
        print(term.field("xlsm", f"{ref.file} {paint('row', 'grey')} {ref.row}"))
    else:
        print(term.field("xlsm", paint(", ", "grey").join(f"{r.file} {paint('row', 'grey')} {r.row}"
                                                           for r in item.refs)))
    print()
    print(textwrap.fill(why, width=term.width() - 2, initial_indent="  ", subsequent_indent="  "))
    lines = list(a.context)
    allowed = allowed_values(a.field)
    if allowed:
        lines.append(("allowed", allowed))
    if lines:
        print()
        pad = max(9, max(len(label) for label, _ in lines) + 2)
        for label, text in lines:
            print(term.field(label, text, pad))
    print()
    keys = [f"{paint('Enter', 'bold')} keeps the [default]"] if a.default else []
    keys += [f"{paint('s', 'bold')} skip (the stream becomes a draft)", f"{paint('q', 'bold')} quit"]
    print(f"  {paint(question, 'bold')}  " + paint(" · ", "grey").join(keys))
    sides = {label.lower(): text for label, text in a.context if label in ("FR", "EN")}

    def read(label: str, default: str | None = None) -> str:
        hint = f" {paint(f'[{default}]', 'grey')}" if default else ""
        try:
            text = term.ask(f"  {label}{hint} {paint('›', 'cyan', 'bold')} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            raise Quit
        if text == "q":
            raise Quit
        return text

    if is_translated(a.field):
        out = {}
        for lang in LANGS:
            d = (a.default or {}).get(lang)
            while True:
                text = read(paint(lang.upper(), "blue", "bold"), d)
                if text == "s":
                    return "skip", None
                text = text or (d or "")
                if text:
                    break
                print("    " + fail("expected some text"))
            out[lang] = text
        return "answer", out
    while True:
        text = read(paint(a.field.split(".")[-1], "magenta"))
        if text == "s":
            return "skip", None
        if text.lower() in sides:
            text = str(sides[text.lower()])
        good, value, err = convert(a.field, text)
        if good:
            return "answer", value
        print("    " + fail(err))


# --- fixes file --------------------------------------------------------------


def load_fixes(path: Path) -> tuple[dict, dict]:
    if not path.exists():
        raise SystemExit(f"{path} not found: the migration needs its rules file")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    answers = cfg.pop("answers", None) or {}
    return cfg, answers


def save_answers(path: Path, answers: dict) -> None:
    """Rewrite only the answers block (the last top-level key), so the rest of the file,
    comments included, stays as typed."""
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^answers:", text, re.M)
    head = text[: m.start()] if m else text.rstrip("\n") + "\n\n"
    clean_answers = {s: dict(sorted(v.items())) for s, v in answers.items() if v}
    body = model.dump_yaml({"answers": clean_answers}) if clean_answers else "answers: {}\n"
    path.write_text(head + body, encoding="utf-8")


def record_answer(answers: dict, a: Ask, item: Item, value: Any, skip: bool) -> None:
    entry = answers.setdefault(a.scope, {}).setdefault(a.key, {})
    if a.scope == "songs":
        entry.setdefault("song", item.raw_names[[r.key for r in item.songs].index(a.key)])
    else:
        entry.setdefault("stream", item.titles[0])
    if skip:
        entry.setdefault("skipped", [])
        if a.field not in entry["skipped"]:
            entry["skipped"].append(a.field)
    else:
        entry[a.field] = value


def count_answers(answers: dict) -> int:
    return sum(len([k for k in e if k not in RESERVED]) + len(e.get("skipped", []))
               for scope in answers.values() for e in scope.values())


# --- backlog and thumbnails ---------------------------------------------------


def parse_todo(path: Path, cfg: dict, log: Log) -> tuple[list[dict], list[dict]]:
    """TODO.txt -> (backlog entries, entries of the 'check' sections). Sections and the
    public line prefix come from migration_fixes.yaml."""
    bcfg = cfg.get("backlog") or {}
    sections = bcfg.get("sections") or {}
    prefix = bcfg.get("public_prefix")
    backlog, checks = [], []
    current = None
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        if s.endswith(":") and s[:-1].strip() in sections:
            current = sections[s[:-1].strip()]
            continue
        urls = re.findall(r"https?://\S+", s)
        if not urls:
            current = None  # any other heading ends the section
            continue
        if current is None:
            log.notes.append(f"TODO.txt line {n}: URL outside the known sections, ignored")
            continue
        public = bool(prefix) and s.startswith(prefix + " ")
        rest = s[len(prefix) + 1:] if public else s
        rest = " ".join(re.sub(r"https?://\S+", " ", rest).split())
        bits = [b.strip() for b in re.split(r"\s+-\s+|^-\s+|\s+-$", rest) if b.strip()]
        title, note = (bits[0] if bits else ""), ", ".join(bits[1:])
        videos = [model.parse_video_url(u) for u in urls]
        if not all(videos):
            log.notes.append(f"TODO.txt line {n}: unreadable URL, line ignored")
            continue
        entry: dict = {"title": title, "urls": [model.video_url(v.platform, v.id) for v in videos]}
        if public:
            entry["public"] = True
        if current == "skip":
            entry["skip"] = note or "yes"
        elif note:
            log.notes.append(f"TODO.txt line {n}: note {note!r} not kept")
        (checks if current == "check" else backlog).append(entry)
    return backlog, checks


def video_ids(urls: list[str]) -> set[str]:
    return {v.id for v in map(model.parse_video_url, urls) if v}


# --- report --------------------------------------------------------------------


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def rel(p: Path) -> Path:
    p = p.resolve()
    return p.relative_to(ROOT) if p.is_relative_to(ROOT) else p


def md(v: Any) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, dict):
        v = ", ".join(f"{k}: {x}" for k, x in v.items())
    return str(v).replace("|", "\\|").replace("\n", " ")


def write_report(path: Path, ctx: dict) -> None:
    items: list[Item] = ctx["items"]
    log: Log = ctx["log"]
    L: list[str] = []
    add = L.append
    add("# Migration report")
    add("")
    add(f"Written by `tools/migrate_xlsm.py` on {dt.datetime.now():%Y-%m-%d %H:%M}. Inputs: "
        + ", ".join(f"`{s['file']}`" for s in ctx["sources"]) + f", `{ctx['todo']}`, `{ctx['thumbs_src']}`.")
    add("")
    add("## Summary")
    add("")
    add(f"- **{len(items)} streams** ({ctx['n_albums']} old albums), **{ctx['n_songs']} songs**, "
        f"{plural(ctx['n_drafts'], 'draft')}.")
    add(f"- Answers: {len(ctx['given'])} given in this run, {ctx['replayed']} replayed from "
        f"`migration_fixes.yaml`, {len(ctx['skipped_now'])} skipped in this run.")
    add(f"- Fixes from `migration_fixes.yaml` applied: {sum(1 for f in log.fixes if f['origin'] == 'fixes')}.")
    add(f"- Rules applied automatically: {sum(len(v) for v in log.rules.values())} times, "
        f"{len(log.rules)} rules.")
    add(f"- Backlog: {len(ctx['backlog'])} entries ({sum(1 for b in ctx['backlog'] if 'skip' in b)} skipped). "
        f"Thumbnails: {len(ctx['thumbs'])}.")
    add(f"- Validation warnings: {len(ctx['warnings'])}.")
    add("")

    add("## Old ID → new stream")
    add("")
    add("| old ID | xlsm row | new ID | title | songs |")
    add("|---|---|---|---|---|")
    for item in items:
        for oid, ref, raw in zip(item.old_ids, item.refs, item.titles):
            add(f"| {oid} | {ref.key} | {ctx['ids'][id(item)]} | {md(raw)} | "
                f"{len(item.record.get('songs', []))} |")
    add("")

    def table(title: str, rows: list[dict], origin: str) -> None:
        add(f"## {title}")
        add("")
        rows = [f for f in rows if f["origin"] == origin]
        if not rows:
            add("None.")
            add("")
            return
        add("| where | field | value | why |")
        add("|---|---|---|---|")
        for f in rows:
            add(f"| {md(f['where'])} | {f['field']} | {md(f['value'])} | {md(f.get('why') or '')} |")
        add("")

    table("Fixes from migration_fixes.yaml", log.fixes, "fixes")
    table("Answers (from the answers block of migration_fixes.yaml)", log.fixes, "answers")

    add("## Skipped: streams written as drafts")
    add("")
    drafts = [i for i in items if i.record.get("draft")]
    if not drafts:
        add("None.")
    for item in drafts:
        add(f"- `db/{ctx['ids'][id(item)]}.yaml` ({item.record.get('title')}). Still to fix by hand:")
        for scope, key, f in sorted(item.skipped):
            add(f"  - {scope[:-1]} {key}: {f}")
        undrafted = dict(item.record, draft=False)
        for p in model.validate_stream(undrafted):
            if p.level == "error":
                add(f"  - {p.where(undrafted)}: {p.message}")
    add("")

    add("## Rules applied automatically")
    add("")
    for name, wheres in sorted(log.rules.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        add(f"### {md(name)} ({len(wheres)})")
        add("")
        for w in wheres:
            add(f"- {md(w)}")
        add("")

    add("## Validation warnings")
    add("")
    if not ctx["warnings"]:
        add("None.")
    for w in ctx["warnings"]:
        add(f"- {md(w)}")
    add("")

    add("## Notes")
    add("")
    if not log.notes:
        add("None.")
    for n in log.notes:
        add(f"- {md(n)}")
    add("")

    add("## Thumbnails")
    add("")
    add(f"{len(ctx['thumbs'])} entries in `data/thumbnails.yaml`, keyed by the video ID of each stream's first part.")
    for line in ctx["thumb_notes"]:
        add(f"- {md(line)}")
    add("")

    add("## Backlog")
    add("")
    add(f"`backlog.yaml`: {len(ctx['backlog'])} entries from `{ctx['todo']}` "
        f"({sum(1 for b in ctx['backlog'] if 'skip' in b)} with `skip`).")
    for line in ctx["backlog_notes"]:
        add(f"- {md(line)}")
    add("")
    path.write_text("\n".join(L), encoding="utf-8")


# --- main ----------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-input", action="store_true", help="ask nothing; nothing is saved")
    ap.add_argument("--dry-run", action="store_true", help="write nothing")
    ap.add_argument("--out", type=Path, default=ROOT, help="output root (default: the datafactory folder)")
    ap.add_argument("--fixes", type=Path, default=FIXES, help=argparse.SUPPRESS)
    args = ap.parse_args()
    out = args.out.resolve()
    save = not (args.no_input or args.dry_run)

    cfg, answers = load_fixes(args.fixes)
    inputs = cfg.get("inputs") or {}
    sources = inputs.get("sources") or []
    if not sources:
        raise SystemExit("migration_fixes.yaml: inputs.sources is empty")
    replayed = count_answers(answers)

    modes = [m for m, on in (("dry run", args.dry_run), ("no input", args.no_input)) if on]
    print(paint("datafactory", "bold") + paint(" · migrate the legacy xlsm to YAML", "grey")
          + (f"  {paint('(' + ', '.join(modes) + ')', 'yellow')}" if modes else ""))
    rows = {}
    for src in sources:
        term.status(f"  {paint('reading', 'grey')} {src['file']} …")
        rows[src["name"]] = read_xlsm(ROOT / src["file"])
        term.done("  " + ok(f"read {src['file']}"))

    given, skipped_now, defaulted = [], [], []
    n = 0
    quit_early = False
    while True:
        builder = Builder(cfg, answers, sources, rows)
        items = builder.build()
        todo = [(item, a) for item in items for a in pending(item)]
        if not todo:
            break
        item, a = todo[0]
        n += 1
        if args.no_input:
            if a.field.startswith("link_text.") and a.default:
                record_answer(answers, a, item, dict(a.default), skip=False)
                defaulted.append(a)
            else:
                record_answer(answers, a, item, None, skip=True)
                skipped_now.append(a)
            continue
        try:
            kind, value = ask_user(a, item, n, len(todo))
        except Quit:
            quit_early = True
            break
        record_answer(answers, a, item, value, skip=(kind == "skip"))
        if save:
            save_answers(args.fixes, answers)
        noted = "saved" if save else "noted, not saved"
        if kind == "skip":
            skipped_now.append(a)
            print("  " + warn(f"skipped ({noted}): this stream will be written as a draft"))
        else:
            given.append((a, describe(a, item), value))
            print("  " + ok(noted))

    log = builder.log
    if quit_early:
        print("\n  " + warn(f"quit: the answers so far are saved in {rel(args.fixes)}; nothing else was written"
                            if save else "quit: nothing was written"))
        return 1

    # IDs, checks, round trip
    ids: dict[int, str] = {}
    seen: dict[str, Item] = {}
    for item in items:
        rec = item.record
        sid = stream_id(rec["date"], rec.get("title") or "") if rec.get("date") else f"undated_{item.old_ids[0]}"
        if sid in seen:
            raise SystemExit(f"ID collision: {sid} for {seen[sid].old_ids} and {item.old_ids}. "
                             "Change one title in migration_fixes.yaml (streams: <old ID>: title: …).")
        seen[sid] = item
        ids[id(item)] = sid
        text = model.dump_stream(rec)
        if yaml.safe_load(text) != model.canonical(rec):
            raise SystemExit(f"internal error: {sid} does not read back identically")
    warnings_ = [f"{ids[id(i)]}: {p.where(i.record)}: {p.message}"
                 for i in items for p in model.validate_stream(i.record) if p.level == "warning"]

    # backlog
    todo_path = ROOT / inputs["todo"]
    backlog, checks = parse_todo(todo_path, cfg, log)
    db_videos = {vid: ids[id(i)] for i in items for vid in video_ids(i.record.get("urls", []))}
    backlog_notes = []
    for b in backlog:
        hit = [db_videos[v] for v in video_ids(b["urls"]) if v in db_videos]
        if hit:
            backlog_notes.append(f"{b['title']}: already in db ({', '.join(hit)}), so it counts as done")
    for c in checks:
        hit = [db_videos[v] for v in video_ids(c["urls"]) if v in db_videos]
        backlog_notes.append(f"RANKED {c['title']}: " + (f"found ({', '.join(hit)})" if hit else "**NOT found in db**"))

    # thumbnails
    thumbs_src = next((p for p in inputs.get("thumbnails") or [] if (ROOT / p).exists()), None)
    old_thumbs = yaml.safe_load((ROOT / thumbs_src).read_text(encoding="utf-8")) if thumbs_src else {}
    thumbs, used, thumb_notes = {}, set(), []
    if not thumbs_src:
        thumb_notes.append("old thumbnail cache not found: `build` will fetch them all")
    for item in items:
        first = model.parse_video_url((item.record.get("urls") or [None])[0])
        used.update(item.old_ids)
        oid = item.old_ids[0]
        if first and isinstance(old_thumbs.get(oid), str):
            thumbs[first.id] = old_thumbs[oid].strip()
            if thumbs[first.id] != old_thumbs[oid]:
                log.rule("thumbnail URL: surrounding whitespace removed (old youtube-dl output)",
                         f"{oid} {ids[id(item)]}")
        elif first:
            thumb_notes.append(f"{ids[id(item)]}: no cached thumbnail (build fetches it)")
        for extra in item.old_ids[1:]:
            if extra in old_thumbs:
                thumb_notes.append(f"{extra}: thumbnail dropped (merged into {ids[id(item)]}, which uses {oid}'s)")
    for oid in old_thumbs:
        if oid not in used:
            thumb_notes.append(f"{oid}: old entry matches no stream, dropped")

    n_songs = sum(len(i.record.get("songs", [])) for i in items)
    n_drafts = sum(1 for i in items if i.record.get("draft"))
    ctx = dict(items=items, log=log, ids=ids, sources=sources, todo=inputs["todo"], thumbs_src=thumbs_src,
               n_albums=sum(len(i.old_ids) for i in items), n_songs=n_songs, n_drafts=n_drafts,
               given=given, skipped_now=skipped_now, replayed=replayed, backlog=backlog,
               backlog_notes=backlog_notes, thumbs=thumbs, thumb_notes=thumb_notes, warnings=warnings_)

    if not args.dry_run:
        db = out / "db"
        tmp = out / "db.new"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        for item in items:
            model.write_stream(tmp / f"{ids[id(item)]}.yaml", item.record)
        if db.exists():
            stray = [p.name for p in db.iterdir() if p.suffix != ".yaml"]
            if stray:
                shutil.rmtree(tmp)
                raise SystemExit(f"db/ holds files that are not .yaml ({', '.join(stray)}); move them first")
            shutil.rmtree(db)
        tmp.rename(db)
        (out / "data").mkdir(exist_ok=True)
        (out / "data" / "thumbnails.yaml").write_text(
            "# Thumbnail cache: video ID of a stream's first part -> image URL. `build` adds missing ones.\n"
            + model.dump_yaml(dict(sorted(thumbs.items()))), encoding="utf-8")
        (out / "backlog.yaml").write_text(
            f"# Streams to rank (from {inputs['todo']}). An entry is done once a db/ stream uses one of its URLs.\n"
            + model.dump_yaml(backlog), encoding="utf-8")
        (out / "legacy").mkdir(exist_ok=True)
        write_report(out / "legacy" / "migration_report.md", ctx)

    # recap
    drafts = [i for i in items if i.record.get("draft")]
    n_fixes = sum(1 for f in log.fixes if f["origin"] == "fixes")
    print()
    print(term.rule("recap", "yellow" if drafts or skipped_now else "green"))
    target = "" if args.dry_run else paint(f" → {rel(out / 'db')}/", "grey")
    print("  " + ok(f"{paint(len(items), 'bold')} streams · {paint(n_songs, 'bold')} songs{target}"))
    print("  " + ok(f"backlog {paint(len(backlog), 'bold')} entries · thumbnails {paint(len(thumbs), 'bold')}"))
    if drafts:
        print("  " + warn(f"{paint(len(drafts), 'bold')} {'draft' if len(drafts) == 1 else 'drafts'}, to fix by hand "
                          "(the report says what is missing):"))
        for i in drafts:
            print(term.field("", paint(f"db/{ids[id(i)]}.yaml", "yellow")))
    else:
        print("  " + ok("no drafts"))
    print()
    parts = [f"{paint(len(given), 'bold')} given now", f"{paint(replayed, 'bold')} replayed",
             f"{paint(len(skipped_now), 'bold')} skipped"]
    if defaulted:
        parts.append(f"{paint(len(defaulted), 'bold')} link labels defaulted (not saved)")
    print(term.field("answers", paint(" · ", "grey").join(parts)))
    for a, where, value in given:
        print(term.field("", f"{where}  {paint(a.field, 'magenta')} = {show_value(value)}"))
    for a in skipped_now:
        print(term.field("", warn(f"{paint(a.key, 'grey')} {paint(a.field, 'magenta')} skipped: {a.message}")))
    print(term.field("fixes", f"{paint(n_fixes, 'bold')} from {rel(args.fixes)}"))
    print(term.field("auto", f"{paint(sum(len(w) for w in log.rules.values()), 'bold')} changes made by the "
                             "legacy rules, nothing to do (details in the report):"))
    for name, wheres in sorted(log.rules.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        print(term.field("", f"{paint(str(len(wheres)).rjust(4), 'cyan')}  {name}"))
    print()
    if warnings_ or log.notes:
        print("  " + warn(f"{plural(len(warnings_), 'validation warning')} · {plural(len(log.notes), 'note')}: "
                          "see the report"))
    if args.dry_run:
        print("  " + warn("dry run: nothing written"))
    else:
        print(term.field("report", paint(rel(out / "legacy" / "migration_report.md"), "cyan", "underline")))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n" + fail("interrupted: nothing was written"), file=sys.stderr)
        sys.exit(130)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(fail(e.code), file=sys.stderr)
            sys.exit(2)
        raise
