"""Behavioural tests for Phase 0 scan request and closure lifecycle rules."""

# pylint: disable=redefined-outer-name,unused-argument,unused-variable

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

# Allow importing from scripts/
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import scan_lifecycle as lifecycle  # noqa: E402


SITE = "example.test"


def _raw_request(**overrides: Any) -> Dict[str, Any]:
    raw = {
        "schema_version": 1,
        "crawl_run_id": "1001",
        "issue_number": 42,
        "crawl_url": "https://example.test/docs",
        "site": SITE,
        "max_pages": 500,
        "max_pdfs": 200,
        "run_verapdf": False,
        "crawler_version": "original",
        "scan_language": "en",
        "notes": "",
    }
    raw.update(overrides)
    return raw


def _request(**overrides: Any) -> Dict[str, Any]:
    return lifecycle.validate_request(_raw_request(**overrides))


def _entry(
    url: str,
    *,
    site: str | None = None,
    filename: str | None = None,
    status: str = "pending",
    analyses: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    value = {
        "url": url,
        "site": site or url.split("/")[2],
        "filename": filename or url.rsplit("/", 1)[-1],
        "status": status,
        "errors": [],
    }
    if analyses is not None:
        value["analyses"] = analyses
    return value


def _analysed_engine() -> Dict[str, Any]:
    return {"status": "analysed", "report": {"Accessible": True}, "errors": []}


def _pending_engine() -> Dict[str, Any]:
    return {"status": "pending", "report": None, "errors": []}


def _error_engine(
    message: str = "failed to parse", error_kind: str | None = None
) -> Dict[str, Any]:
    value = {"status": "error", "report": None, "errors": [message]}
    if error_kind:
        value["error_kind"] = error_kind
    return value


def _snapshot(
    entries: List[Dict[str, Any]],
    request: Dict[str, Any],
    tmp_path: Path,
    *,
    pages_crawled: int | None = 2,
    spot_check: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    if pages_crawled is not None:
        site_dir = tmp_path / "crawled" / SITE
        site_dir.mkdir(parents=True, exist_ok=True)
        (site_dir / "_crawled_pages.json").write_text(
            json.dumps([f"https://example.test/page-{i}" for i in range(pages_crawled)]),
            encoding="utf-8",
        )
    return lifecycle.build_work_snapshot(
        request,
        entries,
        crawled_dir=tmp_path / "crawled",
        spot_check=spot_check,
    )


def _work_snapshot(
    urls: List[str],
    request: Dict[str, Any],
    tmp_path: Path,
    *,
    pages_crawled: int | None = 2,
) -> Dict[str, Any]:
    """Build the snapshot as the crawl would, before this analysis pass."""
    pending_entries = [
        _entry(url, analyses={request["crawler_version"]: _pending_engine()})
        for url in urls
    ]
    return _snapshot(pending_entries, request, tmp_path, pages_crawled=pages_crawled)


def _write_file(tmp_path: Path, filename: str) -> None:
    site_dir = tmp_path / "crawled" / SITE
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / filename).write_bytes(b"%PDF-1.4 fixture")


def _report_for(request: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "scan": {
            "id": lifecycle.scan_id_for_request(request),
            "engine": request["crawler_version"],
            "site": request["site"],
        },
        "files": [{"url": item["url"]} for item in snapshot["items"]],
    }


@pytest.fixture()
def retry_decision(tmp_path):
    request = _request()
    snapshot = _work_snapshot(
        ["https://example.test/done.pdf", "https://example.test/next.pdf"],
        request,
        tmp_path,
    )
    entries = [
        _entry(
            "https://example.test/done.pdf",
            analyses={"original": _analysed_engine()},
        ),
        _entry(
            "https://example.test/next.pdf",
            analyses={"original": _pending_engine()},
        ),
    ]
    _write_file(tmp_path, "next.pdf")
    report = _report_for(request, snapshot)
    return request, snapshot, entries, report


# ---------------------------------------------------------------------------
# Request and work snapshot validation
# ---------------------------------------------------------------------------


def test_request_round_trip_preserves_scan_configuration():
    request = _request(
        crawler_version="bloom",
        run_verapdf=True,
        scan_language="fr",
        max_pages=1234,
        max_pdfs=77,
        notes="Example scan",
    )
    assert request["crawl_run_id"] == "1001"
    assert request["site"] == SITE
    assert request["max_pages"] == 1234
    assert request["max_pdfs"] == 77
    assert request["crawler_version"] == "bloom"
    assert request["run_verapdf"] is True
    assert request["scan_language"] == "fr"
    assert lifecycle.scan_id_for_request(request) == "issue-42-crawl-1001"


def test_request_rejects_mismatched_original_crawl_identity():
    with pytest.raises(lifecycle.LifecycleError, match="crawl_run_id"):
        lifecycle.validate_request(_raw_request(), expected_crawl_run_id="9999")


def test_request_rejects_issue_mismatch_and_unsafe_site():
    with pytest.raises(lifecycle.LifecycleError, match="issue_number"):
        lifecycle.validate_request(_raw_request(), expected_issue_number=43)
    with pytest.raises(lifecycle.LifecycleError, match="site does not match"):
        lifecycle.validate_request(_raw_request(site="other.test"))


def test_build_work_snapshot_is_scoped_to_site_and_engine(tmp_path):
    request = _request(crawler_version="bloom")
    entries = [
        _entry("https://example.test/a.pdf", analyses={"bloom": _analysed_engine()}),
        _entry("https://example.test/b.pdf", analyses={"bloom": _pending_engine()}),
        _entry(
            "https://example.test/c.pdf",
            analyses={"bloom": _pending_engine(), "original": _analysed_engine()},
        ),
        _entry("https://other.test/d.pdf", analyses={"bloom": _pending_engine()}),
        _entry("https://example.test/e.pdf", analyses={"original": _analysed_engine()}),
    ]
    snapshot = _snapshot(entries, request, tmp_path)
    assert [item["url"] for item in snapshot["items"]] == [
        "https://example.test/b.pdf",
        "https://example.test/c.pdf",
        "https://example.test/e.pdf",
    ]
    assert snapshot["engine"] == "bloom"
    assert snapshot["scan_id"] == "issue-42-crawl-1001"
    assert snapshot["request_fingerprint"] == lifecycle.request_fingerprint(request)


def test_work_snapshot_rejects_wrong_generation_or_engine(retry_decision):
    request, snapshot, _, _ = retry_decision
    wrong_id = dict(snapshot, scan_id="issue-42-crawl-9999")
    with pytest.raises(lifecycle.LifecycleError, match="scan_id"):
        lifecycle.validate_work_snapshot(wrong_id, request)
    wrong_engine = dict(snapshot, engine="bloom")
    with pytest.raises(lifecycle.LifecycleError, match="engine"):
        lifecycle.validate_work_snapshot(wrong_engine, request)


# ---------------------------------------------------------------------------
# Report identity and progress counting
# ---------------------------------------------------------------------------


def test_report_identity_requires_matching_scan_engine_site_and_work_list(retry_decision):
    request, snapshot, _, report = retry_decision
    assert lifecycle.validate_report_identity(report, request, snapshot)
    assert not lifecycle.validate_report_identity(
        {**report, "scan": {**report["scan"], "engine": "bloom"}}, request, snapshot
    )
    assert not lifecycle.validate_report_identity(
        {**report, "files": report["files"][:1]}, request, snapshot
    )
    assert not lifecycle.validate_report_identity({"files": []}, request, snapshot)


def test_progress_counts_errors_pending_and_completed_separately(tmp_path):
    request = _request()
    snapshot = _work_snapshot(
        [
            "https://example.test/a.pdf",
            "https://example.test/b.pdf",
            "https://example.test/c.pdf",
        ],
        request,
        tmp_path,
    )
    entries = [
        _entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()}),
        _entry("https://example.test/b.pdf", analyses={"original": _pending_engine()}),
        _entry("https://example.test/c.pdf", analyses={"original": _error_engine()}),
    ]
    counts = lifecycle.count_work_progress(snapshot, entries, request)
    assert counts["completed"] == 1
    assert counts["pending"] == 1
    assert counts["errors"] == 1
    assert counts["total"] == 3


