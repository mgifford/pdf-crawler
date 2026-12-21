"""Behavioral tests for durable Phase 1 scan state and checkpoints."""

# pylint: disable=redefined-outer-name,unused-argument,unused-variable,protected-access

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import scan_lifecycle as lifecycle  # noqa: E402
import scan_state as state_module  # noqa: E402


SITE = "example.test"


def _request(**overrides: Any) -> Dict[str, Any]:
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
    return lifecycle.validate_request(raw)


def _entry(
    url: str,
    *,
    state: str = "pending",
    file_hash: str | None = None,
    md5: str | None = None,
    error_kind: str | None = None,
) -> Dict[str, Any]:
    analyses: Dict[str, Any] = {
        "original": {"status": state, "report": None, "errors": []}
    }
    if state == "analysed":
        analyses["original"]["report"] = {"Accessible": True}
    if state == "error":
        analyses["original"]["errors"] = ["failed"]
        if error_kind:
            analyses["original"]["error_kind"] = error_kind
    return {
        "url": url,
        "site": SITE,
        "filename": url.rsplit("/", 1)[-1],
        "md5": md5 or f"md5-{url}",
        "file_hash": file_hash or f"sha-{url}",
        "analyses": analyses,
    }


def _snapshot(entries: List[Dict[str, Any]], request: Dict[str, Any], tmp_path: Path):
    site_dir = tmp_path / "crawled" / SITE
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "_crawled_pages.json").write_text(
        json.dumps(["https://example.test/docs", "https://example.test/about"]),
        encoding="utf-8",
    )
    return lifecycle.build_work_snapshot(
        request,
        entries,
        crawled_dir=tmp_path / "crawled",
    )


def _make_state(tmp_path: Path, urls: List[str] | None = None, **request_overrides):
    request = _request(**request_overrides)
    urls = urls or [
        "https://example.test/a.pdf",
        "https://example.test/b.pdf",
        "https://example.test/c.pdf",
    ]
    entries = [
        _entry(url, state="pending", file_hash=f"sha-{url}", md5=f"md5-{url}")
        for url in urls
    ]
    snapshot = _snapshot(entries, request, tmp_path)
    state = state_module.create_scan_state(
        request, snapshot, now="2026-12-21T00:00:00+00:00"
    )
    return state, request, entries


# ---------------------------------------------------------------------------
# Creation and compatibility
# ---------------------------------------------------------------------------


def test_create_state_records_request_scope_profile_and_pending_work(tmp_path):
    state, request, _ = _make_state(tmp_path)
    assert state["schema_version"] == state_module.STATE_SCHEMA_VERSION
    assert state["scan_id"] == "issue-42-crawl-1001"
    assert state["status"] == "queued"
    assert state["work"]["total"] == 3
    assert state["work"]["counts"]["pending"] == 3
    assert state["limits"] == {"max_discovery_pages": 500, "batch_pdf_limit": 200}
    assert state["scope"] == {
        "seed_url": "https://example.test/docs",
        "site": SITE,
        "crawler": "original",
    }
    assert state["profile"]["engine"] == "original"
    assert state["profile"]["run_verapdf"] is False
    assert len(state["profile"]["rules_sha256"]) == 64
    assert len(state["profile"]["fingerprint"]) == 64
    assert state["request_fingerprint"] == lifecycle.request_fingerprint(request)
    for item in state["work"]["items"].values():
        assert item["document_id"].startswith("doc-")
        assert item["state"] == "pending"
        assert item["content"]["sha256"] == f"sha-{item['url']}"
    assert state_module.validate_state(state) == state


def test_document_ids_are_canonical_but_keep_query_identity():
    a = state_module.document_id_for_url("HTTPS://Example.Test/a.pdf#page=2")
    b = state_module.document_id_for_url("https://example.test/a.pdf")
    c = state_module.document_id_for_url("https://example.test/a.pdf?version=2")
    assert a == b
    assert a != c


def test_profile_and_cache_keys_do_not_claim_unknown_compatibility():
    original = state_module.profile_for_request(_request())
    bloom = state_module.profile_for_request(_request(crawler_version="bloom"))
    verapdf = state_module.profile_for_request(_request(run_verapdf=True))
    assert original["fingerprint"] != bloom["fingerprint"]
    assert original["fingerprint"] != verapdf["fingerprint"]

    sha_item = {"content": {"sha256": "a" * 64, "md5": "b" * 32}}
    md5_item = {"content": {"sha256": None, "md5": "b" * 32}}
    missing = {"content": {}}
    key = state_module.cache_key_for_document(sha_item, original)
    assert key is not None and key.startswith("sha256:")
    assert key != state_module.cache_key_for_document(sha_item, bloom)
    assert state_module.cache_key_for_document(md5_item, original).startswith("md5:")
    assert state_module.cache_key_for_document(missing, original) is None


