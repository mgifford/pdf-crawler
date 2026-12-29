"""Behavioral tests for the scheduled actionable-scan dispatcher."""

# pylint: disable=redefined-outer-name,unused-argument,unused-variable

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import dispatch_scans  # noqa: E402
import scan_lifecycle as lifecycle  # noqa: E402
import scan_state  # noqa: E402


SITE = "example.test"


def _state(tmp_path: Path, *, issue_number: int = 42) -> Dict[str, Any]:
    request = lifecycle.validate_request(
        {
            "schema_version": 1,
            "crawl_run_id": "1001",
            "issue_number": issue_number,
            "crawl_url": "https://example.test/docs",
            "site": SITE,
            "max_pages": 500,
            "max_pdfs": 2,
            "run_verapdf": False,
            "crawler_version": "original",
            "scan_language": "en",
            "notes": "",
        }
    )
    snapshot = {
        "schema_version": 1,
        "scan_id": lifecycle.scan_id_for_request(request),
        "request_fingerprint": lifecycle.request_fingerprint(request),
        "engine": "original",
        "site": SITE,
        "generated_at": "2026-12-21T00:00:00+00:00",
        "discovery": {"pages_crawled": 2, "status": "pages_visited"},
        "items": [
            {
                "url": "https://example.test/a.pdf",
                "filename": "a.pdf",
                "file_hash": "a" * 64,
                "md5": "b" * 32,
                "crawled_at": "2026-12-21T00:00:00+00:00",
            }
        ],
    }
    return scan_state.create_scan_state(request, snapshot)


class FakeClient:
    def __init__(
        self,
        *,
        active_by_status: Dict[str, List[str]] | None = None,
        issues: Dict[int, Dict[str, Any]] | None = None,
        dispatch_error: Exception | None = None,
    ):
        self.active_by_status = active_by_status or {}
        self.issues = issues or {
            42: {"state": "open", "title": "SCAN: https://example.test", "labels": []}
        }
        self.dispatch_error = dispatch_error
        self.requests: List[Dict[str, Any]] = []

    def request(self, method: str, path: str, payload=None, **_kwargs):
        self.requests.append({"method": method, "path": path, "payload": payload})
        if "/actions/workflows/analyse.yml/runs" in path:
            status = "queued" if "status=queued" in path else "in_progress"
            return {
                "workflow_runs": [
                    {"display_title": title} for title in self.active_by_status.get(status, [])
                ]
            }
        raise AssertionError(f"unexpected API request: {method} {path}")

    def get_issue(self, issue_number: int):
        return json.loads(json.dumps(self.issues[issue_number]))

    def dispatch_workflow(self, workflow_id: str, ref: str, inputs: Dict[str, str]):
        self.requests.append(
            {
                "method": "dispatch",
                "workflow_id": workflow_id,
                "ref": ref,
                "inputs": dict(inputs),
            }
        )
        if self.dispatch_error:
            raise self.dispatch_error


def _write_state(state: Dict[str, Any], tmp_path: Path) -> Path:
    state_dir = tmp_path / "state"
    scan_state.save_state(state, state_dir)
    return state_dir


def _plan(tmp_path, state, client, **kwargs):
    return dispatch_scans.run_dispatch_plan(
        _write_state(state, tmp_path),
        client,
        repository="owner/repo",
        now="2026-12-21T00:00:00+00:00",
        **kwargs,
    )