def test_engine_status_does_not_borrow_a_missing_engine_report():
    entry = _entry(
        "https://example.test/a.pdf",
        analyses={"bloom": _analysed_engine()},
    )
    entry["status"] = "analysed"
    entry["report"] = {"Accessible": True}
    assert lifecycle.engine_status(entry, "bloom") == "completed"
    assert lifecycle.engine_status(entry, "original") == "pending"


# ---------------------------------------------------------------------------
# Closure decision matrix
# ---------------------------------------------------------------------------


def test_complete_requires_all_work_and_valid_publication(retry_decision):
    request, snapshot, entries, report = retry_decision
    done_entries = [
        _entry(
            "https://example.test/done.pdf",
            analyses={"original": _analysed_engine()},
        ),
        _entry(
            "https://example.test/next.pdf",
            analyses={"original": _analysed_engine()},
        ),
    ]
    decision = lifecycle.classify_scan(
        request,
        snapshot,
        done_entries,
        report_valid=lifecycle.validate_report_identity(report, request, snapshot),
        publication_ok=True,
    )
    assert decision["outcome"] == "complete"
    assert decision["label"] == "scan-complete"
    assert decision["should_close"] is True
    assert decision["state_reason"] == "completed"
    assert decision["counts"]["completed"] == 2


def test_worker_budget_is_not_completion(tmp_path):
    request = _request(max_pdfs=1)
    snapshot = _work_snapshot(
        ["https://example.test/a.pdf", "https://example.test/b.pdf"],
        request,
        tmp_path,
    )
    entries = [
        _entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()}),
        _entry("https://example.test/b.pdf", analyses={"original": _pending_engine()}),
    ]
    _write_file(tmp_path, "b.pdf")
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=0, max_attempts=5, report_valid=True
    )
    assert decision["outcome"] == "retry_scheduled"
    assert decision["should_close"] is False
    assert decision["should_dispatch"] is True
    assert decision["next_attempt"] == 1
    assert decision["counts"]["pending"] == 1


def test_retry_budget_exhaustion_is_incomplete_not_complete(tmp_path):
    request = _request()
    entries = [_entry("https://example.test/next.pdf", analyses={"original": _pending_engine()})]
    _write_file(tmp_path, "next.pdf")
    snapshot = _snapshot(entries, request, tmp_path)
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=5, max_attempts=5, report_valid=True
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "retry_budget_exhausted"
    assert decision["label"] == "scan-partial"
    assert decision["should_close"] is False
    assert decision["should_dispatch"] is False
    assert "not a completed scan" in decision["message"]