# ---------------------------------------------------------------------------
# Leases, fencing, and progress
# ---------------------------------------------------------------------------


def test_lease_blocks_other_worker_and_wrong_attempt(tmp_path):
    state, _, _ = _make_state(tmp_path)
    now = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
    leased = state_module.acquire_lease(
        state, "workflow-run-1", 0, now=now, ttl_minutes=70
    )
    assert leased["status"] == "in_progress"
    assert leased["revision"] == 1
    assert leased["lease"]["worker_run_id"] == "workflow-run-1"
    assert leased["lease"]["revision"] == 1
    assert leased["lease"]["expires_at"] == "2026-12-21T01:10:00+00:00"

    with pytest.raises(state_module.LeaseConflict, match="leased by worker"):
        state_module.acquire_lease(leased, "workflow-run-2", 0, now=now)
    with pytest.raises(state_module.LeaseConflict, match="different worker"):
        state_module._require_active_lease(leased, "workflow-run-2", 0, now=now)
    with pytest.raises(state_module.LeaseConflict, match="different attempt"):
        state_module._require_active_lease(leased, "workflow-run-1", 1, now=now)


def test_expired_lease_can_be_taken_over_but_old_worker_is_fenced(tmp_path):
    state, _, _ = _make_state(tmp_path)
    start = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
    leased = state_module.acquire_lease(
        state, "worker-old", 0, now=start, ttl_minutes=5
    )
    after_expiry = start + timedelta(minutes=6)
    with pytest.raises(state_module.LeaseConflict, match="expired"):
        state_module._require_active_lease(
            leased, "worker-old", 0, now=after_expiry
        )
    taken = state_module.acquire_lease(
        leased, "worker-new", 1, now=after_expiry, ttl_minutes=5
    )
    assert taken["lease"]["worker_run_id"] == "worker-new"
    assert taken["revision"] == leased["revision"] + 1
    with pytest.raises(state_module.LeaseConflict):
        state_module._require_active_lease(
            taken, "worker-old", 0, now=after_expiry
        )


def test_sync_progress_updates_counts_and_per_file_retry_budget(tmp_path):
    state, _, entries = _make_state(tmp_path)
    leased = state_module.acquire_lease(state, "worker-1", 0)
    seen = [
        _entry(entries[0]["url"], state="analysed"),
        _entry(entries[1]["url"], state="error"),
        entries[2],
    ]
    synced = state_module.sync_progress(
        leased,
        seen,
        worker_run_id="worker-1",
        attempt=0,
        expected_revision=leased["revision"],
        now="2026-12-21T00:01:00+00:00",
    )
    counts = synced["work"]["counts"]
    assert counts["completed"] == 1
    assert counts["retryable_errors"] == 1
    assert counts["pending"] == 1
    states = {item["url"]: item["state"] for item in synced["work"]["items"].values()}
    assert states[entries[0]["url"]] == "completed"
    assert states[entries[1]["url"]] == "retryable_error"
    assert states[entries[2]["url"]] == "pending"

    re_synced = state_module.sync_progress(
        synced,
        seen,
        worker_run_id="worker-1",
        attempt=0,
        expected_revision=synced["revision"],
        now="2026-12-21T00:02:00+00:00",
    )
    error_item = next(
        item
        for item in re_synced["work"]["items"].values()
        if item["url"] == entries[1]["url"]
    )
    assert error_item["state"] == "terminal_error"
    assert error_item["attempts"] == state_module.MAX_DOCUMENT_ATTEMPTS
    assert re_synced["work"]["counts"]["terminal_errors"] == 1


def test_unsupported_or_oversized_inputs_are_excluded_not_retried(tmp_path):
    state, _, entries = _make_state(tmp_path)
    leased = state_module.acquire_lease(state, "worker-1", 0)
    seen = [
        _entry(entries[0]["url"], state="error", error_kind="unsupported_file_type"),
        _entry(entries[1]["url"], state="error", error_kind="oversized_file"),
        entries[2],
    ]
    synced = state_module.sync_progress(
        leased, seen, worker_run_id="worker-1", attempt=0
    )
    counts = synced["work"]["counts"]
    assert counts["excluded"] == 2
    assert counts["retryable_errors"] == 0
    assert counts["pending"] == 1
    assert state_module.plan_next_batch(synced)[0]["url"] == entries[2]["url"]