def test_dispatcher_dry_run_plans_queued_scan_without_dispatching(tmp_path):
    state = _state(tmp_path)
    client = FakeClient()
    plan = _plan(tmp_path, state, client, dry_run=True)
    assert plan["dry_run"] is True
    assert plan["candidate_count"] == 1
    assert plan["dispatched"] == 0
    assert plan["entries"][0]["action"] == "would_dispatch"
    assert plan["entries"][0]["next_attempt"] == 0
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_dispatches_bounded_retry_with_original_crawl_inputs(tmp_path):
    state = _state(tmp_path)
    retry = scan_state.apply_lifecycle_decision(
        state,
        {
            "scan_id": state["scan_id"],
            "outcome": "retry_scheduled",
            "reason": "work_remaining",
            "attempt": 0,
            "publication_ok": True,
            "report_valid": True,
        },
        now="2026-12-21T00:00:00+00:00",
    )
    client = FakeClient()
    plan = _plan(tmp_path, retry, client, dry_run=False)
    dispatch = [request for request in client.requests if request["method"] == "dispatch"]
    assert plan["dispatched"] == 1
    assert len(dispatch) == 1
    assert dispatch[0]["workflow_id"] == "analyse.yml"
    assert dispatch[0]["inputs"]["crawl_run_id"] == "1001"
    assert dispatch[0]["inputs"]["issue_number"] == "42"
    assert dispatch[0]["inputs"]["continue_attempt"] == "1"
    assert dispatch[0]["inputs"]["crawler_version"] == "original"


@pytest.mark.parametrize(
    "expiry",
    [
        "2026-12-20T01:10:00+00:00",
        "2026-12-21T00:00:00+00:00",
        None,
        "not-a-timestamp",
    ],
    ids=["expired", "expires-now", "missing-expiry", "malformed-expiry"],
)
def test_dispatcher_retries_worker_with_inactive_lease(tmp_path, expiry):
    state = scan_state.acquire_lease(
        _state(tmp_path), "crashed-worker", 0, now="2026-12-20T00:00:00+00:00"
    )
    if expiry is None:
        state["lease"].pop("expires_at")
    else:
        state["lease"]["expires_at"] = expiry
    client = FakeClient()

    plan = _plan(tmp_path, state, client, dry_run=False)

    dispatches = [request for request in client.requests if request["method"] == "dispatch"]
    assert plan["dispatched"] == 1
    assert plan["entries"][0]["action"] == "dispatched"
    assert len(dispatches) == 1
    assert dispatches[0]["workflow_id"] == "analyse.yml"
    assert dispatches[0]["inputs"]["crawl_run_id"] == "1001"
    assert dispatches[0]["inputs"]["continue_attempt"] == "1"


def test_dispatcher_does_not_dispatch_worker_with_active_lease(tmp_path):
    state = scan_state.acquire_lease(
        _state(tmp_path), "active-worker", 0, now="2026-12-21T00:00:00+00:00"
    )
    client = FakeClient()

    plan = _plan(tmp_path, state, client, dry_run=False)

    assert plan["candidate_count"] == 0
    assert plan["dispatched"] == 0
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_rechecks_lease_after_listing_candidates(tmp_path, monkeypatch):
    state = _state(tmp_path)
    active = scan_state.acquire_lease(
        state, "new-worker", 0, now="2026-12-21T00:00:00+00:00"
    )
    monkeypatch.setattr(dispatch_scans, "load_state", lambda *_args: active)
    client = FakeClient()

    plan = _plan(tmp_path, state, client, dry_run=False)

    assert plan["entries"][0]["reason"] == "state_has_lease"
    assert plan["dispatched"] == 0
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_does_not_retry_expired_lease_with_active_analysis(tmp_path):
    state = scan_state.acquire_lease(
        _state(tmp_path), "crashed-worker", 0, now="2026-12-20T00:00:00+00:00"
    )
    client = FakeClient(active_by_status={"in_progress": ["Analyse crawl 1001"]})

    plan = _plan(tmp_path, state, client, dry_run=False)

    assert plan["entries"][0]["reason"] == "analysis_already_active"
    assert plan["dispatched"] == 0
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_skips_active_analysis_for_the_same_crawl(tmp_path):
    state = _state(tmp_path)
    client = FakeClient(
        active_by_status={"in_progress": ["Analyse crawl 1001"]},
    )
    plan = _plan(tmp_path, state, client, dry_run=False)
    assert plan["entries"][0]["action"] == "skip"
    assert plan["entries"][0]["reason"] == "analysis_already_active"
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_defers_for_an_unknown_active_analysis_run(tmp_path):
    state = _state(tmp_path)
    client = FakeClient(
        active_by_status={"queued": ["2 - Analyse PDFs for Accessibility"]},
    )
    plan = _plan(tmp_path, state, client, dry_run=False)
    assert plan["unknown_active_analysis_runs"] is True
    assert plan["entries"][0]["reason"] == "unknown_active_analysis_run"
    assert not any(request["method"] == "dispatch" for request in client.requests)