def test_remaining_analysis_errors_are_not_accessibility_failures(tmp_path):
    request = _request()
    entries = [_entry("https://example.test/broken.pdf", analyses={"original": _error_engine()})]
    snapshot = _snapshot(entries, request, tmp_path)
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=5, max_attempts=5, report_valid=True
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "analysis_errors_remaining"
    assert decision["counts"]["errors"] == 1
    assert "not accessibility failures" in decision["message"]


def test_terminal_exclusions_are_not_retried_or_reported_as_failures(tmp_path):
    request = _request()
    snapshot = _work_snapshot(
        ["https://example.test/a.pdf", "https://example.test/table.xlsx"],
        request,
        tmp_path,
    )
    entries = [
        _entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()}),
        _entry(
            "https://example.test/table.xlsx",
            analyses={"original": _error_engine(
                "Not a PDF file: .xlsx", error_kind="unsupported_file_type"
            )},
        ),
    ]
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=0, max_attempts=5, report_valid=True
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "terminal_exclusions"
    assert decision["should_dispatch"] is False
    assert decision["should_close"] is False
    assert decision["counts"]["terminal_exclusions"] == 1
    assert decision["counts"]["retryable_errors"] == 0
    assert "not accessibility failures" in decision["message"]


def test_changed_content_requires_a_fresh_request_instead_of_retrying_old_hash(tmp_path):
    request = _request()
    snapshot = _work_snapshot(
        ["https://example.test/a.pdf", "https://example.test/changed.pdf"],
        request,
        tmp_path,
    )
    entries = [
        _entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()}),
        _entry(
            "https://example.test/changed.pdf",
            analyses={
                "original": _error_engine(
                    "Content changed on re-fetch; fresh crawl required",
                    error_kind="content_changed",
                )
            },
        ),
    ]
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=0, max_attempts=5, report_valid=True
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "terminal_exclusions"
    assert decision["should_dispatch"] is False
    assert decision["counts"]["terminal_exclusions"] == 1
    assert decision["counts"]["retryable_errors"] == 0
    assert "content changed" in decision["message"]


def test_failed_publication_leaves_issue_open_in_publication_pending(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = lifecycle.classify_scan(
        request, snapshot, entries, report_valid=True, publication_ok=False
    )
    assert decision["outcome"] == "publication_pending"
    assert decision["label"] == "scan-publication-pending"
    assert decision["should_close"] is False
    assert decision["should_dispatch"] is False


def test_invalid_report_blocks_closure(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = lifecycle.classify_scan(
        request, snapshot, entries, report_valid=False, publication_ok=True
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "report_invalid"
    assert decision["should_close"] is False


def test_missing_artifact_is_not_analysis_failure_or_success(tmp_path):
    request = _request()
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _pending_engine()})]
    snapshot = _snapshot(entries, request, tmp_path)
    decision = lifecycle.classify_scan(
        request,
        snapshot,
        entries,
        report_valid=True,
        artifact_available=False,
        crawled_dir=tmp_path / "crawled",
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "artifact_missing"
    assert decision["counts"]["errors"] == 0
    assert decision["should_dispatch"] is False


def test_retryable_missing_input_reuses_same_artifact_until_budget(tmp_path):
    request = _request()
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _pending_engine()})]
    snapshot = _snapshot(entries, request, tmp_path)  # no local PDF on purpose
    decision = lifecycle.classify_scan(
        request,
        snapshot,
        entries,
        attempt=1,
        max_attempts=5,
        report_valid=True,
        crawled_dir=tmp_path / "crawled",
    )
    assert decision["outcome"] == "retry_scheduled"
    assert decision["reason"] == "missing_input"
    assert decision["counts"]["missing_inputs"] == 1
    assert decision["should_dispatch"] is True


def test_verified_zero_discovery_completes_but_unreachable_site_does_not(tmp_path):
    request = _request()
    snapshot = _snapshot([], request, tmp_path, pages_crawled=3)
    zero_report = _report_for(request, snapshot)
    decision = lifecycle.classify_scan(
        request,
        snapshot,
        [],
        report_valid=lifecycle.validate_report_identity(zero_report, request, snapshot),
        publication_ok=True,
    )
    assert decision["outcome"] == "complete"
    assert decision["reason"] == "verified_zero_discovery"

    unreachable = _snapshot(
        [],
        request,
        tmp_path,
        pages_crawled=0,
        spot_check={"seed_status": None, "robots_blocked": False},
    )
    blocked_decision = lifecycle.classify_scan(
        request,
        unreachable,
        [],
        report_valid=lifecycle.validate_report_identity(
            _report_for(request, unreachable), request, unreachable
        ),
    )
    assert blocked_decision["outcome"] == "failed"
    assert blocked_decision["reason"] == "discovery_unreachable"
    assert blocked_decision["should_close"] is False