def test_changed_content_starts_a_new_observation_instead_of_reusing_old_result(tmp_path):
    state, _, entries = _make_state(tmp_path)
    leased = state_module.acquire_lease(state, "worker-1", 0)
    done = [entries[0], entries[1], entries[2]]
    done[0] = _entry(entries[0]["url"], state="analysed")
    synced = state_module.sync_progress(
        leased, done, worker_run_id="worker-1", attempt=0
    )
    old = next(
        item
        for item in synced["work"]["items"].values()
        if item["url"] == entries[0]["url"]
    )
    assert old["state"] == "completed"
    changed = _entry(entries[0]["url"], state="analysed", file_hash="new-sha")
    seen = [changed, entries[1], entries[2]]
    after = state_module.sync_progress(
        synced, seen, worker_run_id="worker-1", attempt=0
    )
    item = next(
        item
        for item in after["work"]["items"].values()
        if item["url"] == entries[0]["url"]
    )
    assert item["state"] == "pending"
    assert item["content"]["sha256"] == "new-sha"
    assert item["previous_content"]["sha256"] == entries[0]["file_hash"]
    assert item["content_changed_at"]
    assert "result" in item and item["result"] is None


def test_sync_fails_with_wrong_revision_or_without_active_lease(tmp_path):
    state, _, _ = _make_state(tmp_path)
    with pytest.raises(state_module.LeaseConflict, match="no active lease"):
        state_module.sync_progress(state, [], worker_run_id="worker-1", attempt=0)
    leased = state_module.acquire_lease(state, "worker-1", 0)
    with pytest.raises(state_module.LeaseConflict, match="expected revision"):
        state_module.sync_progress(
            leased,
            [],
            worker_run_id="worker-1",
            attempt=0,
            expected_revision=999,
        )


def test_plan_next_batch_bounds_work_and_never_duplicates_complete_items(tmp_path):
    state, _, entries = _make_state(tmp_path, urls=[
        "https://example.test/c.pdf",
        "https://example.test/a.pdf",
        "https://example.test/b.pdf",
    ])
    leased = state_module.acquire_lease(state, "worker-1", 0)
    done = [
        _entry(entries[0]["url"], state="analysed"),
        entries[1],
        entries[2],
    ]
    synced = state_module.sync_progress(
        leased, done, worker_run_id="worker-1", attempt=0
    )
    batch = state_module.plan_next_batch(synced, limit=1)
    assert len(batch) == 1
    assert batch[0]["url"] == "https://example.test/a.pdf"
    assert synced["work"]["counts"]["completed"] == 1
    assert synced["work"]["counts"]["pending"] == 2


# ---------------------------------------------------------------------------
# Lifecycle state, publication identity, persistence, recovery
# ---------------------------------------------------------------------------


def _decision(state: Dict[str, Any], **overrides: Any) -> Dict[str, Any]:
    decision = {
        "scan_id": state["scan_id"],
        "outcome": "complete",
        "reason": "all_work_completed",
        "attempt": 1,
        "publication_ok": True,
        "report_valid": True,
        "counts": state["work"]["counts"],
    }
    decision.update(overrides)
    return decision


def test_apply_decision_records_publication_identity_and_clears_lease(tmp_path):
    state, _, _ = _make_state(tmp_path)
    leased = state_module.acquire_lease(state, "worker-1", 1)
    done = state_module.apply_lifecycle_decision(
        leased, _decision(leased, attempt=1), now="2026-12-21T00:05:00+00:00"
    )
    assert done["status"] == "complete"
    assert done["terminal_reason"] == "all_work_completed"
    assert done["publication"] == {"status": "published", "report_id": done["scan_id"]}
    assert done["lease"] is None
    assert done["next_retry_at"] is None


def test_publication_pending_state_is_distinct_and_not_complete(tmp_path):
    state, _, _ = _make_state(tmp_path)
    pending = state_module.apply_lifecycle_decision(
        state,
        _decision(
            state,
            outcome="publication_pending",
            reason="publication_pending",
            publication_ok=False,
        ),
    )
    assert pending["status"] == "publication_pending"
    assert pending["terminal_reason"] is None
    assert pending["publication"]["status"] == "pending_retry"


