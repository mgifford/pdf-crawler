"""Checks for passing results from the read-only job to the publishing job."""

from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import analysis_handoff as handoff  # noqa: E402
import manifest as manifest_module  # noqa: E402
import scan_lifecycle as lifecycle  # noqa: E402
import scan_state  # noqa: E402

SITE = "example.test"
A, B, C = (f"https://{SITE}/{name}.pdf" for name in "abc")
OTHER = "https://other.test/x.pdf"


def _entry(url: str, digit: str) -> Dict[str, Any]:
    return {
        "url": url,
        "site": url.split("/")[2],
        "filename": url.rsplit("/", 1)[1],
        "md5": digit * 32,
        "file_hash": digit * 64,
        "crawled_at": "2026-12-01T00:00:00+00:00",
        "status": "pending",
        "report": None,
        "errors": [],
        "analyses": {"original": {"status": "pending", "report": None, "errors": []}},
    }


class Scan:
    """One scan, with an analysis folder and a separate publishing folder."""

    def __init__(self, root: Path) -> None:
        self.analysis, self.publish = root / "analysis", root / "publish"
        self.handoff = root / "handoff"
        self.request = lifecycle.validate_request(
            {
                "schema_version": 1,
                "crawl_run_id": "1001",
                "issue_number": 42,
                "crawl_url": f"https://{SITE}/",
                "site": SITE,
                "max_pages": 500,
                "max_pdfs": 200,
                "run_verapdf": False,
                "crawler_version": "original",
                "scan_language": "en",
                "notes": "",
            }
        )
        self.entries = [_entry(A, "a"), _entry(B, "b"), _entry(C, "c"), _entry(OTHER, "d")]
        site_dir = self.analysis / "crawled_files" / SITE
        site_dir.mkdir(parents=True)
        for name in ("a", "b", "c"):
            (site_dir / f"{name}.pdf").write_bytes(b"%PDF-hostile")
        (site_dir / "_crawled_pages.json").write_text('["p1", "p2", "p3"]')
        (site_dir / "crawled_urls.csv").write_text("url\n")
        work = lifecycle.build_work_snapshot(self.request, self.entries)
        for folder in (self.analysis, self.publish):
            folder.mkdir(exist_ok=True)
            manifest_module.save_manifest(self.entries, folder / "manifest.yaml")
            (folder / "request.json").write_text(json.dumps(self.request))
            (folder / "work.json").write_text(json.dumps(work))
        self.scan_id = lifecycle.scan_id_for_request(self.request)

    def analyse(self) -> None:
        """A is analysed and deleted, B has lost its input, C is still waiting."""
        path = self.analysis / "manifest.yaml"
        entries = manifest_module.mark_analysed(
            manifest_module.load_manifest(path), A, {"Accessible": True}
        )
        manifest_module.save_manifest(entries, path)
        for name in ("a", "b"):
            (self.analysis / "crawled_files" / SITE / f"{name}.pdf").unlink()

    def _args(self, command: str, folder: Path) -> list:
        return [
            command,
            "--request", str(folder / "request.json"),
            "--work", str(folder / "work.json"),
            "--crawled-dir", str(folder / "crawled_files"),
            "--handoff-dir", str(self.handoff),
        ]

    def export(self) -> int:
        return handoff.main(
            self._args("export", self.analysis)
            + ["--manifest", str(self.analysis / "manifest.yaml"),
               "--refetch-report", str(self.analysis / "refetch.json")]
        )

    def restore(self) -> int:
        return handoff.main(
            self._args("restore", self.publish)
            + ["--observations", str(self.publish / "observations.json")]
        )

    def merge(self) -> int:
        return lifecycle.main(
            [
                "merge-results",
                "--request", str(self.publish / "request.json"),
                "--work", str(self.publish / "work.json"),
                "--current", str(self.publish / "manifest.yaml"),
                "--artifact", str(self.handoff / "manifest.yaml"),
                "--output", str(self.publish / "manifest.yaml"),
            ]
        )

    def classify(self, folder: Path) -> Dict[str, Any]:
        return lifecycle.classify_scan(
            self.request,
            json.loads((folder / "work.json").read_text()),
            manifest_module.load_manifest(folder / "manifest.yaml"),
            crawled_dir=folder / "crawled_files",
        )


