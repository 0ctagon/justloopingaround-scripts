"""``datafactory check [--fix]``: validate ``db/*.yaml``, and fix problems one by one.

``check`` lists every problem with its context. ``check --fix`` goes through the errors,
then the warnings that have a proposed fix (stray spaces), asks for each value and writes
it into the file at once. ``s`` skips a problem, ``q`` stops. A recap of what changed, what
was skipped and what is left is printed and saved to ``out/fix-recap-<date-time>.md``.
"""

from __future__ import annotations

import copy
import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from datafactory import config, ids, model, term
from datafactory.term import fail, ok, paint, warn

NAME_OUT_OF_DATE = "file name out of date"

# --- loading and problems ----------------------------------------------------------


@dataclass
class File:
    path: Path
    stream: Any = None  # the record; None when the YAML can't be read
    load_error: str | None = None

    @property
    def name(self) -> str:
        return config.rel(self.path)

    def title(self) -> str:
        s = self.stream if isinstance(self.stream, dict) else {}
        date = s.get("date")
        return f"{s.get('title', '?')}" + (f" · {date}" if date else "")


def load(db_dir: Path) -> list[File]:
    files = []
    for path in sorted(db_dir.glob("*.yaml")):
        try:
            files.append(File(path, model.load_stream(path)))
        except yaml.YAMLError as e:
            files.append(File(path, None, yaml_error(e)))
    return files


def yaml_error(e: yaml.YAMLError) -> str:
    mark = getattr(e, "problem_mark", None)
    where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""
    return f"not valid YAML: {where}{getattr(e, 'problem', None) or e}"


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    try:
        return dt.date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def expected_name(stream: Any) -> str | None:
    """The file name (without .yaml) that the stream's date and title give today."""
    if not isinstance(stream, dict):
        return None
    date, title = _as_date(stream.get("date")), stream.get("title")
    if date is None or not isinstance(title, str) or not title.strip():
        return None
    return ids.stream_id(date, title)


def problems(f: File, overlaps: bool = False) -> list[model.Problem]:
    """Every problem of one file: validation, plus the file name check."""
    if f.load_error:
        return [model.Problem("error", "", f.load_error)]
    out = model.validate_stream(f.stream, overlaps)
    name = expected_name(f.stream)
    if name and name != f.path.stem:
        out.append(model.Problem("warning", "file name", f"{NAME_OUT_OF_DATE}: title and date now give "
                                 f"{name}.yaml (renaming the file changes the stream's ID)", f.path.name))
    return out


def counts(files: list[File], overlaps: bool = False) -> tuple[int, Counter]:
    """(number of errors, warnings by kind)."""
    errors, warnings = 0, Counter()
    for f in files:
        for p in problems(f, overlaps):
            if p.level == "error":
                errors += 1
            else:
                warnings[kind(p)] += 1
    return errors, warnings


def kind(p: model.Problem) -> str:
    """A short name for a kind of warning, for the summary."""
    if p.message == model.SPACES:
        return "stray spaces"
    if p.message.startswith(NAME_OUT_OF_DATE):
        return "file names out of date"
    if "previous song" in p.message:
        return "overlapping songs"
    return re.sub(r"\d+", "N", p.message)


def summary(errors: int, warnings: Counter) -> str:
    n_warn = sum(warnings.values())
    head = fail(f"{paint(errors, 'bold')} errors") if errors else ok(f"{paint(0, 'bold')} errors")
    if not n_warn:
        return f"{head}, 0 warnings"
    detail = ", ".join(f"{n} {k}" for k, n in warnings.most_common())
    return f"{head}, {paint(n_warn, 'yellow', 'bold')} warnings ({detail})"


# --- printing ----------------------------------------------------------------------


def short(value: Any, n: int = 70) -> str:
    s = "(none)" if value is None else repr(value) if isinstance(value, str) else str(value)
    return s if len(s) <= n else s[: n - 1] + "…"


