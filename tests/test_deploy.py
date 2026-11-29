"""datafactory deploy, on a fictional website clone with a fictional DB path: what goes into dist/,
the refusals, the upload order, --uploaded and --server."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re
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


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def db_address(dist) -> str:
    """Where dist/'s looper.js fetches the DB, decoded as the site decodes it."""
    looper = (dist / "js" / "looper.js").read_text(encoding="utf-8")
    return base64.b64decode(re.search(r'const dbUrl = "([^"]*)", extractDb = atob;', looper)[1]).decode()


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
    assert db_address(dist) == f"{DB_PATH}?v={sha(dist / DB_PATH)}"
    assert looper.startswith('const dbUrl = "') and ', extractDb = atob;\n' in looper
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
    assert upload_list(out) == [f"{DB_PATH}  changed, the DB", "js/looper.js  changed", "js/pedal.js  changed",
                                "about.html  new", "index.html  changed"]  # looper.js: the DB's new version
    assert "━━ on the server, not in dist/ ━" in out
    assert "\n       img/stats/old_plot.png\n" in out
    assert "  (1 files unchanged)\n" in out  # rank_nsong.png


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


PAGE = """\
<html><head><link rel="stylesheet" href="css/site.css"><link rel="icon" href='img/logo.png'>
<script src="js/pedal.js" defer></script><script src="https://player.example/api.js"></script></head>
<body><img class=pic src=img/logo.png alt="logo"><img src="img/missing.png"><img src="js/pedal.js?x=1">
<a href="about">about</a> <a href="news.html">news</a> <a href="#top">top</a> <a href="https://example.org/a.png">a</a>
<button onclick="window.location.href = 'js/pedal.js'">go</button>
<!-- <img src="img/logo.png"> -->
<script>const tag = '<img src="img/logo.png">';</script>
</body></html>
"""


@pytest.fixture
def linked(site):
    """The fictional clone with a page that links to its files in every way, and a French copy of it."""
    (site / "img" / "logo.png").write_bytes(b"logo")
    (site / "css").mkdir()
    (site / "css" / "site.css").write_text("body { color: red; }\n", encoding="utf-8")
    (site / "index.html").write_text(PAGE, encoding="utf-8")
    (site / "fr").mkdir()
    (site / "fr" / "index.html").write_text(PAGE.replace('"css/', '"../css/').replace('"js/pedal', '"../js/pedal'),
                                            encoding="utf-8")
    cli.main(["build"])
    return site


def test_pages_link_to_the_versions_of_the_site_files(project, linked):
    assert deploy() == 0
    dist = project.root / "dist"
    css, logo, pedal = sha(dist / "css/site.css"), sha(dist / "img/logo.png"), sha(dist / "js/pedal.js")
    assert (dist / "index.html").read_text(encoding="utf-8") == f"""\
<html><head><link rel="stylesheet" href="css/site.css?v={css}"><link rel="icon" href='img/logo.png?v={logo}'>
<script src="js/pedal.js?v={pedal}" defer></script><script src="https://player.example/api.js"></script></head>
<body><img class=pic src=img/logo.png?v={logo} alt="logo"><img src="img/missing.png"><img src="js/pedal.js?x=1">
<a href="about">about</a> <a href="news.html">news</a> <a href="#top">top</a> <a href="https://example.org/a.png">a</a>
<button onclick="window.location.href = 'js/pedal.js'">go</button>
<!-- <img src="img/logo.png"> -->
<script>const tag = '<img src="img/logo.png">';</script>
</body></html>
"""
    french = (dist / "fr" / "index.html").read_text(encoding="utf-8")
    assert f'href="../css/site.css?v={css}"' in french and f'src="../js/pedal.js?v={pedal}"' in french
    assert (linked / "index.html").read_text(encoding="utf-8") == PAGE  # the clone is untouched


def versions(page: str) -> dict[str, str]:
    return dict(re.findall(r'"(?:\.\./)?([\w/.]+)\?v=([0-9a-f]{8})"', page))


def test_a_changed_file_gets_a_new_version_an_unchanged_one_keeps_it(project, linked):
    dist = project.root / "dist"
    deploy()
    before, db_before = versions((dist / "index.html").read_text(encoding="utf-8")), db_address(dist)
    assert set(before) == {"css/site.css", "js/pedal.js"}
    (linked / "css" / "site.css").write_text("body { color: blue; }\n", encoding="utf-8")
    deploy()
    after = versions((dist / "index.html").read_text(encoding="utf-8"))
    assert after["css/site.css"] != before["css/site.css"] and after["js/pedal.js"] == before["js/pedal.js"]
    assert db_address(dist) == db_before  # same DB, same address

    project.write(SID, stream(songs=[song(rank="S")]))
    cli.main(["build"])
    deploy()
    assert db_address(dist) != db_before and db_address(dist) == f"{DB_PATH}?v={sha(dist / DB_PATH)}"
    assert versions((dist / "index.html").read_text(encoding="utf-8")) == after  # looper.js is not on this page


def test_the_pages_come_last_in_the_upload_list(project, linked, capsys):
    deploy()
    deploy("--uploaded")
    (linked / "img" / "logo.png").write_bytes(b"new logo")
    (linked / "js" / "pedal.js").write_text(PEDAL + "// more\n", encoding="utf-8")
    capsys.readouterr()
    assert deploy() == 0
    assert upload_list(capsys.readouterr().out) == ["js/pedal.js  changed", "img/logo.png  changed",
                                                    "fr/index.html  changed", "index.html  changed"]


