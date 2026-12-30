"""Tests for request-scoped coverage summaries and concise status comments."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import report_coverage  # noqa: E402


def _entry(url: str, *, accessible: bool = False):
    return {
        "url": url,
        "site": "example.test",
        "status": "analysed",
        "report": {"Accessible": accessible},
        "analyses": {
            "original": {
                "status": "analysed",
                "report": {"Accessible": accessible},
                "errors": [],
            }
        },
    }


def _coverage():
    state = {
        "scan_id": "issue-42-crawl-1001",
        "issue_number": 42,
        "profile": {
            "engine": "original",
            "fingerprint": "abcdef0123456789abcdef0123456789",
            "rules_sha256": "rules",
            "run_verapdf": False,
        },
        "discovery": {"pages_crawled": 10, "status": "pages_visited"},
        "created_at": "2026-12-20T00:00:00+00:00",
        "updated_at": "2026-12-20T00:10:00+00:00",
        "status": "incomplete",
        "revision": 4,
        "attempt": 1,
        "work": {
            "counts": {
                "total": 4,
                "completed": 2,
                "reused": 0,
                "pending": 1,
                "retryable_errors": 0,
                "terminal_errors": 0,
                "excluded": 1,
                "missing_from_manifest": 0,
            },
            "items": {
                "a": {
                    "url": "https://example.test/a.pdf",
                    "state": "completed",
                    "content": {"sha256": "a" * 64},
                },
                "b": {
                    "url": "https://example.test/b.pdf",
                    "state": "completed",
                    "content": {"sha256": "b" * 64},
                },
                "c": {
                    "url": "https://example.test/c.pdf",
                    "state": "excluded",
                    "content": {"sha256": "c" * 64},
                    "last_error_kind": "content_changed",
                },
                "d": {
                    "url": "https://example.test/d.pdf",
                    "state": "pending",
                    "content": {},
                },
            },
        },
        "publication": {"status": "pending"},
    }
    request = {
        "crawl_url": "https://example.test",
        "site": "example.test",
        "crawler_version": "original",
        "scan_language": "en",
        "max_pages": 25,
        "max_pdfs": 10,
        "run_verapdf": False,
    }
    entries = [
        _entry("https://example.test/a.pdf", accessible=True),
        _entry("https://example.test/b.pdf"),
        {"url": "https://example.test/c.pdf", "site": "example.test"},
        {"url": "https://example.test/d.pdf", "site": "example.test"},
    ]
    return report_coverage.build_scan_coverage(request, state, entries)


def test_coverage_uses_state_counts_and_separates_identities():
    coverage = _coverage()
    counts = coverage["coverage"]
    assert counts["unique_pdf_urls"] == 4
    assert counts["unique_content_identities"] == 3
    assert counts["content_identity_unknown"] == 1
    assert counts["planned_evaluations"] == 4
    assert counts["completed_evaluations"] == 2
    assert counts["pending_evaluations"] == 1
    assert counts["excluded_evaluations"] == 1
    assert counts["evaluated"] == 2
    assert counts["not_evaluated"] == 2
    assert counts["coverage_ratio"] == 0.5
    assert coverage["outcomes"] == {
        "no_automated_issues_detected": 1,
        "automated_issues_detected": 1,
        "evaluated_without_readable_report": 0,
    }
    assert coverage["errors_by_kind"] == {"content_changed": 1}


def test_coverage_retains_unknown_checker_version_as_machine_data_only():
    coverage = _coverage()
    assert coverage["profile"]["engine"] == "original"
    assert coverage["profile"]["checker_version"] is None
    assert coverage["profile"]["fingerprint"]


def test_report_links_require_exact_scan_identity():
    index = [
        {"scan_id": "other-scan", "archive_file": "other.html"},
        {
            "scan_id": "issue-42-crawl-1001",
            "archive_file": "2026-12-20_01-02-03-004_example.test.html",
        },
    ]
    links = report_coverage.report_links_for_scan(
        index, "issue-42-crawl-1001", "https://example.github.io/crawler/"
    )
    assert links == {
        "html": "https://example.github.io/crawler/reports/2026-12-20_01-02-03-004_example.test.html",
        "json": "https://example.github.io/crawler/reports/2026-12-20_01-02-03-004_example.test/report.json",
        "csv": "https://example.github.io/crawler/reports/2026-12-20_01-02-03-004_example.test/report.csv",
        "structured_json": "https://example.github.io/crawler/reports/2026-12-20_01-02-03-004_example.test/report_structured.json",
        "history": "https://example.github.io/crawler/reports.html",
    }
    assert report_coverage.report_links_for_scan(index, "missing", "https://x") is None


def test_concise_comment_has_coverage_and_no_pdf_table():
    coverage = _coverage()
    decision = {
        "scan_id": "issue-42-crawl-1001",
        "outcome": "incomplete",
        "reason": "terminal_exclusions",
        "message": "One content-changed record requires a fresh request.",
    }
    links = {
        "html": "https://example.test/report.html",
        "json": "https://example.test/report.json",
        "csv": "https://example.test/report.csv",
        "structured_json": "https://example.test/report_structured.json",
        "history": "https://example.test/reports.html",
    }
    body = report_coverage.render_coverage_comment(
        decision,
        coverage,
        report_links=links,
        run_url="https://example.test/run/1",
    )
    assert body.startswith("<!-- pdf-crawler-scan-status: issue-42-crawl-1001 -->")
    assert "## Scan status: incomplete" in body
    assert "| Completed evaluations | 2 |" in body
    assert "| Distinct content identities | 3 |" in body
    assert "No automated issues detected" in body
    assert "Automated issues detected" in body
    assert "Analysis coverage:** 50.0% (2/4)" in body
    assert "content_changed: 1" in body
    assert "profile fingerprint" in body
    assert "version unknown" not in body.lower()
    assert "https://example.test/run/1" in body
    assert "https://example.test/report.html" in body
    assert "| PDF | Accessible |" not in body
    assert "not a WCAG or PDF/UA conformance claim" in body


def test_comment_omits_unpublished_report_links():
    decision = {
        "scan_id": "issue-42-crawl-1001",
        "outcome": "publication_pending",
        "message": "Publication is pending.",
    }
    body = report_coverage.render_coverage_comment(decision, _coverage())
    assert "Scan status: publication pending" in body
    assert "HTML report" not in body


def test_comment_shows_blocked_pages_only_when_there_are_some():
    decision = {"outcome": "failed", "message": "Blocked."}
    coverage = _coverage()
    assert "blocked by the site" not in report_coverage.render_coverage_comment(
        decision, coverage
    )
    coverage["discovery"]["pages_blocked"] = 40
    body = report_coverage.render_coverage_comment(decision, coverage)
    assert "10 pages visited · 40 blocked by the site · started" in body


def test_comment_shows_links_left_out_because_of_robots_txt():
    decision = {"outcome": "complete", "message": "Done."}
    coverage = _coverage()
    assert "robots.txt" not in report_coverage.render_coverage_comment(decision, coverage)
    coverage["discovery"]["robots_skipped"] = 7
    body = report_coverage.render_coverage_comment(decision, coverage)
    assert "10 pages visited · 7 links not opened because of robots.txt · started" in body