def test_dispatcher_respects_closed_cancelled_and_non_scan_issues(tmp_path):
    cases = [
        ({"state": "closed", "title": "SCAN: https://example.test", "labels": []}, "issue_not_open"),
        ({"state": "open", "title": "SCAN: https://example.test", "labels": [{"name": "scan-cancelled"}]}, "issue_has_terminal_or_publication_label"),
        ({"state": "open", "title": "Phase 1: development discussion", "labels": []}, "issue_not_a_scan_request"),
    ]
    for issue, reason in cases:
        state = _state(tmp_path)
        client = FakeClient(issues={42: issue})
        plan = _plan(tmp_path, state, client, dry_run=False)
        assert plan["entries"][0]["reason"] == reason
        assert plan["dispatched"] == 0


def test_dispatcher_honours_budget_and_retry_timing(tmp_path):
    state_a = _state(tmp_path, issue_number=42)
    state_b = _state(tmp_path, issue_number=43)
    # Put both states in the same directory for the budget test.
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    # Adjust crawl IDs so both have distinct identities.
    for state, crawl_id in ((state_a, "1001"), (state_b, "1002")):
        state["scan_id"] = f"issue-{state['issue_number']}-crawl-{crawl_id}"
        state["crawl_run_id"] = crawl_id
        state["request"]["crawl_run_id"] = crawl_id
        scan_state.save_state(state, state_dir)
    client = FakeClient(
        issues={
            42: {"state": "open", "title": "SCAN: https://example.test", "labels": []},
            43: {"state": "open", "title": "SCAN: https://example.test", "labels": []},
        }
    )
    plan = dispatch_scans.run_dispatch_plan(
        state_dir,
        client,
        repository="owner/repo",
        now="2026-12-21T00:00:00+00:00",
        max_dispatches=1,
        dry_run=False,
    )
    assert plan["dispatched"] == 1
    assert any(entry.get("reason") == "dispatcher_budget" for entry in plan["entries"])

    future = scan_state.apply_lifecycle_decision(
        state_a,
        {
            "scan_id": state_a["scan_id"],
            "outcome": "retry_scheduled",
            "reason": "work_remaining",
            "attempt": 0,
            "publication_ok": True,
            "report_valid": True,
        },
        now="2026-12-21T00:00:00+00:00",
    )
    state_a_future_dir = tmp_path / "state-future"
    state_a_future_dir.mkdir()
    future["next_retry_at"] = "2026-12-22T00:00:00+00:00"
    scan_state.save_state(future, state_a_future_dir)
    future_client = FakeClient(
        issues={42: {"state": "open", "title": "SCAN: https://example.test", "labels": []}}
    )
    future_plan = dispatch_scans.run_dispatch_plan(
        state_a_future_dir,
        future_client,
        repository="owner/repo",
        now="2026-12-21T00:00:00+00:00",
    )
    assert future_plan["entries"][0]["reason"] == "retry_not_due"


def test_dispatcher_does_not_dispatch_after_attempt_budget(tmp_path):
    state = _state(tmp_path)
    state["status"] = "retry_scheduled"
    state["attempt"] = lifecycle.MAX_CONTINUE_ATTEMPTS
    plan = _plan(tmp_path, state, FakeClient(), dry_run=False)
    assert plan["entries"][0]["reason"] == "attempt_budget_exhausted"
    assert plan["dispatched"] == 0


def test_dispatcher_records_dispatch_failures_without_crashing(tmp_path):
    state = _state(tmp_path)
    client = FakeClient(dispatch_error=lifecycle.GitHubAPIError("unavailable", 503))
    plan = _plan(tmp_path, state, client, dry_run=False)
    assert plan["dispatched"] == 0
    assert plan["entries"][0]["action"] == "dispatch_failed"