BASE = """\
<html lang="{{ lang }}"><title>{% block title %}{{ p.title }}{% endblock %}</title>
<link href="{{ root }}css/site.css">
<nav>{% for name in t.menu.order if name != page %}<a href="{{ name }}">{{ t.menu[name] }}</a>{% endfor %}\
{% if translated %} | <a href="{{ root }}{{ folders[t.menu.other] }}">{{ t.menu[t.menu.other] }}</a>{% endif %}</nav>
{% block content %}{% endblock %}
</html>
"""
INDEX = """\
{% extends "base.html" %}
{% block content %}<h1>{{ p.heading }}</h1><p>{{ t.footer.thanks }}</p>{% endblock %}
"""
NEWS = """\
{% extends "base.html" %}
{% block title %}News{% endblock %}
{% block content %}<h1>News</h1>{% endblock %}
"""
EN = """\
folder: .
pages: [index, news]
menu:
  order: [index, news]
  other: fr
  index: Loops
  news: News
  fr: FR
  en: EN
index:
  title: Loops
  heading: Every loop
footer:
  thanks: Thanks for listening
"""
FR = """\
folder: fr
pages: [index]
menu:
  order: [index, news]
  other: en
  index: Boucles
  news: Nouvelles
  fr: FR
  en: EN
index:
  title: Boucles
  heading: Toutes les boucles
footer:
  thanks: Merci d'écouter
"""


@pytest.fixture
def pages(site):
    """The fictional clone's pages from templates: index in English and French, news in English only."""
    (site / "index.html").unlink()
    for rel, text in {"templates/base.html": BASE, "templates/index.html": INDEX, "templates/news.html": NEWS,
                      "text/en.yaml": EN, "text/fr.yaml": FR}.items():
        (site / rel).parent.mkdir(parents=True, exist_ok=True)
        (site / rel).write_text(text, encoding="utf-8")
    cli.main(["build"])
    return site


def test_pages_are_rendered_in_each_language(project, pages, capsys):
    capsys.readouterr()
    assert deploy() == 0
    dist = project.root / "dist"
    assert files(dist) == [DB_PATH, "fr/index.html", "img/stats/old_plot.png", "img/stats/rank_nsong.png",
                           "index.html", "js/looper.js", "js/pedal.js", "news.html"]  # no templates/, no text/
    assert (dist / "index.html").read_text(encoding="utf-8") == (
        '<html lang="en"><title>Loops</title>\n<link href="css/site.css">\n'
        '<nav><a href="news">News</a> | <a href="fr/">FR</a></nav>\n'
        "<h1>Every loop</h1><p>Thanks for listening</p></html>\n")
    assert (dist / "fr" / "index.html").read_text(encoding="utf-8") == (
        '<html lang="fr"><title>Boucles</title>\n<link href="../css/site.css">\n'
        '<nav><a href="news">Nouvelles</a> | <a href="../">EN</a></nav>\n'
        "<h1>Toutes les boucles</h1><p>Merci d'écouter</p></html>\n")
    news = (dist / "news.html").read_text(encoding="utf-8")
    assert "<title>News</title>" in news and '<nav><a href="index">Loops</a></nav>' in news  # English only
    assert "3 pages from its templates/" in capsys.readouterr().out


def stopped(capsys) -> str:
    out = capsys.readouterr().out
    assert "✗ deploy stopped: the website's pages can't be made from its templates/ and text/\n" in out
    return out


def test_refuses_a_text_that_one_language_lacks(project, pages, capsys):
    (pages / "text" / "fr.yaml").write_text(FR.replace("footer:\n  thanks: Merci d'écouter\n", "footer: {}\n"),
                                            encoding="utf-8")
    capsys.readouterr()
    assert deploy() == 1
    assert "✗ text/fr.yaml has no footer.thanks (text/en.yaml has it)\n" in stopped(capsys)
    assert not (project.root / "dist").exists()


def test_refuses_texts_in_another_order(project, pages, capsys):
    swapped = FR.replace("  title: Boucles\n  heading: Toutes les boucles\n",
                         "  heading: Toutes les boucles\n  title: Boucles\n")
    (pages / "text" / "fr.yaml").write_text(swapped, encoding="utf-8")
    capsys.readouterr()
    assert deploy() == 1
    assert ("✗ text/fr.yaml: index.heading comes where text/en.yaml has index.title "
            "(the text files keep their keys in the same order)\n") in stopped(capsys)


def test_refuses_a_text_that_no_language_has(project, pages, capsys):
    (pages / "templates" / "index.html").write_text(INDEX.replace("p.heading", "p.subtitle"), encoding="utf-8")
    capsys.readouterr()
    assert deploy() == 1
    assert ("✗ templates/index.html:2: 'dict object' has no attribute 'subtitle' (rendering index with "
            "text/en.yaml)\n") in stopped(capsys)


def test_refuses_a_page_without_template_and_a_page_that_is_also_a_file(project, pages, capsys):
    (pages / "text" / "fr.yaml").write_text(FR.replace("pages: [index]", "pages: [index, blog]"), encoding="utf-8")
    capsys.readouterr()
    assert deploy() == 1
    assert "✗ text/fr.yaml: no templates/blog.html for the page blog\n" in stopped(capsys)

    (pages / "text" / "fr.yaml").write_text(FR, encoding="utf-8")
    (pages / "news.html").write_text("<h1>old news</h1>\n", encoding="utf-8")
    assert deploy() == 1
    assert "✗ news.html: both a file of the website clone and a page of its templates/\n" in stopped(capsys)