@pytest.mark.parametrize(
    ("seed_status", "cause", "action"),
    [
        (401, "refused the crawler (HTTP 401)", "Ask the site owner"),
        (403, "refused the crawler (HTTP 403)", "Ask the site owner"),
        (404, "not found (HTTP 404)", "submit a new scan"),
        (410, "not found (HTTP 410)", "submit a new scan"),
        (408, "busy or had an error (HTTP 408)", "reopen this issue later"),
        (429, "busy or had an error (HTTP 429)", "reopen this issue later"),
        (503, "busy or had an error (HTTP 503)", "reopen this issue later"),
        (418, "did not return the starting page (HTTP 418)", "opens in a browser"),
        (None, "could not connect", "Check the spelling"),
        (200, "could not read any pages", "more specific page"),
    ],
)
def test_failed_discovery_message_names_cause_and_next_step(
    tmp_path, seed_status, cause, action
):
    request = _request()
    snapshot = _snapshot(
        [],
        request,
        tmp_path,
        pages_crawled=0,
        spot_check={"seed_status": seed_status},
    )
    decision = lifecycle.classify_scan(request, snapshot, [])
    assert decision["outcome"] == "failed"
    assert decision["should_close"] is False
    assert decision["should_dispatch"] is False
    assert cause in decision["message"]
    assert action in decision["message"]
    assert "not a zero-PDF result" in decision["message"]


def test_unchanged_sitemap_pdfs_still_complete_without_pages(tmp_path):
    """PDFs found without reading a page, and already analysed, are not a failure."""
    request = _request()
    _write_file(tmp_path, "a.pdf")
    snapshot = _snapshot(
        [], request, tmp_path, pages_crawled=0, spot_check={"seed_status": 200}
    )
    decision = lifecycle.classify_scan(request, snapshot, [])
    assert decision["outcome"] == "complete"


def _record_blocked_pages(tmp_path: Path, count: int) -> None:
    site_dir = tmp_path / "crawled" / SITE
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "_blocked_pages.json").write_text(
        json.dumps([f"https://example.test/blocked-{i}" for i in range(count)]),
        encoding="utf-8",
    )


@pytest.mark.parametrize("pages_crawled", [0, 14])
def test_blocked_pages_prevent_a_zero_pdf_completion(tmp_path, pages_crawled):
    request = _request()
    _record_blocked_pages(tmp_path, 40)
    snapshot = _snapshot(
        [],
        request,
        tmp_path,
        pages_crawled=pages_crawled,
        spot_check={"seed_status": 200},
    )
    decision = lifecycle.classify_scan(request, snapshot, [])
    assert decision["outcome"] == "failed"
    assert decision["reason"] == "discovery_blocked"
    assert decision["should_close"] is False
    assert f"40 of {40 + pages_crawled} page(s)" in decision["message"]


def test_blocked_site_with_only_leftover_pdfs_fails_once_without_retrying(tmp_path):
    request = _request()
    entries = [
        _entry("https://example.test/old.pdf", analyses={"original": _error_engine()}),
        _entry("https://example.test/older.pdf", analyses={"original": _pending_engine()}),
    ]
    snapshot = _snapshot(
        entries, request, tmp_path, pages_crawled=0, spot_check={"seed_status": 403}
    )
    decision = _decision_for(entries, request, snapshot, attempt=0)
    assert decision["outcome"] == "failed"
    assert decision["reason"] == "discovery_unreachable"
    assert decision["should_dispatch"] is False
    assert "HTTP 403" in decision["message"]
    assert "2 PDF(s) listed by earlier scans" in decision["message"]

    entries[0]["analyses"]["original"] = _analysed_engine()
    assert _decision_for(entries, request, snapshot, attempt=0)["outcome"] != "failed"


def test_completed_scan_mentions_blocked_pages(tmp_path):
    request = _request()
    _record_blocked_pages(tmp_path, 3)
    url = "https://example.test/a.pdf"
    snapshot = _work_snapshot([url], request, tmp_path)
    entries = [_entry(url, analyses={request["crawler_version"]: _analysed_engine()})]
    decision = lifecycle.classify_scan(request, snapshot, entries)
    assert decision["outcome"] == "complete"
    assert "blocked 3 page(s)" in decision["message"]


def _record_robots_blocks(tmp_path: Path, urls: List[str]) -> None:
    site_dir = tmp_path / "crawled" / SITE
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "_robots_blocked.json").write_text(json.dumps(urls), encoding="utf-8")


def test_site_that_disallows_the_crawler_fails_with_the_reason(tmp_path):
    request = _request()
    _record_robots_blocks(tmp_path, ["https://example.test/"])
    for spot in ({"seed_status": 403, "robots_blocked": True}, {"seed_status": 200}):
        snapshot = _snapshot([], request, tmp_path, pages_crawled=0, spot_check=spot)
        decision = lifecycle.classify_scan(request, snapshot, [])
        assert decision["outcome"] == "failed"
        assert decision["should_dispatch"] is False
        assert "robots.txt does not allow the crawler" in decision["message"]


def test_disallowed_pdfs_prevent_a_zero_pdf_completion(tmp_path):
    request = _request()
    _record_robots_blocks(tmp_path, ["https://example.test/A.PDF?v=1"])
    snapshot = _snapshot([], request, tmp_path, pages_crawled=3)
    decision = lifecycle.classify_scan(request, snapshot, [])
    assert decision["outcome"] == "failed"
    assert decision["reason"] == "discovery_robots_disallowed"
    assert "found 1 PDF(s)" in decision["message"]


