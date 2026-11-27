"""datafactory check: each kind of problem with its context, --fix with typed answers and its recap,
a file that isn't valid YAML, the exit codes."""

from __future__ import annotations

import builtins
import datetime as dt

import pytest
from conftest import URL, song, stream

from datafactory import cli, model

TWITCH = "https://www.twitch.tv/videos/123456789"
SID = "20250310_sunday-stream-time"
HEADER = f"db/{SID}.yaml  SUNDAY STREAM TIME · 2025-03-10"
BROKEN_YAML = "title: [unclosed\ndate: 2025-03-12\n"


def run(*args: str) -> int:
    return cli.main(["check", *args])


@pytest.mark.parametrize("record, line", [
    (stream(titel="X"), "✗ titel: unknown field  'X'"),
    (stream(ranked=None), "✗ ranked: required"),
    (stream(ranked="2025-13-45"), "✗ ranked: must be a date YYYY-MM-DD  '2025-13-45'"),
    (stream(public="yes"), "✗ public: must be true or false  'yes'"),
    (stream(comment={"fr": "salut"}), "✗ comment.en: missing translation"),
    (stream(urls=["https://example.com/x"]), "✗ urls.0: not a YouTube or Twitch video URL  'https://example.com/x'"),
    (stream(urls=[URL, TWITCH]), "✗ urls: all parts must be on the same platform  ['https://www.youtube.com"),
    (stream(songs="none"), "✗ songs: must be a list  'none'"),
    (stream(songs=["just text"]), "✗ song 1 a song must be a mapping  'just text'"),
    (stream(songs=[song(rnak="S")]), "✗ song 1 · First groove rnak: unknown field  'S'"),
    (stream(songs=[song(name=None)]), "✗ song 1 name: required"),
    (stream(songs=[song(name=1999)]),
     "✗ song 1 · 1999 name: must be text (quote it if YAML reads it as a number or true/false)  1999"),
    (stream(songs=[song(part=2)]), "✗ song 1 · First groove part: must be a part number from 1 to 1  2"),
    (stream(songs=[song(start="soon")]),
     "✗ song 1 · First groove start: must be a time like 1h02m10s, 5m03s or a number of seconds  'soon'"),
    (stream(songs=[song(rank="S - D")]),
     "✗ song 1 · First groove rank_true: required because rank is not one of S A+ A B+ B C+ C D I  'S - D'"),
    (stream(songs=[song(rank_true="Z")]), "✗ song 1 · First groove rank_true: must be one of S A+ A B+ B C+ C D I  'Z'"),
    (stream(songs=[song(length="cut")]),
     "✗ song 1 · First groove length_true: required because length is not MM'SS  'cut'"),
    (stream(songs=[song(length_true="9")]), "✗ song 1 · First groove length_true: must be MM'SS  '9'"),
    (stream(songs=[song(tempo="fast then slow")]),
     "✗ song 1 · First groove tempo_true: required because tempo is not one of: slow, medium slow, medium, "
     "medium fast, fast  'fast then slow'"),
    (stream(songs=[song(genre={"fr": "funk", "en": "funk", "de": "Funk"})]),
     "✗ song 1 · First groove genre.de: unknown language (expected fr, en)  'Funk'"),
    (stream(songs=[song(links=[{"url": "nope", "text": {"fr": "vidéo"}}])]),
     "✗ song 1 · First groove links.0.url: must be a URL  'nope'"),
    (stream(songs=[song(links=[{"url": "nope", "text": {"fr": "vidéo"}}])]),
     "✗ song 1 · First groove links.0.text.en: missing translation"),
    (stream(draft=True, songs=[song(start="soon")]),  # a draft may miss fields, never hold wrong values
     "✗ song 1 · First groove start: must be a time like 1h02m10s, 5m03s or a number of seconds  'soon'"),
])
def test_each_error_is_listed_under_its_file_with_the_song_and_value(project, capsys, record, line):
    project.write(SID, record)
    assert run() == 1
    out = capsys.readouterr().out
    assert f"{HEADER}\n" in out
    assert f"\n  {line}" in out
    assert "datafactory check --fix goes through them one by one" in out


