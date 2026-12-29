"""Two scans publishing at once: runs the real workflow steps with real Git."""
# pylint: disable=redefined-outer-name

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import manifest as manifest_module  # noqa: E402
import scan_lifecycle as lifecycle  # noqa: E402

PUBLISH_STEPS = {
    "publish": ("Generate accessibility reports", "Commit updated manifest and reports"),
    "publish_retry": (
        "Regenerate report pages from the saved manifest",
        "Publish regenerated reports",
    ),
}


def _entry(site: str, digit: str) -> dict:
    return {
        "url": f"https://{site}/a.pdf",
        "site": site,
        "filename": "a.pdf",
        "md5": digit * 32,
        "file_hash": digit * 64,
        "crawled_at": "2026-12-01T00:00:00+00:00",
        "status": "pending",
        "report": None,
        "errors": [],
        "analyses": {"original": {"status": "pending", "report": None, "errors": []}},
    }


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


class Publisher:
    """One scan's publishing job in its own shallow checkout."""

    def __init__(self, root: Path, remote: Path, site: str, issue: int, job: str) -> None:
        self.folder, self.site = root / site, site
        self.temp = root / f"{site}-temp"
        self.temp.mkdir()
        self.output = self.temp / "output"
        _git(root, "clone", "-q", "--depth", "1", f"file://{remote}", str(self.folder))
        steps = yaml.safe_load(
            (REPO_ROOT / ".github/workflows/analyse.yml").read_text(encoding="utf-8")
        )["jobs"][job]["steps"]
        self.steps = {step.get("name"): step for step in steps}
        self.names = PUBLISH_STEPS[job]
        self.request = lifecycle.validate_request(
            {
                "schema_version": 1, "crawl_run_id": str(issue), "issue_number": issue,
                "crawl_url": f"https://{site}/", "site": site, "max_pages": 5,
                "max_pdfs": 5, "run_verapdf": False, "crawler_version": "original",
                "scan_language": "en", "notes": "",
            }
        )
        self.scan_id = lifecycle.scan_id_for_request(self.request)
        path = self.folder / "reports/manifest.yaml"
        entries = manifest_module.load_manifest(path)
        work = lifecycle.build_work_snapshot(self.request, entries)
        meta = self.folder / "scan-meta"
        meta.mkdir()
        (meta / "request.json").write_text(json.dumps(self.request))
        (meta / "work_items.json").write_text(json.dumps(work))
        manifest_module.mark_analysed(
            entries, f"https://{site}/a.pdf", {"Accessible": True, "TaggedTest": "Pass"}
        )
        manifest_module.save_manifest(entries, path)
        state = self.folder / "reports/scan-state"
        (state / f"{self.scan_id}.checkpoints.jsonl").write_text(f"{site}\n")

    def _step(self, name: str) -> None:
        env = {
            **os.environ,
            "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
            "GIT_BRANCH": "main", "CRAWL_URL": self.request["crawl_url"],
            "CRAWL_SITE": self.site, "CRAWLER_VERSION": "original",
            "SCAN_LANGUAGE": "en", "SCAN_ID": self.scan_id,
            "ISSUE_NUMBER": str(self.request["issue_number"]),
            "REPO_OWNER": "o", "REPO_NAME": "r", "RUN_ID": "1",
            "GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(self.output),
            "RUNNER_TEMP": str(self.temp),
        }
        subprocess.run(
            ["bash", "-e", "-c", self.steps[name]["run"]],
            cwd=self.folder, env=env, check=True,
        )

    def generate(self) -> None:
        self._step(self.names[0])

    def publish(self) -> bool:
        self._step(self.names[1])
        return "published=true" in self.output.read_text()


@pytest.fixture(params=sorted(PUBLISH_STEPS))
def scans(request, tmp_path):
    """Two scans that both built their reports from the same starting commit."""
    remote, seed = tmp_path / "remote.git", tmp_path / "seed"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "init", "-q", "-b", "main", str(seed))
    shutil.copytree(
        REPO_ROOT / "scripts", seed / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (seed / "docs/reports").mkdir(parents=True)
    (seed / "docs/reports/index.json").write_text("[]")
    (seed / "reports/scan-state").mkdir(parents=True)
    (seed / "reports/scan-state/README.md").write_text("state\n")
    (seed / ".gitignore").write_text("scan-meta/\n__pycache__/\n")
    manifest_module.save_manifest(
        [_entry("one.test", "a"), _entry("two.test", "b")], seed / "reports/manifest.yaml"
    )
    _git(seed, "config", "user.name", "t")
    _git(seed, "config", "user.email", "t@example.test")
    _git(seed, "add", ".")
    _git(seed, "commit", "-qm", "seed")
    _git(seed, "push", "-q", str(remote), "main")
    first = Publisher(tmp_path, remote, "one.test", 1, request.param)
    second = Publisher(tmp_path, remote, "two.test", 2, request.param)
    first.generate()
    second.generate()
    return first, second, remote


def test_both_scans_are_published_when_they_finish_together(scans, tmp_path):
    first, second, remote = scans
    assert first.publish()
    assert second.publish()

    result = tmp_path / "result"
    _git(tmp_path, "clone", "-q", str(remote), str(result))
    entries = manifest_module.load_manifest(result / "reports/manifest.yaml")
    assert [entry["status"] for entry in entries] == ["analysed", "analysed"]
    index = (result / "docs/reports/index.json").read_text(encoding="utf-8")
    archives = [path.name for path in (result / "docs/reports").glob("*.html")]
    for scan in (first, second):
        assert scan.site in index
        # The first attempt's archive must not be left behind.
        assert sum(scan.site in name for name in archives) == 1
        assert (
            result / f"reports/scan-state/{scan.scan_id}.checkpoints.jsonl"
        ).read_text() == f"{scan.site}\n"
    report = json.loads((result / "reports/report.json").read_text(encoding="utf-8"))
    assert report["scan"]["id"] == second.scan_id
    assert _git(result, "rev-list", "--count", "HEAD") == "3"
    assert _git(second.folder, "status", "--porcelain", "reports", "docs") == ""


def test_results_are_kept_for_retry_when_the_pdf_changed_meanwhile(scans):
    first, second, remote = scans
    # The first scan's push also carries a newer version of the second's PDF.
    path = first.folder / "reports/manifest.yaml"
    entries = manifest_module.load_manifest(path)
    entries[1]["md5"], entries[1]["file_hash"] = "c" * 32, "c" * 64
    manifest_module.save_manifest(entries, path)
    assert first.publish()
    published = _git(remote, "rev-parse", "main")

    assert not second.publish()
    assert _git(remote, "rev-parse", "main") == published
    kept = manifest_module.load_manifest(second.folder / "reports/manifest.yaml")
    assert kept[1]["status"] == "analysed"
    assert not (second.folder / ".git/rebase-merge").exists()
