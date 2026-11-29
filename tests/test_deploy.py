"""datafactory deploy, on a fictional website clone with a fictional DB path: what goes into dist/,
the refusals, the upload order, --uploaded and --server."""

from __future__ import annotations

import base64
import datetime as dt
import shutil

import pytest
from conftest import song, stream, website

from datafactory import build, cli

DB_PATH = "fictional/stub-db.json"  # where the fictional site reads its DB
SID = "20250310_sunday-stream-time"
TWITCH = "https://www.twitch.tv/videos/123456789"
PEDAL = """\
const jukeboxSongsList = [
    {
        albumId: "20250310_sunday-stream-time",
        name: "First groove",
    },
];
const hallOfFameCategories = [
    { id: "20250401_twitch-time", name: "Best low end", overlayName: "Low" },
    { id: "20250310_sunday-stream-time", name: "Whole stream" },
];
"""


@pytest.fixture
def site(project, tmp_path):
    """The fictional website clone, the DB location file, two streams and their thumbnails."""
    root = website(tmp_path / "website")
    files = {"index.html": "<h1>loops</h1>\n", "README.md": "# the site\n", ".htaccess": "Options -Indexes\n",
             ".git/HEAD": "ref: refs/heads/main\n", "js/pedal.js": PEDAL, "img/stats/old_plot.png": "old"}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    (project.root / "location.py").write_text(f"database = {DB_PATH!r}\n", encoding="utf-8")
    project.settings.update(website=str(root), db_location="location.py")
    build.save_thumbnails(project.root / "data" / "thumbnails.yaml",
                          {"AAAAAAAAAAA": "https://img.example/a.jpg", "123456789": "https://img.example/t.jpg"})
    project.write(SID, stream())
    project.write("20250401_twitch-time", stream(title="TWITCH TIME", date=dt.date(2025, 4, 1), urls=[TWITCH],
                                                 songs=[song(name="Low")]))
    (project.root / "plots").mkdir()
    (project.root / "plots" / "rank_nsong.png").write_bytes(b"png")
    return root


def deploy(*args: str) -> int:
    return cli.main(["deploy", *args])


def files(folder) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def test_dist_is_the_site_with_the_db_and_the_plots(project, site, capsys):
    assert cli.main(["build"]) == 0
    capsys.readouterr()
    assert deploy() == 0
    dist = project.root / "dist"
    assert files(dist) == [DB_PATH, "img/stats/old_plot.png", "img/stats/rank_nsong.png", "index.html",
                           "js/looper.js", "js/pedal.js"]  # no dot files, no README.md
    looper = (dist / "js" / "looper.js").read_text(encoding="utf-8")
    encoded = base64.b64encode(DB_PATH.encode()).decode()
    assert f'const dbUrl = "{encoded}", extractDb = atob;' in looper
    assert 'const dbUrl = "";' in (site / "js" / "looper.js").read_text(encoding="utf-8")  # the clone is untouched
    assert (dist / DB_PATH).read_bytes() == (project.root / "out" / "db.json").read_bytes()
    assert (dist / "img" / "stats" / "rank_nsong.png").read_bytes() == b"png"

    out = capsys.readouterr().out
    assert "✓ out/db.json is up to date\n" in out
    assert "  everything: 6 files (no upload recorded yet; --server DIR compares with a copy of the server)\n" in out
    assert f"  the DB  {DB_PATH}\n" in out


def test_without_plots_the_site_keeps_its_images(project, site, capsys):
    (project.root / "plots" / "rank_nsong.png").unlink()
    cli.main(["build"])
    assert deploy() == 0
    assert "! no plots in plots/: img/stats/ keeps the website's images (datafactory plots draws them)" \
        in capsys.readouterr().out
    assert files(project.root / "dist" / "img") == ["stats/old_plot.png"]


def test_refuses_a_missing_or_stale_db_json(project, site, capsys):
    assert deploy() == 1
    assert "✗ deploy stopped: out/db.json is missing: run datafactory build first\n" in capsys.readouterr().out
    cli.main(["build"])
    project.write(SID, stream(songs=[song(rank="S")]))
    capsys.readouterr()
    assert deploy() == 1
    assert "✗ deploy stopped: out/db.json is not what db/ builds now: run datafactory build first\n" \
        in capsys.readouterr().out
    assert not (project.root / "dist").exists()