@pytest.mark.parametrize("args, sid, record, line, summary", [
    ((), SID, stream(songs=[song(name="First  groove")]),
     "! song 1 · First  groove name: stray spaces (at the start or end, or doubled)  'First  groove' → 'First groove'",
     "1 stray spaces"),
    ((), "20250310_old-title", stream(),
     "! file name: file name out of date: title and date now give 20250310_sunday-stream-time.yaml "
     "(renaming the file changes the stream's ID)",
     "1 file names out of date"),
    (("--overlap-check",), SID, stream(songs=[song(start="1m00s", length="10'00"), song(start="2m00s")]),
     "! song 2 · First groove start: overlaps the previous song by 540 s  '2m00s'", "1 overlapping songs"),
])
def test_warnings_are_listed_and_exit_zero(project, capsys, args, sid, record, line, summary):
    project.write(sid, record)
    assert run(*args) == 0
    out = capsys.readouterr().out
    assert f"\n  {line}\n" in out
    assert f"1 files: ✓ 0 errors, 1 warnings ({summary})" in out


def test_overlaps_only_with_the_option(project, capsys):
    project.write(SID, stream(songs=[song(start="1m00s", length="10'00"), song(start="2m00s")]))
    assert run() == 0
    assert "1 files: ✓ 0 errors, 0 warnings" in capsys.readouterr().out


def test_a_file_that_is_not_valid_yaml(project, capsys):
    project.write(SID, stream())
    (project.root / "db" / "20250312_broken.yaml").write_text(BROKEN_YAML, encoding="utf-8")
    assert run() == 1
    out = capsys.readouterr().out
    assert "db/20250312_broken.yaml  ?\n  ✗ not valid YAML: line 2, column 5: did not find expected ',' or ']'" in out
    assert "2 files: ✗ 1 errors, 0 warnings" in out

    assert cli.main(["build"]) == 1  # the commands that read db/ stop on it
    assert "✗ build stopped: 1 errors in db/ (fix them with datafactory check --fix)" in capsys.readouterr().out


def test_exit_codes(project, capsys):
    assert run() == 2  # no stream files
    assert "✗ no stream files in db" in capsys.readouterr().err
    project.write(SID, stream())
    assert run() == 0
    assert "1 files: ✓ 0 errors, 0 warnings" in capsys.readouterr().out
    assert run("--fix") == 0
    assert "✓ nothing to fix" in capsys.readouterr().out
    project.write(SID, stream(public="yes"))
    assert run() == 1


@pytest.fixture
def answers(monkeypatch):
    """The answers typed at the --fix prompts, in order; each prompt and answer is printed."""
    typed: list[str] = []

    def fake_input(prompt: str) -> str:
        assert typed, f"no answer left for: {prompt}"
        answer = typed.pop(0)
        print(prompt + answer)
        return answer

    monkeypatch.setattr(builtins, "input", fake_input)
    return typed


