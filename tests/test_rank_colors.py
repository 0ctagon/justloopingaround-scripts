"""Rank colors: one source, the website clone's rankColors, for the terminal, studio and plots."""

from __future__ import annotations

import pytest
from conftest import SITE_COLORS, stream, website

from datafactory import build, cli, config, deploy, model, term


def test_the_colors_are_read_from_the_site(tmp_path):
    site = website(tmp_path / "site")
    assert deploy.rank_colors({"website": str(site)}) == SITE_COLORS


def test_a_rank_without_a_color_is_refused(tmp_path):
    site = website(tmp_path / "site", {r: c for r, c in SITE_COLORS.items() if r not in ("C", "I")})
    with pytest.raises(deploy.DeployError, match="no #RRGGBB pair for C, I"):
        deploy.rank_colors({"website": str(site)})


def test_without_a_clone_there_are_no_colors(tmp_path):
    with pytest.raises(deploy.DeployError, match="website in config.local.yaml"):
        deploy.rank_colors({})
    with pytest.raises(deploy.DeployError, match="website in config.local.yaml"):
        deploy.rank_colors({"website": str(tmp_path / "nowhere")})


def test_the_terminal_prints_ranks_in_the_site_colors(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(term, "COLOR", True)
    monkeypatch.setattr(config, "load", lambda: {"website": str(website(tmp_path / "site"))})
    colors = cli.site_rank_colors()
    assert term.rank("S", colors) == "\033[1;38;2;255;0;0mS\033[0m"
    assert term.rank("B - C", colors) == "B - C"  # not a rank of the site
    cli.print_stats(build.stats(build.albums([("20250310_sunday", stream())], {})), colors)
    assert "\033[1;38;2;255;255;0mB+\033[0m 1" in capsys.readouterr().out


def test_without_a_clone_the_terminal_prints_ranks_without_color(monkeypatch, capsys):
    monkeypatch.setattr(term, "COLOR", True)
    monkeypatch.setattr(config, "load", lambda: {})
    colors = cli.site_rank_colors()
    assert colors == {}
    assert term.rank("S", colors) == "S"
    cli.print_stats(build.stats(build.albums([("20250310_sunday", stream())], {})), colors)
    out = capsys.readouterr().out
    assert "  B+ 1" in term._ESC.sub("", out) and "38;2;" not in out


def test_plots_stop_without_the_website_clone(monkeypatch, tmp_path, capsys):
    (tmp_path / "db").mkdir()
    model.write_stream(tmp_path / "db" / "20250310_sunday.yaml", stream())
    monkeypatch.setattr(config, "DB", tmp_path / "db")
    monkeypatch.setattr(config, "PLOTS", tmp_path / "plots")
    monkeypatch.setattr(config, "load", lambda: {})
    assert cli.main(["plots"]) == 1
    assert "plots stopped: website in config.local.yaml must be the website clone" in capsys.readouterr().out
    assert not (tmp_path / "plots").exists()