@pytest.fixture(name="scan")
def _scan(tmp_path: Path) -> Scan:
    scan = Scan(tmp_path)
    scan.analyse()
    return scan


def _edit_inputs(scan: Scan, **changes: Any) -> None:
    path = scan.handoff / "inputs.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


def test_publishing_reaches_the_same_result_as_a_single_job(scan):
    assert scan.export() == 0
    assert scan.restore() == 0
    assert scan.merge() == 0
    assert manifest_module.load_manifest(
        scan.publish / "manifest.yaml"
    ) == manifest_module.load_manifest(scan.analysis / "manifest.yaml")
    decision = scan.classify(scan.publish)
    assert decision == scan.classify(scan.analysis)
    assert decision["counts"]["pending"] == 2
    assert decision["counts"]["missing_inputs"] == 1


def test_no_pdf_content_reaches_the_publishing_job(scan):
    scan.export()
    assert {path.name for path in scan.handoff.iterdir()} == {
        "manifest.yaml", "inputs.json", "crawled_urls.csv"
    }
    scan.restore()
    site_dir = scan.publish / "crawled_files" / SITE
    assert (site_dir / "c.pdf").read_bytes() == b""
    assert not (site_dir / "b.pdf").exists()
    assert len(json.loads((site_dir / "_crawled_pages.json").read_text())) == 3


def test_results_for_other_sites_are_ignored(scan):
    scan.export()
    forged = manifest_module.load_manifest(scan.handoff / "manifest.yaml")
    other = copy.deepcopy(scan.entries[3])
    forged.append(other)
    manifest_module.mark_analysed(forged, OTHER, {"Accessible": True})
    manifest_module.save_manifest(forged, scan.handoff / "manifest.yaml")
    assert scan.restore() == 0
    assert scan.merge() == 0
    merged = manifest_module.load_manifest(scan.publish / "manifest.yaml")
    assert merged[3] == scan.entries[3]


@pytest.mark.parametrize(
    "changes",
    [
        {"remaining_files": ["../../scripts/crawl.py"]},
        {"remaining_files": ["unknown.pdf"]},
        {"remaining_files": "c.pdf"},
        {"remaining_files": [["c.pdf"]]},
        {"scan_id": "issue-1-crawl-1"},
        {"schema_version": 2},
        {"pages_crawled": -1},
        {"pages_crawled": True},
        {"pages_crawled": 10**12},
    ],
)
def test_untrusted_values_are_refused(scan, changes, capsys):
    scan.export()
    _edit_inputs(scan, **changes)
    assert scan.restore() == 2
    assert "Analysis handoff failed" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["manifest.yaml", "inputs.json"])
def test_missing_or_linked_files_are_refused(scan, name, tmp_path):
    scan.export()
    target = tmp_path / "elsewhere"
    shutil.move(scan.handoff / name, target)
    assert scan.restore() == 2
    (scan.handoff / name).symlink_to(target)
    assert scan.restore() == 2


def test_only_valid_content_observations_reach_the_durable_state(scan):
    good = {"url": B, "sha256": "e" * 64, "md5": "e" * 32}
    (scan.analysis / "refetch.json").write_text(
        json.dumps(
            {
                "observations": [
                    {**good, "observed_at": "2026-12-28T00:00:00+00:00"},
                    {**good, "url": OTHER},
                    {**good, "sha256": "<script>"},
                    "junk",
                ]
            }
        )
    )
    scan.export()
    assert scan.restore() == 0
    observations = scan.publish / "observations.json"
    assert json.loads(observations.read_text()) == {"observations": [good]}

    state_dir = scan.publish / "state"
    lease = ["--state-dir", str(state_dir), "--scan-id", scan.scan_id,
             "--worker-run-id", "9", "--attempt", "0"]
    assert scan_state.main(
        ["acquire", "--request", str(scan.publish / "request.json"),
         "--work", str(scan.publish / "work.json"), *lease]
    ) == 0
    before = scan_state.load_state(state_dir, scan.scan_id)["revision"]
    assert scan_state.main(
        ["observe", *lease, "--observations", str(observations),
         "--expected-revision", str(before)]
    ) == 0
    state = scan_state.load_state(state_dir, scan.scan_id)
    assert state["revision"] == before + 1
    items = {item["url"]: item for item in state["work"]["items"].values()}
    assert items[B]["content_observations"][0]["sha256"] == "e" * 64
    assert "content_observations" not in items[A]
