"""Tests for the read-only Phase 2 reconciliation inventory."""

# pylint: disable=redefined-outer-name,unused-variable,protected-access

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import reconcile_scans  # noqa: E402


REPORT_COMMENT = """📊 **Accessibility analysis complete** for `https://lib.hoover.mcdaniel.edu`.

| Metric | Count |
|--------|-------|
| Total PDFs found | 3 |
| Analysed | 1 |
| ✅ Accessible | 1 |
| ❌ Issues found | 0 |
| ⏳ Pending analysis | 1 |
| ⚠️ Errors | 1 |
"""

PAUSE_COMMENT = """⚠️ **Partial scan paused after 5 automatic continuation attempts.**

There are still **1 pending PDFs** for this site.
[View latest analysis run](https://github.com/mgifford/pdf-crawler/actions/runs/9001)
"""


def _issue(number=309, **overrides):
    issue = {
        "number": number,
        "title": "SCAN: https://lib.hoover.mcdaniel.edu BLOOM",
        "state": "open",
        "body": "## Scan Request\n\nURL: https://lib.hoover.mcdaniel.edu\n\nBefore/after comparison with #305.",
        "labels": [{"name": "scan-partial"}],
        "html_url": f"https://github.com/mgifford/pdf-crawler/issues/{number}",
        "created_at": "2026-12-05T17:00:00Z",
        "updated_at": "2026-12-05T22:16:59Z",
        "comments": [
            {
                "body": REPORT_COMMENT,
                "created_at": "2026-12-05T22:16:56Z",
                "html_url": f"https://github.com/mgifford/pdf-crawler/issues/{number}#issuecomment-1",
                "user": {"login": "github-actions"},
            },
            {
                "body": PAUSE_COMMENT,
                "created_at": "2026-12-05T22:16:59Z",
                "html_url": f"https://github.com/mgifford/pdf-crawler/issues/{number}#issuecomment-2",
                "user": {"login": "github-actions"},
            },
        ],
    }
    issue.update(overrides)
    return issue


def _manifest(urls=None):
    urls = urls or [
        "https://www.fdlp.gov/a.pdf",
        "https://www.fdlp.gov/b.pdf",
        "https://www.fdlp.gov/c.pdf",
    ]
    entries = []
    for index, url in enumerate(urls):
        if index == 0:
            analysis = {
                "status": "analysed",
                "report": {"Accessible": True},
                "errors": [],
            }
        elif index == 1:
            analysis = {"status": "pending", "report": None, "errors": []}
        else:
            analysis = {
                "status": "error",
                "report": None,
                "errors": ["File not found: crawled_files/lib.hoover.mcdaniel.edu/c.pdf"],
            }
        entries.append(
            {
                "url": url,
                "site": "lib.hoover.mcdaniel.edu",
                "filename": url.rsplit("/", 1)[-1],
                "file_hash": f"hash-{index}",
                "md5": f"md5-{index}",
                "file_size_bytes": 1000 if index == 1 else 2000,
                "status": analysis["status"],
                "report": analysis["report"],
                "errors": analysis["errors"],
                "analyses": {"bloom": analysis},
            }
        )
    return entries


def _archive(tmp_path, urls=None):
    urls = urls or [
        "https://www.fdlp.gov/a.pdf",
        "https://www.fdlp.gov/b.pdf",
        "https://www.fdlp.gov/c.pdf",
    ]
    archive_root = tmp_path / "docs" / "reports"
    archive_file = "2026-12-05_18-31-31-297_lib.hoover.mcdaniel.edu.html"
    (archive_root / archive_file).parent.mkdir(parents=True, exist_ok=True)
    (archive_root / archive_file).write_text("<html></html>", encoding="utf-8")
    bundle = archive_root / Path(archive_file).stem
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "report.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total_files": len(urls),
                    "analysed": 1,
                    "pending": 1,
                    "errored": 1,
                },
                "files": [{"url": url} for url in urls],
            }
        ),
        encoding="utf-8",
    )
    index = [
        {
            "date": "2026-12-05T18:31:31+00:00",
            "archive_file": archive_file,
            "issue_url": "https://github.com/mgifford/pdf-crawler/issues/309#issuecomment-1",
            "total": len(urls),
            "analysed": 1,
        }
    ]
    return archive_root, index


def _plan(tmp_path, issues, *, archive=True, runs=None, artifacts=None):
    archive_root, index = _archive(tmp_path) if archive else (None, [])
    return reconcile_scans.build_reconciliation_plan(
        issues,
        manifest_entries=_manifest(),
        archive_index=index,
        archive_root=archive_root,
        runs=runs or {},
        artifacts=artifacts or {},
        states_by_issue={},
        now="2026-12-21T00:00:00+00:00",
    )