@pytest.mark.parametrize("urls", [[], ["https://example.test/a.pdf"]])
def test_completed_scan_mentions_links_robots_txt_left_out(tmp_path, urls):
    """A disallowed page, such as site search, does not stop a scan completing."""
    request = _request()
    _record_robots_blocks(tmp_path, ["https://example.test/search"])
    snapshot = _work_snapshot(urls, request, tmp_path)
    entries = [
        _entry(url, analyses={request["crawler_version"]: _analysed_engine()})
        for url in urls
    ]
    decision = lifecycle.classify_scan(request, snapshot, entries)
    assert decision["outcome"] == "complete"
    assert "robots.txt does not allow 1 link(s)" in decision["message"]


def test_zero_discovery_without_page_metadata_is_not_completion(tmp_path):
    request = _request()
    snapshot = _snapshot([], request, tmp_path, pages_crawled=None)
    decision = lifecycle.classify_scan(
        request,
        snapshot,
        [],
        report_valid=lifecycle.validate_report_identity(
            _report_for(request, snapshot), request, snapshot
        ),
    )
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "discovery_unverified"


def test_original_bloom_verapdf_and_language_are_independent_scan_contexts(tmp_path):
    for engine, language, verapdf in [
        ("original", "en", False),
        ("bloom", "fr", True),
    ]:
        request = _request(
            crawler_version=engine,
            scan_language=language,
            run_verapdf=verapdf,
            crawl_run_id="2002",
        )
        entries = [
            _entry(
                "https://example.test/a.pdf",
                analyses={engine: _pending_engine()},
            )
        ]
        _write_file(tmp_path, "a.pdf")
        snapshot = _snapshot(entries, request, tmp_path)
        decision = lifecycle.classify_scan(
            request, snapshot, entries, attempt=5, max_attempts=5, report_valid=True
        )
        assert snapshot["engine"] == engine
        assert request["scan_language"] == language
        assert request["run_verapdf"] is verapdf
        assert decision["scan_id"] == "issue-42-crawl-2002"


def test_multi_batch_scan_resumes_on_a_clean_runner_with_same_identity(tmp_path):
    """A second runner uses the persisted snapshot and original crawl identity."""
    request = _request(max_pdfs=2)
    urls = [f"https://example.test/doc{i}.pdf" for i in range(1, 4)]
    snapshot = _work_snapshot(urls, request, tmp_path)
    for i in range(1, 4):
        _write_file(tmp_path, f"doc{i}.pdf")
    # Persist the snapshot, as the crawl metadata artifact does.
    snapshot_path = tmp_path / "work_items.json"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")

    first_batch = [
        _entry(urls[0], analyses={"original": _analysed_engine()}),
        _entry(urls[1], analyses={"original": _analysed_engine()}),
        _entry(urls[2], analyses={"original": _pending_engine()}),
    ]
    for i in range(1, 3):
        (tmp_path / "crawled" / SITE / f"doc{i}.pdf").unlink()
    first = lifecycle.classify_scan(
        request,
        json.loads(snapshot_path.read_text(encoding="utf-8")),
        first_batch,
        attempt=0,
        max_attempts=5,
        report_valid=True,
        crawled_dir=tmp_path / "crawled",
    )
    assert first["outcome"] == "retry_scheduled"
    assert first["next_attempt"] == 1
    fake = FakeGitHub(comments=_generation_comments())
    lifecycle.apply_decision(first, request, fake)
    dispatch = [call for call in fake.calls if call[0] == "dispatch_workflow"]
    continuation = dispatch[0][3]
    assert continuation["crawl_run_id"] == "1001"
    assert continuation["issue_number"] == "42"
    assert continuation["continue_attempt"] == "1"

    # A clean runner downloads the same metadata artifact and restores the file.
    restored = lifecycle.validate_work_snapshot(
        json.loads(snapshot_path.read_text(encoding="utf-8")), request
    )
    all_done = [
        _entry(url, analyses={"original": _analysed_engine()}) for url in urls
    ]
    second = lifecycle.classify_scan(
        request,
        restored,
        all_done,
        attempt=1,
        max_attempts=5,
        report_valid=True,
        crawled_dir=tmp_path / "crawled",
    )
    assert second["outcome"] == "complete"
    assert second["counts"]["completed"] == 3


def test_publication_retry_merge_preserves_newer_manifest_and_other_engines(tmp_path):
    request = _request(crawler_version="original")
    snapshot = _work_snapshot(
        ["https://example.test/a.pdf", "https://example.test/b.pdf"],
        request,
        tmp_path,
    )
    current = [
        _entry(
            "https://example.test/a.pdf",
            analyses={
                "original": _pending_engine(),
                "bloom": _analysed_engine(),
            },
        ),
        _entry(
            "https://example.test/new-other-worker.pdf",
            analyses={"original": _analysed_engine()},
        ),
    ]
    current[0]["notes"] = "newer metadata from another worker"
    artifact = [
        _entry(
            "https://example.test/a.pdf",
            analyses={
                "original": _analysed_engine(),
                "bloom": _pending_engine(),
            },
        ),
        _entry(
            "https://example.test/b.pdf",
            analyses={"original": _analysed_engine()},
        ),
    ]
    for entry in current + artifact:
        entry["file_hash"] = "samehash-" + entry["url"]
        entry["md5"] = "same-md5"

    merged = lifecycle.merge_engine_results(current, artifact, snapshot, request)
    by_url = {entry["url"]: entry for entry in merged}
    assert set(by_url) == {
        "https://example.test/a.pdf",
        "https://example.test/b.pdf",
        "https://example.test/new-other-worker.pdf",
    }
    assert by_url["https://example.test/a.pdf"]["notes"] == "newer metadata from another worker"
    assert by_url["https://example.test/a.pdf"]["analyses"]["original"]["status"] == "analysed"
    assert by_url["https://example.test/a.pdf"]["analyses"]["bloom"]["status"] == "analysed"
    assert by_url["https://example.test/b.pdf"]["analyses"]["original"]["status"] == "analysed"