def song_label(stream: Any, i: int | None) -> str:
    if i is None or not isinstance(stream, dict) or not isinstance(stream.get("songs"), list):
        return ""
    songs = stream["songs"]
    name = songs[i].get("name") if i < len(songs) and isinstance(songs[i], dict) else None
    return f"song {i + 1}" + (f" · {name}" if name is not None else "")


def problem_line(f: File, p: model.Problem) -> str:
    icon = paint("✗", "red", "bold") if p.level == "error" else paint("!", "yellow", "bold")
    where = song_label(f.stream, p.song)
    out = f"  {icon} " + (f"{paint(where, 'grey')} " if where else "")
    out += (f"{paint(p.field, 'magenta')}: " if p.field else "") + p.message
    if p.value is not None and p.field != "file name":
        out += f"  {paint(short(p.value), 'yellow')}"
    if p.suggest is not None:
        out += f" {paint('→', 'grey')} {paint(short(p.suggest), 'green')}"
    return out


def report(files: list[File], warnings_too: bool = True, overlaps: bool = False) -> tuple[int, Counter]:
    """Print every problem, grouped by file. Returns counts()."""
    for f in files:
        shown = [p for p in problems(f, overlaps) if warnings_too or p.level == "error"]
        if not shown:
            continue
        print(f"{paint(f.name, 'bold')}  {paint(f.title(), 'grey')}")
        for p in shown:
            print(problem_line(f, p))
    return counts(files, overlaps)


# --- --fix ---------------------------------------------------------------------------


class Skip(Exception):
    pass


class Quit(Exception):
    pass


KEEP = object()  # Enter in the first question of a free rank/length/tempo: keep the text
TRUE_OF = {"rank_true": "rank", "length_true": "length", "tempo_true": "tempo"}
STANDARD = {"rank": " ".join(model.RANKS), "tempo": ", ".join(model.TEMPOS), "length": "MM'SS"}
IS_NOT = {"rank": f"one of {STANDARD['rank']}", "tempo": f"one of: {STANDARD['tempo']}", "length": "MM'SS"}
TRANSLATED = ("genre", "comment")  # song fields; and the stream comment


@dataclass
class Change:
    file: str
    where: str
    field: str
    old: Any
    new: Any


@dataclass
class Left:
    file: str
    where: str
    field: str
    message: str
    value: Any