def test_parse_scope_scope_engine_and_limits():
    scope = reconcile_scans.parse_issue_scope(
        _issue(body="URL: https://lib.hoover.mcdaniel.edu\nNumber: 250\nPDFs: 75")
    )
    assert scope["site"] == "lib.hoover.mcdaniel.edu"
    assert scope["crawler"] == "bloom"
    assert scope["limits"] == {"max_pages": 250, "max_pdfs": 75}
    assert scope["limits_source"] == {
        "max_pages": "issue-body",
        "max_pdfs": "issue-body",
    }


def test_report_counts_and_latest_status_are_parsed():
    assert reconcile_scans.parse_report_counts(REPORT_COMMENT)["total"] == 3
    assert reconcile_scans.parse_report_counts(PAUSE_COMMENT)["pending"] == 1
    latest_status, latest_summary = reconcile_scans._latest_status_comments(
        _issue()["comments"]
    )
    assert latest_status["kind"] == "paused"
    assert latest_status["run_id"] == "9001"
    assert latest_summary["kind"] == "reported_complete"
    assert latest_summary["counts"]["total"] == 3


def test_plan_classifies_stranded_issue_and_keeps_provenance(tmp_path):
    plan = _plan(
        tmp_path=tmp_path,
        issues=[_issue()],
    )
    case = plan["cases"][0]
    assert case["classification"] == "stranded_partial"
    assert case["issue_number"] == 309
    assert case["inventory_snapshot_available"] is True
    assert case["archive_total_matches_latest_report"] is True
    assert case["archive_progress_matches_latest_report"] is True
    assert case["manifest_snapshot"]["error_classes"] == {"missing_input": 1}
    assert case["manifest_snapshot"]["counts"] == {
        "total": 3,
        "analysed": 1,
        "pending": 1,
        "errors": 1,
    }
    assert case["planned_action"] == "pilot_recovery_after_approval"
    assert case["referenced_issues"] == [305]
    assert "missing_input_errors_present" in case["risk_flags"]


def test_non_scan_and_pr_issues_are_excluded(tmp_path):
    plan = _plan(
        tmp_path,
        [
            _issue(),
            _issue(number=308, title="Tracking PDF accessibility over time"),
            _issue(number=777, title="SCAN: example.test", pull_request={"url": "x"}),
        ],
    )
    assert [case["issue_number"] for case in plan["cases"]] == [309]


def test_active_run_is_not_marked_stranded(tmp_path):
    plan = _plan(
        tmp_path,
        [_issue()],
        runs={
            "9001": {
                "id": 9001,
                "status": "in_progress",
                "conclusion": None,
                "html_url": "https://github.com/x/y/actions/runs/9001",
            }
        },
    )
    case = plan["cases"][0]
    assert case["classification"] == "active_worker"
    assert case["planned_action"] == "wait_for_active_worker"
    assert "active_workflow_run" in case["risk_flags"]


def test_missing_outdated_archive_is_not_treated_as_verified_inventory(tmp_path):
    issue = _issue()
    archive_root, index = _archive(tmp_path)
    index[0]["total"] = 207
    plan = reconcile_scans.build_reconciliation_plan(
        [issue],
        manifest_entries=_manifest(),
        archive_index=index,
        archive_root=archive_root,
        now="2026-12-21T00:00:00+00:00",
    )
    case = plan["cases"][0]
    assert case["archive_total_matches_latest_report"] is False
    assert "archive_total_differs_from_latest_report" in case["risk_flags"]


def test_same_target_is_flagged_no_automatic_duplicate(tmp_path):
    same_scope = _issue(number=310)
    different_scope = _issue(
        number=298,
        title="SCAN: https://lib.hoover.mcdaniel.edu BLOOM",
        body="URL: https://lib.hoover.mcdaniel.edu\nNumber: 100",
    )
    plan = _plan(tmp_path, [_issue(), same_scope, different_scope])
    assert plan["summary"]["open_recognised_requests"] == 3
    kinds = {group["kind"] for group in plan["overlap_groups"]}
    assert "same_request_parameters" in kinds
    assert "shared_site_only" in kinds
    assert plan["summary"]["dry_run_only"] is True
    assert plan["summary"]["live_remediation_available"] is False
    assert plan["execution_budget"]["analysis_job_timeout_minutes"] == 60


def test_markdown_output_records_evidence_and_approval_gate(tmp_path):
    plan = _plan(tmp_path, [_issue()])
    markdown = reconcile_scans.render_markdown(plan)
    assert "Read-only plan" in markdown
    assert "#309" in markdown
    assert "pilot_recovery_after_approval" in markdown
    assert "Approval gate" in markdown
    assert "no write mode" in markdown.lower()