def test_publication_retry_refuses_to_attach_old_results_to_changed_content(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    current = [
        _entry("https://example.test/a.pdf", analyses={"original": _pending_engine()})
    ]
    current[0]["file_hash"] = "new-content"
    current[0]["md5"] = "new-md5"
    artifact = [
        _entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})
    ]
    artifact[0]["file_hash"] = "old-content"
    artifact[0]["md5"] = "old-md5"
    with pytest.raises(lifecycle.LifecycleError, match="content identity"):
        lifecycle.merge_engine_results(current, artifact, snapshot, request)


# ---------------------------------------------------------------------------
# Comment rendering and issue finalisation (mocked GitHub client)
# ---------------------------------------------------------------------------


class FakeGitHub:
    def __init__(self, comments=None, state="open"):
        self.issue = {"state": state}
        self.comments = list(comments or [])
        self.calls: List[tuple] = []
        self._next_comment_id = 1000
        self.dispatch_error = None

    def get_issue(self, issue_number):
        self.calls.append(("get_issue", issue_number))
        return dict(self.issue)

    def list_comments(self, issue_number):
        self.calls.append(("list_comments", issue_number))
        return [dict(comment) for comment in self.comments]

    def create_comment(self, issue_number, body):
        self._next_comment_id += 1
        comment = {
            "id": self._next_comment_id,
            "body": body,
            "user": {"login": "github-actions[bot]"},
        }
        self.comments.append(comment)
        self.calls.append(("create_comment", issue_number))
        return comment

    def update_comment(self, comment_id, body):
        for comment in self.comments:
            if int(comment["id"]) == int(comment_id):
                comment["body"] = body
                self.calls.append(("update_comment", comment_id))
                return comment
        raise AssertionError(f"unknown comment {comment_id}")

    def ensure_label(self, name):
        self.calls.append(("ensure_label", name))

    def remove_label(self, issue_number, name):
        self.calls.append(("remove_label", name))

    def add_labels(self, issue_number, labels):
        self.calls.append(("add_labels", tuple(labels)))

    def update_issue(self, issue_number, **fields):
        self.calls.append(("update_issue", fields))
        self.issue.update(fields)
        return self.issue

    def dispatch_workflow(self, workflow_id, ref, inputs):
        self.calls.append(("dispatch_workflow", workflow_id, ref, inputs))
        if self.dispatch_error:
            raise self.dispatch_error


def _generation_comments(issue_number=42, run_id="1001"):
    return [
        {
            "id": 1,
            "body": f"Crawl started\n{lifecycle.generation_marker(run_id)}",
            "user": {"login": "github-actions[bot]"},
        },
        {"id": 2, "body": "A human note", "user": {"login": "person"}},
    ]


def _decision_for(entries, request, snapshot, **kwargs):
    return lifecycle.classify_scan(
        request, snapshot, entries, report_valid=True, publication_ok=True, **kwargs
    )


def test_apply_complete_posts_once_labels_cleans_and_closes(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)
    fake = FakeGitHub(comments=_generation_comments())
    result = lifecycle.apply_decision(decision, request, fake, base_comment="report body")
    assert result == {"applied": True, "closed": True, "outcome": "complete"}
    assert sum(call[0] == "create_comment" for call in fake.calls) == 1
    assert ("add_labels", ("scan-complete",)) in fake.calls
    assert ("update_issue", {"state": "closed", "state_reason": "completed"}) in fake.calls
    assert any(body["body"].startswith(lifecycle.status_marker("issue-42-crawl-1001")) for body in fake.comments)
    assert "A human note" in [comment["body"] for comment in fake.comments]


def test_apply_complete_is_idempotent_across_retries(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)
    fake = FakeGitHub(comments=_generation_comments())
    lifecycle.apply_decision(decision, request, fake, base_comment="report body")
    fake.issue["state"] = "open"  # model a retry after close failed / state was reset
    fake.calls.clear()
    lifecycle.apply_decision(decision, request, fake, base_comment="report body updated")
    assert sum(call[0] == "create_comment" for call in fake.calls) == 0
    assert sum(call[0] == "update_comment" for call in fake.calls) == 1


def test_apply_skips_stale_worker_and_manual_closed_issue(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)

    stale = FakeGitHub(comments=_generation_comments(run_id="9999"))
    assert lifecycle.apply_decision(decision, request, stale)["reason"] == "stale_or_missing_generation"
    assert not any(call[0] in {"create_comment", "add_labels", "update_issue"} for call in stale.calls)

    closed = FakeGitHub(comments=_generation_comments(), state="closed")
    assert lifecycle.apply_decision(decision, request, closed)["reason"] == "issue_not_open"
    assert not any(call[0] in {"create_comment", "add_labels", "update_issue"} for call in closed.calls)