def test_refuses_streams_and_songs_of_the_site_that_db_does_not_have(project, site, capsys):
    (project.root / "db" / "20250401_twitch-time.yaml").unlink()
    project.write(SID, stream(songs=[song(name="Renamed groove")]))
    cli.main(["build"])
    capsys.readouterr()
    assert deploy() == 1
    out = capsys.readouterr().out
    assert "✗ js/pedal.js:2: no song 'First groove' in 20250310_sunday-stream-time\n" in out
    assert "✗ js/pedal.js:8: no stream 20250401_twitch-time\n" in out
    assert ("✗ deploy stopped: the website names 2 streams or songs that db/ doesn't have "
            "(a stream ID is its db/ file name)\n") in out
    assert not (project.root / "dist").exists()


def test_refuses_a_hall_of_fame_entry_whose_song_its_stream_does_not_have(project, site, capsys):
    """A hall of fame entry has no start time: the site opens the stream at the start of its song."""
    project.write("20250401_twitch-time", stream(title="TWITCH TIME", date=dt.date(2025, 4, 1), urls=[TWITCH],
                                                 songs=[song(name="Lower")]))
    cli.main(["build"])
    capsys.readouterr()
    assert deploy() == 1
    assert "✗ js/pedal.js:8: no song 'Low' in 20250401_twitch-time\n" in capsys.readouterr().out


@pytest.mark.parametrize("settings, message", [
    ({"db_location": None}, "db_location in config.local.yaml names a Python file that sets database = "),
    ({"db_location": "nowhere.py"}, "db_location in config.local.yaml names a Python file"),
    ({"website": None}, "website in config.local.yaml must be the website clone (with js/looper.js)"),
])
def test_needs_the_website_and_the_db_location(project, site, capsys, settings, message):
    project.settings.update(settings)
    assert deploy() == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("database", ["/fictional/stub-db.json", "../stub-db.json", ""])
def test_refuses_a_db_location_outside_the_site(project, site, capsys, database):
    (project.root / "location.py").write_text(f"database = {database!r}\n", encoding="utf-8")
    assert deploy() == 2
    assert "location.py: no valid database." in capsys.readouterr().err


def upload_list(out: str) -> list[str]:
    """The numbered lines of the *to upload* list."""
    return [line.split(".", 1)[1].strip() for line in out.splitlines() if line.strip()[:1].isdigit()]


def test_uploaded_then_only_the_changes_db_first_then_scripts(project, site, capsys):
    cli.main(["build"])
    deploy()
    uploaded = project.root / "out" / "deployed.json"
    capsys.readouterr()
    assert deploy("--uploaded") == 0
    assert ("✓ recorded the 6 files of dist/ as uploaded (out/deployed.json): the next deploy lists what changes "
            "after this\n") in capsys.readouterr().out
    assert uploaded.exists()

    assert deploy() == 0
    out = capsys.readouterr().out
    assert "━━ to upload: compared with the last upload (" in out
    assert "  nothing: dist/ is what the server has\n" in out
    assert "  (6 files unchanged)\n" in out

    project.write(SID, stream(songs=[song(rank="S")]))
    cli.main(["build"])
    (site / "index.html").write_text("<h1>more loops</h1>\n", encoding="utf-8")
    (site / "js" / "pedal.js").write_text(PEDAL + "// more\n", encoding="utf-8")
    (site / "about.html").write_text("<p>about</p>\n", encoding="utf-8")
    (site / "img" / "stats" / "old_plot.png").unlink()
    capsys.readouterr()
    assert deploy() == 0
    out = capsys.readouterr().out
    assert upload_list(out) == [f"{DB_PATH}  changed, the DB", "js/pedal.js  changed", "about.html  new",
                                "index.html  changed"]
    assert "━━ on the server, not in dist/ ━" in out
    assert "\n       img/stats/old_plot.png\n" in out
    assert "  (2 files unchanged)\n" in out  # looper.js, rank_nsong.png


def test_server_compares_with_a_copy_of_the_server(project, site, tmp_path, capsys):
    cli.main(["build"])
    deploy()
    server = tmp_path / "server"
    shutil.copytree(project.root / "dist", server)
    (server / ".htaccess").write_text("server only\n", encoding="utf-8")  # dot files are never compared
    (server / "README.md").write_text("# server\n", encoding="utf-8")
    (server / "index.html").write_text("<h1>older</h1>\n", encoding="utf-8")
    capsys.readouterr()
    assert deploy("--server", str(server)) == 0
    out = capsys.readouterr().out
    assert "━━ to upload: compared with the server copy " in out
    assert upload_list(out) == ["index.html  changed"]
    assert "on the server, not in dist/" not in out
    assert not (project.root / "out" / "deployed.json").exists()  # nothing recorded

    assert deploy("--server", str(tmp_path / "nowhere")) == 2
    assert "✗ --server: not a folder: " in capsys.readouterr().err
