#!/usr/bin/env python3
"""Deterministic two-worker cancellation/checkpoint recovery experiment.

This is a local, offline experiment for Phase 1.  It runs the durable-state
helpers against small fixtures, simulates a worker cancelled after a durable
partial checkpoint, verifies that an early takeover is fenced, then lets a
second worker take over after lease expiry with the remaining work only.

Run with::

    python scripts/scan_state_experiment.py

No GitHub API, network, or production scan is used.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List

try:
    from scan_lifecycle import request_fingerprint, scan_id_for_request, validate_request
    from scan_state import (
        LeaseConflict,
        acquire_lease,
        apply_lifecycle_decision,
        create_scan_state,
        plan_next_batch,
        read_checkpoints,
        save_state,
        state_path,
        sync_progress,
    )
except ImportError:  # pragma: no cover - package imports
    from scripts.scan_lifecycle import request_fingerprint, scan_id_for_request, validate_request
    from scripts.scan_state import (
        LeaseConflict,
        acquire_lease,
        apply_lifecycle_decision,
        create_scan_state,
        plan_next_batch,
        read_checkpoints,
        save_state,
        state_path,
        sync_progress,
    )


SCHEMA_VERSION = 1
SITE = "experiment.test"


def _request() -> Dict[str, Any]:
    return validate_request(
        {
            "schema_version": 1,
            "crawl_run_id": "9001",
            "issue_number": 901,
            "crawl_url": "https://experiment.test/",
            "site": SITE,
            "max_pages": 50,
            "max_pdfs": 1,
            "run_verapdf": False,
            "crawler_version": "original",
            "scan_language": "en",
            "notes": "offline cancellation experiment",
        }
    )


def _entries() -> List[Dict[str, Any]]:
    items = []
    for index in (1, 2):
        url = f"https://experiment.test/doc-{index}.pdf"
        items.append(
            {
                "url": url,
                "filename": f"doc-{index}.pdf",
                "file_hash": f"{index}" * 64,
                "md5": f"{index}" * 32,
                "crawled_at": "2026-12-21T00:00:00+00:00",
            }
        )
    return items


def _snapshot(request: Dict[str, Any], items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "scan_id": scan_id_for_request(request),
        "request_fingerprint": request_fingerprint(request),
        "engine": request["crawler_version"],
        "site": SITE,
        "generated_at": "2026-12-21T00:00:00+00:00",
        "discovery": {"pages_crawled": 2, "status": "pages_visited"},
        "items": items,
    }


def _manifest(items: List[Dict[str, Any]], completed: set[str]) -> List[Dict[str, Any]]:
    entries = []
    for item in items:
        status = "analysed" if item["url"] in completed else "pending"
        analysis = {"status": status, "report": None, "errors": [], "analysed_at": None}
        if status == "analysed":
            analysis["report"] = {"Accessible": True}
            analysis["analysed_at"] = "2026-12-21T00:01:00+00:00"
        entries.append(
            {
                "url": item["url"],
                "site": SITE,
                "filename": item["filename"],
                "file_hash": item["file_hash"],
                "md5": item["md5"],
                "status": status,
                "report": analysis["report"],
                "errors": [],
                "analyses": {"original": analysis},
            }
        )
    return entries


def run_experiment() -> Dict[str, Any]:
    request = _request()
    items = _entries()
    state = create_scan_state(request, _snapshot(request, items), now="2026-12-21T00:00:00+00:00")
    checks = {
        "checkpoint_started_queued": state["status"] == "queued",
        "first_worker_acquired": False,
        "early_takeover_blocked": False,
        "expired_takeover_succeeded": False,
        "old_worker_fenced": False,
        "remaining_batch_only": False,
        "no_duplicate_completion": False,
        "complete_after_publication": False,
        "cancelled_before_checkpoint_not_blocking": False,
    }
    with tempfile.TemporaryDirectory(prefix="scan-state-experiment-") as directory:
        state_dir = Path(directory)
        save_state(state, state_dir)
        started = acquire_lease(
            state,
            "worker-a",
            0,
            now="2026-12-21T00:00:00+00:00",
            ttl_minutes=10,
        )
        checks["first_worker_acquired"] = started["status"] == "in_progress"
        # Worker A completes one document, checkpoints, then is cancelled before
        # it can apply/commit a lifecycle outcome or release its lease.
        checkpoint = sync_progress(
            started,
            _manifest(items, {items[0]["url"]}),
            worker_run_id="worker-a",
            attempt=0,
            expected_revision=started["revision"],
            now="2026-12-21T00:02:00+00:00",
        )
        save_state(checkpoint, state_dir)
        state_after_checkpoint = state_path(state_dir, state["scan_id"]).stat().st_size
        checkpoint_records = len(read_checkpoints(state_dir, state["scan_id"]))

        try:
            acquire_lease(
                checkpoint,
                "worker-b",
                1,
                now="2026-12-21T00:05:00+00:00",
                ttl_minutes=10,
            )
        except LeaseConflict:
            checks["early_takeover_blocked"] = True

        # The first worker's temporary filesystem is gone.  A new worker reads
        # only the durable state file after the lease expires.
        resumed = acquire_lease(
            checkpoint,
            "worker-b",
            1,
            now="2026-12-21T00:11:00+00:00",
            ttl_minutes=10,
        )
        checks["expired_takeover_succeeded"] = (
            resumed["lease"]["worker_run_id"] == "worker-b"
        )
        try:
            sync_progress(
                resumed,
                _manifest(items, {items[0]["url"]}),
                worker_run_id="worker-a",
                attempt=0,
                now="2026-12-21T00:12:00+00:00",
            )
        except LeaseConflict:
            checks["old_worker_fenced"] = True

        next_batch = plan_next_batch(resumed, limit=1)
        checks["remaining_batch_only"] = (
            [item["url"] for item in next_batch] == [items[1]["url"]]
        )
        completed = sync_progress(
            resumed,
            _manifest(items, {item["url"] for item in items}),
            worker_run_id="worker-b",
            attempt=1,
            expected_revision=resumed["revision"],
            now="2026-12-21T00:13:00+00:00",
        )
        final = apply_lifecycle_decision(
            completed,
            {
                "scan_id": state["scan_id"],
                "outcome": "complete",
                "reason": "all_work_completed",
                "attempt": 1,
                "publication_ok": True,
                "report_valid": True,
            },
            now="2026-12-21T00:14:00+00:00",
        )
        save_state(final, state_dir)
        final_counts = final["work"]["counts"]
        checks["no_duplicate_completion"] = (
            final_counts["completed"] == 2
            and final_counts["pending"] == 0
            and not plan_next_batch(final)
        )
        checks["complete_after_publication"] = (
            final["status"] == "complete"
            and final["publication"] == {"status": "published", "report_id": state["scan_id"]}
        )
        state_after_complete = state_path(state_dir, state["scan_id"]).stat().st_size
        checkpoint_records_after = len(read_checkpoints(state_dir, state["scan_id"]))

        # A cancellation before any durable checkpoint leaves only a local,
        # uncommitted lease.  A fresh worker reading the saved queued state is
        # not blocked by it.
        local_only = acquire_lease(
            state, "worker-cancelled", 0, now="2026-12-21T00:00:00+00:00"
        )
        fresh = acquire_lease(
            state, "worker-fresh", 0, now="2026-12-21T00:00:01+00:00"
        )
        checks["cancelled_before_checkpoint_not_blocking"] = (
            local_only["lease"]["worker_run_id"] == "worker-cancelled"
            and fresh["lease"]["worker_run_id"] == "worker-fresh"
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": state["scan_id"],
        "passed": all(checks.values()),
        "checks": checks,
        "summary": {
            "revision": final["revision"],
            "counts": final["work"]["counts"],
            "checkpoint_records_after_start": checkpoint_records,
            "checkpoint_records": checkpoint_records_after,
            "state_bytes_after_checkpoint": state_after_checkpoint,
            "state_bytes_after_complete": state_after_complete,
            "next_batch_urls": [item["url"] for item in next_batch],
        },
    }


def main() -> int:
    result = run_experiment()
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