def test_apply_retry_dispatches_same_original_run_and_options(tmp_path):
    request = _request(
        crawler_version="bloom",
        run_verapdf=True,
        scan_language="fr",
        max_pages=321,
        max_pdfs=45,
    )
    entries = [_entry("https://example.test/a.pdf", analyses={"bloom": _pending_engine()})]
    _write_file(tmp_path, "a.pdf")
    snapshot = _snapshot(entries, request, tmp_path)
    decision = _decision_for(entries, request, snapshot, attempt=0, max_attempts=5)
    fake = FakeGitHub(comments=_generation_comments())
    lifecycle.apply_decision(decision, request, fake)
    dispatch = [call for call in fake.calls if call[0] == "dispatch_workflow"]
    assert len(dispatch) == 1
    _, workflow, ref, inputs = dispatch[0]
    assert workflow == "analyse.yml"
    assert ref == "main"
    assert inputs["crawl_run_id"] == "1001"
    assert inputs["crawler_version"] == "bloom"
    assert inputs["run_verapdf"] == "true"
    assert inputs["scan_language"] == "fr"
    assert inputs["max_pages"] == "321"
    assert inputs["max_pdfs"] == "45"
    assert inputs["continue_attempt"] == "1"
    assert ("add_labels", ("scan-partial",)) in fake.calls
    assert "update_issue" not in [call[0] for call in fake.calls]


def test_apply_dispatch_failure_does_not_claim_retry_was_scheduled(tmp_path):
    request = _request()
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _pending_engine()})]
    _write_file(tmp_path, "a.pdf")
    snapshot = _snapshot(entries, request, tmp_path)
    decision = _decision_for(entries, request, snapshot, attempt=0, max_attempts=5)
    fake = FakeGitHub(comments=_generation_comments())
    fake.dispatch_error = lifecycle.GitHubAPIError("dispatch unavailable", 503)
    lifecycle.apply_decision(decision, request, fake)
    assert decision["outcome"] == "incomplete"
    assert decision["reason"] == "retry_dispatch_failed"
    assert decision["should_dispatch"] is False
    assert ("add_labels", ("scan-partial",)) in fake.calls
    assert "could not be dispatched" in fake.comments[-1]["body"]


def test_apply_close_failure_leaves_issue_open_and_retry_is_idempotent(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)

    class FlakyCloseGitHub(FakeGitHub):
        def __init__(self, comments):
            super().__init__(comments=comments)
            self.close_attempts = 0

        def update_issue(self, issue_number, **fields):
            self.close_attempts += 1
            if self.close_attempts == 1:
                self.calls.append(("update_issue_failed", fields))
                raise lifecycle.GitHubAPIError("temporary close failure", 503)
            return super().update_issue(issue_number, **fields)

    fake = FlakyCloseGitHub(comments=_generation_comments())
    with pytest.raises(lifecycle.GitHubAPIError):
        lifecycle.apply_decision(decision, request, fake, base_comment="report body")
    assert fake.issue["state"] == "open"
    assert sum(call[0] == "create_comment" for call in fake.calls) == 1

    fake.calls.clear()
    result = lifecycle.apply_decision(decision, request, fake, base_comment="report body")
    assert result["closed"] is True
    assert sum(call[0] == "create_comment" for call in fake.calls) == 0
    assert sum(call[0] == "update_comment" for call in fake.calls) == 1


def test_apply_comment_failure_never_reaches_closure(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)

    class FailingCommentGitHub(FakeGitHub):
        def create_comment(self, issue_number, body):
            self.calls.append(("create_comment_failed", issue_number))
            raise lifecycle.GitHubAPIError("comment API unavailable", 503)

    fake = FailingCommentGitHub(comments=_generation_comments())
    with pytest.raises(lifecycle.GitHubAPIError):
        lifecycle.apply_decision(decision, request, fake, base_comment="report body")
    assert fake.issue["state"] == "open"
    assert not any(call[0] in {"add_labels", "update_issue"} for call in fake.calls)


def test_generation_and_status_markers_only_trust_the_actions_bot():
    comments = [
        {"body": lifecycle.generation_marker("1"), "user": {"login": "person"}},
        {"body": "old " + lifecycle.generation_marker("2"), "user": {"login": "github-actions[bot]"}},
        {"body": "new " + lifecycle.generation_marker("3"), "user": {"login": "github-actions[bot]"}},
    ]
    assert lifecycle.latest_generation_from_comments(comments) == "3"


def test_render_status_comment_contains_stable_marker_and_hides_invalid_report_links():
    decision = {
        "scan_id": "issue-42-crawl-1001",
        "outcome": "incomplete",
        "reason": "report_invalid",
        "message": "not complete",
    }
    body = lifecycle.render_status_comment(
        decision,
        base_comment="DO NOT SHOW BROKEN REPORT LINK",
        run_url="https://example.test/run",
    )
    assert lifecycle.status_marker("issue-42-crawl-1001") in body
    assert "not complete" in body
    assert "DO NOT SHOW BROKEN REPORT LINK" not in body
    assert "https://example.test/run" in body