def test_fix_writes_each_answer_and_saves_a_recap(project, capsys, answers):
    path = project.write(SID, stream(title="SUNDAY  STREAM TIME", ranked="2025-13-45", songs=[
        song(rnak="S"),
        song(name=None, start="1h20m00s"),
        song(name="Third  groove", start="1h40m00s", genre={"fr": "funk"}),
        song(start="2h00m00s", tempo="fast then slow"),
    ]))
    project.write("20250311_other", stream(title="OTHER", date=dt.date(2025, 3, 11), urls=[URL, TWITCH]))
    (project.root / "db" / "20250312_broken.yaml").write_text(BROKEN_YAML, encoding="utf-8")
    answers += [
        "yesterday", "2025-07-12",  # ranked: not a date, asked again
        "-",  # song 1: the unknown field rnak deleted
        "\\s",  # song 2: name is the letter s
        "", "s",  # song 3: genre.en has no default, Enter asks again; s skips it
        "", "medium fast",  # song 4: Enter keeps the free tempo text, then tempo_true
        "",  # warning: the title's stray spaces, Enter takes the proposed fix
        "q",  # warning: song 3's name, q stops
    ]

    assert run("--fix") == 1  # errors are left
    assert answers == []
    out = capsys.readouterr().out
    assert ("7 errors (2 only fixable by editing the file, listed at the end), then 2 warnings with a proposed fix"
            in out)
    assert "  ! not a date YYYY-MM-DD\n" in out
    assert "  ! type a value, or s to skip, q to quit\n" in out
    assert "  song     2  1h20m00s · B+\n" in out

    record = model.load_stream(path)
    assert record["title"] == "SUNDAY STREAM TIME"
    assert record["ranked"] == dt.date(2025, 7, 12)
    assert "rnak" not in record["songs"][0]
    assert record["songs"][1]["name"] == "s"
    assert record["songs"][2]["genre"] == {"fr": "funk"}  # skipped
    assert record["songs"][2]["name"] == "Third  groove"  # stopped before it
    assert (record["songs"][3]["tempo"], record["songs"][3]["tempo_true"]) == ("fast then slow", "medium fast")

    recaps = list((project.root / "out").glob("fix-recap-*.md"))
    assert len(recaps) == 1
    assert f"  saved    out/{recaps[0].name}" in out
    assert "recap (stopped with q)" in out
    lines = recaps[0].read_text(encoding="utf-8").splitlines()
    file = f"`db/{SID}.yaml`"
    assert lines[2:] == [
        "## changed (5)",
        "",
        f"- {file} · stream · `ranked`: '2025-13-45' → 2025-07-12",
        f"- {file} · song 1 · First groove · `rnak`: 'rnak' → '(deleted)'",
        f"- {file} · song 2 · s · `name`: (none) → 's'",
        f"- {file} · song 4 · First groove · `tempo_true`: (none) → 'medium fast'",
        f"- {file} · stream · `title`: 'SUNDAY  STREAM TIME' → 'SUNDAY STREAM TIME'",
        "",
        "## skipped (1): still to fix by hand",
        "",
        f"- {file} · song 3 · Third  groove · `genre.en`: missing translation",
        "",
        "## by hand (2): one value can't fix these: edit the file",
        "",
        "- `db/20250311_other.yaml` · stream · `urls`: all parts must be on the same platform "
        f"(['{URL}', '{TWITCH}'])",
        "- `db/20250312_broken.yaml` · stream · `-`: not valid YAML: line 2, column 5: did not find expected ',' or ']'",
        "",
        "## left",
        "",
        "3 errors, 1 warnings (1 stray spaces)",
    ]


def test_fix_refuses_a_value_that_does_not_clear_the_problem(project, capsys, answers):
    path = project.write(SID, stream(songs=[song(rank="S - D")]))
    answers += ["", "S - D", "A"]  # keep the free rank text; rank_true S - D is still wrong, then A
    assert run("--fix") == 0
    out = capsys.readouterr().out
    assert "  ✗ still wrong: rank_true: must be one of S A+ A B+ B C+ C D I\n" in out
    assert "  ✓ rank_true = 'A' written\n" in out
    assert model.load_stream(path)["songs"][0] == song(rank="S - D", rank_true="A")


def test_fix_renames_a_mistyped_field(project, answers):
    path = project.write(SID, stream(songs=[song(chorus=None, chrous="yeah")]))
    answers += ["name", "chorus"]  # name is already set: asked again
    assert run("--fix") == 0
    assert model.load_stream(path)["songs"][0] == song(chorus="yeah")


def test_fix_leaves_a_value_it_cannot_fix_as_it_was(project, answers):
    path = project.write(SID, stream(public="yes", songs="none"))
    answers += ["false"]
    assert run("--fix") == 1  # songs is still wrong
    record = model.load_stream(path)
    assert (record["public"], record["songs"]) == (False, "none")
