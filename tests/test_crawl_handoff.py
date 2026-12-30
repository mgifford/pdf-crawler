"""Checks for passing crawl results from the read-only job to publishing."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import crawl_handoff  # noqa: E402

SITE = "example.test"


@pytest.fixture(name="crawl")
def _crawl(tmp_path: Path) -> Path:
    site_dir = tmp_path / "crawled_files" / SITE
    site_dir.mkdir(parents=True)
    (site_dir / "a.pdf").write_bytes(b"%PDF-hostile")
    records = {
        "_url_map.json": {"a.pdf": f"https://{SITE}/a.pdf"},
        "_referer_map.json": {"a.pdf": f"https://{SITE}/"},
        "_anchor_map.json": {"a.pdf": "Annual report"},
        "_crawled_pages.json": [f"https://{SITE}/"],
    }
    for name, value in records.items():
        (site_dir / name).write_text(json.dumps(value), encoding="utf-8")
    return tmp_path


def _run(command: str, root: Path, spot: str = "spot.json") -> int:
    return crawl_handoff.main(
        [
            command,
            "--crawled-dir", str(root / "crawled_files"),
            "--spot-check", str(root / spot),
            "--handoff-dir", str(root / "handoff"),
        ]
    )


def test_unchanged_crawl_is_accepted_with_its_diagnostics(crawl):
    (crawl / "spot.json").write_text('{"reachable": false}', encoding="utf-8")
    assert _run("export", crawl) == 0
    assert _run("check", crawl, "restored.json") == 0
    assert json.loads((crawl / "restored.json").read_text()) == {"reachable": False}


def test_failed_download_is_not_mistaken_for_an_empty_site(crawl, capsys):
    assert _run("export", crawl) == 0
    shutil.rmtree(crawl / "crawled_files")
    assert _run("check", crawl) == 2
    assert "expected 5 crawled file(s) but received 0" in capsys.readouterr().err


def test_site_with_no_files_is_accepted(tmp_path):
    assert _run("export", tmp_path) == 0
    assert _run("check", tmp_path) == 0
    assert (tmp_path / "crawled_files").is_dir()


def test_missing_summary_is_refused(crawl):
    assert _run("check", crawl) == 2


def test_linked_files_are_refused(crawl):
    (crawl / "crawled_files" / SITE / "b.pdf").symlink_to("/etc/hostname")
    assert _run("export", crawl) == 2


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("_url_map.json", ["a.pdf"]),
        ("_url_map.json", {"a.pdf": "javascript:alert(1)"}),
        ("_url_map.json", {"a.pdf": None}),
        ("_anchor_map.json", {"a.pdf": {"nested": 1}}),
        ("_crawled_pages.json", {"page": 1}),
        ("_crawled_pages.json", [1]),
    ],
)
def test_malformed_records_are_refused(crawl, name, value, capsys):
    assert _run("export", crawl) == 0
    (crawl / "crawled_files" / SITE / name).write_text(json.dumps(value), encoding="utf-8")
    assert _run("check", crawl) == 2
    assert name in capsys.readouterr().err


def test_links_left_out_by_robots_txt_reach_the_publishing_job(crawl, capsys):
    listed = crawl / "crawled_files" / SITE / "_robots_blocked.json"
    listed.write_text(json.dumps([f"https://{SITE}/private/"]), encoding="utf-8")
    assert _run("export", crawl) == 0
    assert _run("check", crawl) == 0
    listed.write_text(json.dumps(["javascript:alert(1)"]), encoding="utf-8")
    assert _run("check", crawl) == 2
    assert "_robots_blocked.json" in capsys.readouterr().err