def test_render_status_comment_hides_links_until_publication_succeeds():
    decision = {
        "scan_id": "issue-42-crawl-1001",
        "outcome": "publication_pending",
        "reason": "publication_pending",
        "message": "not published",
    }
    body = lifecycle.render_status_comment(
        decision, base_comment="UNPUBLISHED REPORT LINK"
    )
    assert "not published" in body
    assert "UNPUBLISHED REPORT LINK" not in body


def test_apply_decision_accepts_concise_coverage_status_body(tmp_path):
    request = _request()
    snapshot = _work_snapshot(["https://example.test/a.pdf"], request, tmp_path)
    entries = [_entry("https://example.test/a.pdf", analyses={"original": _analysed_engine()})]
    decision = _decision_for(entries, request, snapshot)
    fake = FakeGitHub(comments=_generation_comments())
    concise = (
        lifecycle.status_marker(decision["scan_id"])
        + "\n## Scan status: complete\n\nConcise body\n"
    )
    lifecycle.apply_decision(
        decision,
        request,
        fake,
        base_comment="HUGE LEGACY PDF TABLE",
        status_body=concise,
    )
    status = next(
        comment["body"]
        for comment in fake.comments
        if lifecycle.status_marker(decision["scan_id"]) in comment["body"]
    )
    assert status == concise
    assert "HUGE LEGACY PDF TABLE" not in status


def test_github_client_retries_transient_failures_with_backoff():
    responses = [(502, {"message": "bad gateway"}), (200, {"ok": True})]
    slept: List[float] = []

    def transport(method, url, payload):
        return responses.pop(0)

    client = lifecycle.GitHubClient(
        "token",
        "owner/repo",
        transport=transport,
        sleep=slept.append,
        max_attempts=3,
    )
    assert client.request("GET", "/example") == {"ok": True}
    assert slept == [1]


def test_github_client_retries_network_errors_with_backoff():
    calls = {"count": 0}
    slept: List[float] = []

    def transport(method, url, payload):
        calls["count"] += 1
        if calls["count"] == 1:
            raise lifecycle.GitHubAPIError("connection reset")
        return 200, {"ok": True}

    client = lifecycle.GitHubClient(
        "token",
        "owner/repo",
        transport=transport,
        sleep=slept.append,
        max_attempts=3,
    )
    assert client.request("GET", "/example") == {"ok": True}
    assert slept == [1]


def test_github_client_raises_after_bounded_transient_failures():
    slept: List[float] = []

    def transport(method, url, payload):
        return 503, {"message": "unavailable"}

    client = lifecycle.GitHubClient(
        "token",
        "owner/repo",
        transport=transport,
        sleep=slept.append,
        max_attempts=3,
    )
    with pytest.raises(lifecycle.GitHubAPIError) as exc:
        client.request("GET", "/example")
    assert exc.value.status == 503
    assert slept == [1, 2]


def _classify_errors(tmp_path, attempts, attempt, extra=()):
    error = _error_engine("too slow", error_kind="timeout")
    if attempts:
        error["attempts"] = attempts
    request = _request()
    entries = [
        _entry("https://example.test/slow.pdf", analyses={"original": error}), *extra
    ]
    snapshot = _snapshot(entries, request, tmp_path)
    return lifecycle.classify_scan(
        request, snapshot, entries, attempt=attempt, max_attempts=5, report_valid=True
    )


@pytest.mark.parametrize("attempts,attempt", [(1, 0), (1, 3), (None, 0)])
def test_failed_pdf_is_retried_once(tmp_path, attempts, attempt):
    decision = _classify_errors(tmp_path, attempts, attempt)
    assert decision["should_dispatch"] is True
    assert decision["counts"]["retryable_errors"] == 1


@pytest.mark.parametrize("attempts,attempt", [(2, 1), (2, 0), (None, 1)])
def test_pdf_that_failed_twice_does_not_restart_the_scan(tmp_path, attempts, attempt):
    decision = _classify_errors(tmp_path, attempts, attempt)
    assert decision["outcome"] == "incomplete"
    assert decision["should_dispatch"] is False
    assert decision["should_close"] is False
    assert decision["counts"]["exhausted_errors"] == 1
    assert "could not be checked" in decision["message"]
    assert "not accessibility failures" in decision["message"]


def test_failed_pdf_does_not_stop_the_remaining_work(tmp_path):
    waiting = _entry("https://example.test/next.pdf", analyses={"original": _pending_engine()})
    decision = _classify_errors(tmp_path, 2, 1, extra=[waiting])
    assert decision["should_dispatch"] is True


def test_unreadable_file_is_excluded_and_not_retried(tmp_path):
    entries = [
        _entry("https://example.test/good.pdf", analyses={"original": _analysed_engine()}),
        _entry("https://example.test/bad.pdf", analyses={
            "original": _error_engine("damaged", error_kind="unreadable_file")
        }),
    ]
    request = _request()
    snapshot = _work_snapshot([entry["url"] for entry in entries], request, tmp_path)
    decision = lifecycle.classify_scan(
        request, snapshot, entries, attempt=0, max_attempts=5, report_valid=True
    )
    assert (decision["outcome"], decision["reason"]) == ("incomplete", "terminal_exclusions")
    assert decision["should_dispatch"] is False
    assert decision["counts"]["completed"] == 1
    assert "could not be read" in decision["message"]