def test_save_load_round_trip_and_backup_recovery(tmp_path):
    state, _, _ = _make_state(tmp_path)
    state = state_module.acquire_lease(state, "worker-1", 0)
    state_module.save_state(state, tmp_path / "state")
    old_revision = state["revision"]

    state = state_module.sync_progress(
        state, [], worker_run_id="worker-1", attempt=0
    )
    state_module.save_state(state, tmp_path / "state")
    assert state_module.load_state(tmp_path / "state", state["scan_id"])["status"] == "in_progress"

    path = state_module.state_path(tmp_path / "state", state["scan_id"])
    path.write_text("{not valid json", encoding="utf-8")
    recovered = state_module.load_state(tmp_path / "state", state["scan_id"])
    assert recovered["revision"] == old_revision
    assert state_module.validate_state(recovered)["scan_id"] == state["scan_id"]


def test_checkpoint_tail_is_ignored_and_can_be_repaired(tmp_path):
    state, _, _ = _make_state(tmp_path)
    state_dir = tmp_path / "state"
    state_module.save_state(state, state_dir)
    state = state_module.acquire_lease(state, "worker-1", 0)
    state_module.save_state(state, state_dir)
    path = state_module.checkpoint_path(state_dir, state["scan_id"])
    with path.open("ab") as handle:
        handle.write(b'{"schema_version": 1, "scan_id": "torn')
    records = state_module.read_checkpoints(state_dir, state["scan_id"])
    assert len(records) == 2
    assert records[-1]["revision"] == 1
    records = state_module.read_checkpoints(state_dir, state["scan_id"], repair=True)
    assert len(records) == 2
    assert not path.read_bytes().endswith(b"torn")
    # A corrupt line that is not the tail is not silently accepted.
    with path.open("ab") as handle:
        handle.write(b'not-json\n{"revision": 2}\n')
    with pytest.raises(state_module.StateError, match="non-tail"):
        state_module.read_checkpoints(state_dir, state["scan_id"])


def test_list_states_reports_remaining_work(tmp_path):
    state, _, _ = _make_state(tmp_path)
    state_dir = tmp_path / "state"
    state_module.save_state(state, state_dir)
    summaries = state_module.list_states(state_dir)
    assert len(summaries) == 1
    assert summaries[0]["scan_id"] == state["scan_id"]
    assert summaries[0]["remaining"] == 3


def test_actionable_dispatcher_skips_complete_leased_and_empty_scans(tmp_path):
    state_dir = tmp_path / "state"
    queued, _, _ = _make_state(tmp_path)
    state_module.save_state(queued, state_dir)
    candidates = state_module.actionable_states(state_dir)
    assert [candidate["scan_id"] for candidate in candidates] == [queued["scan_id"]]

    leased = state_module.acquire_lease(queued, "worker-1", 0)
    state_module.save_state(leased, state_dir)
    assert not state_module.actionable_states(state_dir)

    done = state_module.apply_lifecycle_decision(
        leased,
        _decision(leased),
    )
    state_module.save_state(done, state_dir)
    assert not state_module.actionable_states(state_dir)


def test_restore_scope_from_durable_state_after_artifact_expiry(tmp_path):
    state, request, _ = _make_state(tmp_path)
    state_dir = tmp_path / "state"
    state_module.save_state(state, state_dir)

    meta_dir = tmp_path / "scan-meta"
    rc = state_module.main(
        [
            "restore-artifacts",
            "--state-dir",
            str(state_dir),
            "--crawl-run-id",
            "1001",
            "--scan-meta-dir",
            str(meta_dir),
        ]
    )
    assert rc == 0
    restored_request = json.loads((meta_dir / "request.json").read_text(encoding="utf-8"))
    restored_work = json.loads((meta_dir / "work_items.json").read_text(encoding="utf-8"))
    assert restored_request == request
    assert lifecycle.validate_work_snapshot(restored_work, request)["scan_id"] == state["scan_id"]
    assert len(restored_work["items"]) == 3


def test_snapshot_from_state_preserves_original_work_inventory_and_hashes(tmp_path):
    state, request, entries = _make_state(tmp_path)
    snapshot = state_module.snapshot_from_state(state)
    assert snapshot["items"][0]["url"] == entries[0]["url"]
    assert snapshot["items"][0]["file_hash"] == entries[0]["file_hash"]
    assert snapshot["items"][0]["md5"] == entries[0]["md5"]
    assert snapshot["discovery"]["pages_crawled"] == 2
