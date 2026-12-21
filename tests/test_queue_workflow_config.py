"""Regression checks for the manual scan-queue lifecycle wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml


REPO_ROOT = Path(__file__).parent.parent
QUEUE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "process_scan_queue.yml"


def _workflow() -> Dict[str, Any]:
    return yaml.safe_load(QUEUE_WORKFLOW.read_text(encoding="utf-8"))


def _steps() -> Dict[str, Dict[str, Any]]:
    return {
        step["name"]: step
        for step in _workflow()["jobs"]["process"]["steps"]
        if "name" in step
    }


def test_queue_parses_and_propagates_pdf_limit_engine_and_verapdf():
    text = QUEUE_WORKFLOW.read_text(encoding="utf-8")
    resolver = _steps()["Resolve crawl URL"]
    assert "MAX_PDFS=" in resolver["run"]
    assert "CRAWLER_VERSION=" in resolver["run"]
    assert "RUN_VERAPDF=" in resolver["run"]
    for output in ("max_pdfs", "crawler_version", "run_verapdf", "scan_language"):
        assert f"echo \"{output}=" in text


def test_queue_uses_max_pdfs_as_analysis_limit_not_max_pages():
    step = _steps()["Analyse PDFs for accessibility issues"]
    assert step["env"]["CRAWL_MAX_PDFS"] == "${{ steps.params.outputs.max_pdfs }}"
    assert "--max-files \"$MAX_PDFS\"" in step["run"]
    assert "--max-files \"$CRAWL_MAX_PAGES\"" not in step["run"]
    assert "CRAWLER_VERSION_FLAG" in step["run"]
    assert "VERAPDF_FLAG" in step["run"]


def test_queue_supports_bloom_and_verapdf_setup_before_analysis():
    steps = _steps()
    assert "Install Bloom Works crawler" in steps
    assert steps["Install Bloom Works crawler"]["if"].find("crawler_version == 'bloom'") != -1
    assert "Install veraPDF" in steps
    assert steps["Install veraPDF"]["if"].find("run_verapdf == 'true'") != -1


def test_queue_crawl_replay_preserves_selected_engine():
    step = _steps()["Commit updated manifest"]
    assert step["env"]["CRAWLER_VERSION"] == "${{ steps.params.outputs.crawler_version }}"
    assert '--crawler-version "$CRAWLER_VERSION"' in step["run"]


def test_queue_uses_shared_request_scope_and_record_identity():
    steps = _steps()
    metadata = steps["Save queue scan request and frozen work list"]
    assert "scripts/scan_lifecycle.py write-request" in metadata["run"]
    assert "scripts/scan_lifecycle.py build-work" in metadata["run"]
    report = steps["Generate accessibility reports"]
    assert '--scan-id "$SCAN_ID"' in report["run"]
    assert '--engine' in report["run"]
    assert "steps.queue_meta.outputs.scan_id" in report["env"]["SCAN_ID"]


def test_queue_uses_shared_lifecycle_decision_and_never_posts_inline_completion():
    steps = _steps()
    names = set(steps)
    assert "Classify scan lifecycle" in names
    assert "Apply lifecycle decision to the issue" in names
    assert "Comment analysis results and close issue" not in names
    assert "scripts/scan_lifecycle.py classify" in steps["Classify scan lifecycle"]["run"]
    assert "--max-attempts 0" in steps["Classify scan lifecycle"]["run"]
    assert "scripts/scan_lifecycle.py apply" in steps["Apply lifecycle decision to the issue"]["run"]
    assert "steps.publish_reports.outputs.published" in steps["Classify scan lifecycle"]["env"]["PUBLICATION_STATUS"]


def test_queue_records_generation_and_cancels_without_completion_claim():
    steps = _steps()
    starting = steps["Comment – scan starting"]
    assert "pdf-crawler-scan-generation" in starting["with"]["script"]
    assert starting["env"]["GENERATION_ID"] == "${{ github.run_id }}"
    assert "Handle analysis cancellation" in steps
    assert "scan-cancelled" in steps["Handle analysis cancellation"]["with"]["script"]


def test_queue_uses_durable_state_lease_and_progress_sync():
    steps = _steps()
    assert "scripts/scan_state.py create" in steps["Save queue scan request and frozen work list"]["run"]
    assert "Acquire queue scan-state lease" in steps
    assert "scripts/scan_state.py acquire" in steps["Acquire queue scan-state lease"]["run"]
    assert "Sync queue scan progress" in steps
    assert "steps.state_lease.outputs.revision" in steps["Sync queue scan progress"]["run"]
    assert "Prepare queue durable state for publication" in steps
    assert "Keep queue publication-pending state for recovery" in steps