@dataclass
class Fixer:
    files: list[File]
    ask: Callable[[str], str] = term.ask
    changed: list[Change] = field(default_factory=list)
    skipped: list[Left] = field(default_factory=list)
    by_hand: list[Left] = field(default_factory=list)  # problems a single value can't fix
    quit: bool = False
    _seen: set = field(default_factory=set)

    # which problems --fix goes through
    def pending(self, f: File, level: str) -> list[model.Problem]:
        return [p for p in problems(f) if p.level == level and self.key(f, p) not in self._seen
                and (level == "error" or p.suggest is not None)]

    @staticmethod
    def key(f: File, p: model.Problem) -> tuple:
        return (f.path, p.song, p.field, p.message)

    def left_count(self, level: str) -> int:
        return sum(len(self.pending(f, level)) for f in self.files)

    def run(self) -> None:
        try:
            for level in ("error", "warning"):
                for f in self.files:
                    while todo := self.pending(f, level):
                        p = todo[0]
                        self._seen.add(self.key(f, p))
                        if not fixable(f, p):
                            self.by_hand.append(self.left(f, p))
                            continue
                        try:
                            self.one(f, p, level)
                        except Skip:
                            self.skipped.append(self.left(f, p))
                            print("  " + paint("skipped", "yellow"))
        except Quit:
            self.quit = True

    def left(self, f: File, p: model.Problem) -> Left:
        return Left(f.name, song_label(f.stream, p.song) or "stream", p.field, p.message, p.value)

    # one problem
    def one(self, f: File, p: model.Problem, level: str) -> None:
        left = self.left_count(level) + 1
        label = "error" if level == "error" else "warning"
        print()
        print(term.rule(f"{label} · {left} left", "red" if level == "error" else "yellow"))
        print(term.field("file", f.name))
        print(term.field("stream", f.title()))
        rec = f.stream["songs"][p.song] if p.song is not None else None
        if rec is not None:
            extra = " · ".join(str(x) for x in (rec.get("start"), rec.get("rank")) if x is not None)
            name = f" · {rec['name']}" if rec.get("name") is not None else ""
            print(term.field("song", f"{p.song + 1}{name}" + (paint(f"  {extra}", "grey") if extra else "")))
        print(term.field("field", paint(p.field, "magenta")))
        print(term.field("problem", p.message))
        print(term.field("value", paint(short(p.value, 200), "yellow")))
        target = rec if rec is not None else f.stream
        other = sibling(target, p.field)
        if other is not None:
            print(term.field(other[0], paint(short(other[1], 200), "grey")))

        if p.message == "unknown field" or p.message.startswith("unknown language"):
            return self.rename(f, p, target)
        if p.field in TRUE_OF and p.message.startswith("required because"):
            return self.free_pair(f, p, target)
        if p.field in TRANSLATED or re.fullmatch(r"links\.\d+\.text", p.field):
            return self.translated(f, p, target)
        return self.value(f, p, target, default=p.suggest)

    def prompt(self, label: str, default: Any = None, hint: str | None = None) -> Any:
        """A typed answer; the default on Enter. Raises Skip on 's', Quit on 'q'."""
        while True:
            tail = []
            if default is KEEP:
                tail.append("Enter keeps it")
            elif default is not None:
                tail.append(f"Enter = {short(default, 40)}")
            tail += ["s skip", "q quit"]
            if hint:
                print(term.field("", paint(hint, "grey")))
            try:
                ans = self.ask(f"  {paint(label, 'cyan', 'bold')} {paint('(' + ', '.join(tail) + ')', 'grey')} "
                               f"{paint('›', 'cyan', 'bold')} ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                raise Quit from None
            if ans == "s":
                raise Skip
            if ans == "q":
                raise Quit
            if ans in ("\\s", "\\q"):  # the letter itself as a value
                return ans[1:]
            if ans:
                return ans
            if default is not None:
                return default
            print("  " + warn("type a value, or s to skip, q to quit"))

    def apply(self, f: File, p: model.Problem, target: dict, path: str, new: Any) -> bool:
        """Set the value if it clears the problem; then write the file. False if it doesn't."""
        trial = copy.deepcopy(f.stream)
        trial_target = trial["songs"][p.song] if p.song is not None else trial
        set_path(trial_target, path, new)
        still = [q for q in model.validate_stream(trial) if q.song == p.song and q.level == p.level
                 and (q.field == path or q.field.startswith(path + "."))]
        if still:
            print("  " + fail(f"still wrong: {paint(still[0].field, 'magenta')}: {still[0].message}"))
            return False
        old = get_path(target, path)
        set_path(target, path, new)
        model.write_stream(f.path, f.stream)
        self.changed.append(Change(f.name, song_label(f.stream, p.song) or "stream", path, old, new))
        print("  " + ok(f"{paint(path, 'magenta')} = {paint(short(new), 'green')} {paint('written', 'grey')}"))
        return True

    def value(self, f: File, p: model.Problem, target: dict, default: Any = None, path: str | None = None) -> None:
        path = path or p.field
        typ = field_type(path)
        hint = {"date": "a date YYYY-MM-DD", "bool": "true or false", "part": "a part number",
                "start": "a time like 1h02m10s, 5m03s or seconds", "rank_true": STANDARD["rank"],
                "tempo_true": STANDARD["tempo"], "length_true": "MM'SS", "rank": STANDARD["rank"],
                "urls": "the video URL of part 1"}.get(leaf(path) if typ == "text" else typ)
        while True:
            ans = self.prompt(path, default, hint)
            new = parse_answer(ans, typ) if isinstance(ans, str) and ans is not default else ans
            if new is None:
                print("  " + warn(f"not {hint}"))
                continue
            if self.apply(f, p, target, path, new):
                return

    def translated(self, f: File, p: model.Problem, target: dict) -> None:
        """A whole {fr, en} value: ask both texts."""
        cur = get_path(target, p.field)
        while True:
            pair = {}
            for lang in model.LANGS:
                default = cur.get(lang) if isinstance(cur, dict) else cur if isinstance(cur, str) and lang == "fr" else None
                pair[lang] = self.prompt(f"{p.field}.{lang}", default)
            if self.apply(f, p, target, p.field, pair):
                return

    def free_pair(self, f: File, p: model.Problem, target: dict) -> None:
        """rank/length/tempo is free text without its *_true: replace the text, or keep it and give *_true."""
        base = TRUE_OF[p.field]
        cur = target.get(base)
        print(term.field("", paint(f"{base} {short(cur)} is not {IS_NOT[base]}. Type the {base} to use, "
                                   f"or press Enter to keep {short(cur)} as display text; {p.field} is asked next.",
                                   "grey")))
        while True:
            ans = self.prompt(base, KEEP)
            if ans is KEEP:
                break
            trial = copy.deepcopy(target)
            trial[base] = ans
            if not [q for q in model.validate_stream({**f.stream, "songs": [trial]}) if q.field == base and q.level == "error"]:
                old = target.get(base)
                target[base] = ans
                model.write_stream(f.path, f.stream)
                self.changed.append(Change(f.name, song_label(f.stream, p.song), base, old, ans))
                print("  " + ok(f"{paint(base, 'magenta')} = {paint(short(ans), 'green')} {paint('written', 'grey')}"))
                if _standard(base, ans):
                    return
                break
            print("  " + fail(f"not a valid {base}"))
        self.value(f, p, target, path=p.field)

    def rename(self, f: File, p: model.Problem, target: dict) -> None:
        """An unknown field: rename it (typo) or delete it with '-'."""
        parent_path, _, name = p.field.rpartition(".")
        parent = get_path(target, parent_path) if parent_path else target
        if not parent_path:
            known = model.SONG_KEYS if p.song is not None else model.STREAM_KEYS
        elif leaf(parent_path) in ("comment", "genre", "tempo", "text"):
            known = model.LANGS
        else:
            known = ("url", "text")  # a link
        while True:
            ans = self.prompt(f"rename {name} to", hint=f"one of: {', '.join(known)}; or - to delete the field")
            if ans == "-":
                del parent[name]
                new = "(deleted)"
            elif ans in known and ans not in parent:
                parent[ans] = parent.pop(name)
                new = ans
            else:
                print("  " + warn("not a known field name, or it is already set"))
                continue
            model.write_stream(f.path, f.stream)
            self.changed.append(Change(f.name, song_label(f.stream, p.song) or "stream", p.field, name, new))
            print("  " + ok(f"{paint(name, 'magenta')} → {paint(new, 'green')} {paint('written', 'grey')}"))
            return


def _standard(base: str, value: Any) -> bool:
    if base == "rank":
        return value in model.RANKS
    if base == "tempo":
        return value in model.TEMPOS
    return model.parse_length(value) is not None


def fixable(f: File, p: model.Problem) -> bool:
    """Whether one typed value can fix the problem; the rest is left for a hand edit."""
    if f.load_error or not p.field or p.field == "songs":
        return False
    if p.field == "urls" and p.message != "required":
        return False  # mixed platforms, or not a list
    if p.field == "links" or re.fullmatch(r"links\.\d+", p.field):
        return False
    return p.message != "a song must be a mapping"


def leaf(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def field_type(path: str) -> str:
    name = leaf(path)
    if name in ("date", "ranked"):
        return "date"
    if name in ("public", "stats", "draft"):
        return "bool"
    if name in ("part", "start"):
        return name
    if path == "urls":
        return "urls"
    return "text"


def parse_answer(ans: str, typ: str) -> Any:
    """The typed text as the field's value; None when it can't be one."""
    if typ == "date":
        return _as_date(ans) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ans) else None
    if typ == "bool":
        return {"true": True, "yes": True, "y": True, "false": False, "no": False, "n": False}.get(ans.lower())
    if typ == "part":
        return int(ans) if ans.isdigit() else None
    if typ == "start":
        t = model.parse_time(ans)
        return model.format_time(t) if t is not None else None
    if typ == "urls":
        return [ans]
    return ans


def _step(obj: Any, key: str) -> Any:
    if isinstance(obj, list):
        i = int(key)
        return obj[i] if i < len(obj) else None
    return obj.get(key) if isinstance(obj, dict) else None


def get_path(obj: Any, path: str) -> Any:
    for key in path.split(".") if path else []:
        obj = _step(obj, key)
    return obj


def set_path(obj: Any, path: str, value: Any) -> None:
    keys = path.split(".")
    for key in keys[:-1]:
        nxt = _step(obj, key)
        if not isinstance(nxt, (dict, list)):
            nxt = {}
            if isinstance(obj, list):
                obj[int(key)] = nxt
            else:
                obj[key] = nxt
        obj = nxt
    if isinstance(obj, list):
        obj[int(keys[-1])] = value
    else:
        obj[keys[-1]] = value


def sibling(target: dict, path: str) -> tuple[str, Any] | None:
    """For a translation (…fr / …en), the other language and its text, as context."""
    head, _, lang = path.rpartition(".")
    if lang not in model.LANGS:
        return None
    other = [x for x in model.LANGS if x != lang][0]
    value = get_path(target, f"{head}.{other}")
    return (other, value) if value is not None else None


# --- recap ---------------------------------------------------------------------------


def recap(fixer: Fixer, files: list[File], when: dt.datetime | None = None) -> Path:
    """Print the recap and save it as markdown in out/. Returns the saved file."""
    when = when or dt.datetime.now()
    errors, warnings = counts(files)
    n_warn = sum(warnings.values())
    md = [f"# check --fix recap, {when:%Y-%m-%d %H:%M}", ""]

    print()
    print(term.rule("recap" + (" (stopped with q)" if fixer.quit else ""), "cyan"))

    def section(title: str, items: list, line_term: Callable, line_md: Callable, note: str = "") -> None:
        print(f"  {paint(title.ljust(9), 'bold')}{paint(len(items), 'bold')}" + (paint(f"  {note}", "grey") if note else ""))
        md.append(f"## {title} ({len(items)})" + (f": {note}" if note else ""))
        md.append("")
        for x in items:
            print(f"    {line_term(x)}")
            md.append(f"- {line_md(x)}")
        md.append("")

    section("changed", fixer.changed,
            lambda c: f"{c.file}  {paint(c.where, 'grey')}  {paint(c.field, 'magenta')}  "
                      f"{paint(short(c.old, 50), 'red')} {paint('→', 'grey')} {paint(short(c.new, 50), 'green')}",
            lambda c: f"`{c.file}` · {c.where} · `{c.field}`: {short(c.old, 200)} → {short(c.new, 200)}")
    lefts = [("skipped", fixer.skipped, "still to fix by hand"),
             ("by hand", fixer.by_hand, "one value can't fix these: edit the file")]
    for title, items, note in lefts:
        section(title, items,
                lambda x: f"{x.file}  {paint(x.where, 'grey')}  {paint(x.field or '-', 'magenta')}  {x.message}"
                          + (f"  {paint(short(x.value, 50), 'yellow')}" if x.value is not None else ""),
                lambda x: f"`{x.file}` · {x.where} · `{x.field or '-'}`: {x.message}"
                          + (f" ({short(x.value, 200)})" if x.value is not None else ""),
                note)
    left = f"{errors} errors, {n_warn} warnings" + (f" ({', '.join(f'{n} {k}' for k, n in warnings.most_common())})"
                                                     if n_warn else "")
    print(f"  {paint('left'.ljust(9), 'bold')}{left}" + paint("  (datafactory check lists them)", "grey"))
    md += ["## left", "", left, ""]

    config.OUT.mkdir(exist_ok=True)
    path = config.OUT / f"fix-recap-{when:%Y-%m-%d_%H%M%S}.md"
    path.write_text("\n".join(md), encoding="utf-8")
    print(f"  {paint('saved'.ljust(9), 'bold')}{config.rel(path)}")
    return path
