#!/usr/bin/env python3
"""Durable, request-specific scan state for bounded PDF work.

The manifest remains the global document/result inventory and content-hash
cache.  A scan state is the queue of record for one crawl generation: it keeps
the frozen work list, per-document progress, lease/fencing information,
publication identity, and a compact checkpoint ledger.

State lives in Git under ``reports/scan-state/``.  GitHub Actions artifacts are
temporary inputs; a committed state file survives a clean runner and artifact
expiry.  Small JSON files keep writes and diffs bounded.  A previous revision
and an append-only checkpoint ledger allow a torn/corrupt JSON file to fail
closed or be recovered without inventing completion.
"""

# Pylint does not narrow the optional state returned by find_state... here.
# pylint: disable=unsubscriptable-object

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

try:
    from manifest import get_engine_analysis, load_manifest
    from scan_lifecycle import (
        TERMINAL_ERROR_KINDS,
        request_fingerprint,
        scan_id_for_request,
        validate_request,
        validate_work_snapshot,
    )
except ImportError:  # pragma: no cover - package imports
    from scripts.manifest import get_engine_analysis, load_manifest
    from scripts.scan_lifecycle import (
        TERMINAL_ERROR_KINDS,
        request_fingerprint,
        scan_id_for_request,
        validate_request,
        validate_work_snapshot,
    )


STATE_SCHEMA_VERSION = 1
DEFAULT_STATE_DIR = Path("reports/scan-state")
DEFAULT_LEASE_MINUTES = 70
# A file that keeps failing stops consuming whole scan retry budgets.
MAX_DOCUMENT_ATTEMPTS = 2

ITEM_STATES = (
    "pending",
    "running",
    "completed",
    "retryable_error",
    "terminal_error",
    "excluded",
    "reused",
)
COUNT_KEYS = (
    "total",
    "pending",
    "running",
    "completed",
    "retryable_errors",
    "terminal_errors",
    "excluded",
    "reused",
    "missing_from_manifest",
)
_STATUS_TO_COUNT = {
    "pending": "pending",
    "running": "running",
    "completed": "completed",
    "retryable_error": "retryable_errors",
    "terminal_error": "terminal_errors",
    "excluded": "excluded",
    "reused": "reused",
}
TERMINAL_STATUSES = {"complete", "incomplete", "failed", "cancelled"}
SAFE_SCAN_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class StateError(ValueError):
    """The scan state is invalid or cannot be used safely."""


class LeaseConflict(StateError):
    """A worker no longer owns the current revision/attempt lease."""


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------


def _now_datetime(now: Optional[datetime | str] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(now))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def state_path(state_dir: str | Path, scan_id: str) -> Path:
    if not isinstance(scan_id, str) or not SAFE_SCAN_ID.fullmatch(scan_id):
        raise StateError(f"unsafe scan_id for a state path: {scan_id!r}")
    return Path(state_dir) / f"{scan_id}.json"


def checkpoint_path(state_dir: str | Path, scan_id: str) -> Path:
    if not isinstance(scan_id, str) or not SAFE_SCAN_ID.fullmatch(scan_id):
        raise StateError(f"unsafe scan_id for a checkpoint path: {scan_id!r}")
    return Path(state_dir) / f"{scan_id}.checkpoints.jsonl"


def canonical_document_url(url: str) -> str:
    """Return a stable URL key: no fragment, lower-case scheme/host."""
    parsed = urlsplit(url)
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def document_id_for_url(url: str) -> str:
    digest = hashlib.sha256(canonical_document_url(url).encode("utf-8")).hexdigest()
    return f"doc-{digest[:24]}"


def profile_for_analysis(
    crawler_version: str, run_verapdf: bool
) -> Dict[str, Any]:
    """Return the checker/profile fingerprint used for cache compatibility."""
    rules = hashlib.sha256()
    base = Path(__file__).parent
    paths = [base / "pdf_analyser.py"]
    checks_dir = base / "pdf_checks"
    if checks_dir.is_dir():
        paths.extend(sorted(checks_dir.glob("*.py")))
    for path in sorted(set(paths)):
        rules.update(path.name.encode("utf-8"))
        rules.update(path.read_bytes())
    profile = {
        "engine": crawler_version,
        "run_verapdf": bool(run_verapdf),
        "rules_sha256": rules.hexdigest(),
    }
    profile["fingerprint"] = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return profile


def profile_for_request(request: Dict[str, Any]) -> Dict[str, Any]:
    return profile_for_analysis(
        str(request["crawler_version"]), bool(request["run_verapdf"])
    )


def cache_key_for_document(item: Dict[str, Any], profile: Dict[str, Any]) -> Optional[str]:
    """Return a content+profile cache key, or None when provenance is missing.

    SHA-256 is preferred.  A legacy MD5-only item remains readable, but its key
    is explicitly labelled so it cannot silently masquerade as SHA-256 data.
    """
    content = item.get("content") if isinstance(item.get("content"), dict) else {}
    if content.get("sha256"):
        content_key = f"sha256:{content['sha256']}"
    elif content.get("md5"):
        content_key = f"md5:{content['md5']}"
    else:
        return None
    fingerprint = profile.get("fingerprint") if isinstance(profile, dict) else None
    if not fingerprint:
        return None
    return f"{content_key}|profile:{fingerprint}"


# ---------------------------------------------------------------------------
# State creation / validation
# ---------------------------------------------------------------------------


def _count_items(items: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    counts = {key: 0 for key in COUNT_KEYS}
    counts["total"] = len(items)
    for item in items.values():
        status = item.get("state", "pending")
        key = _STATUS_TO_COUNT.get(status)
        if key:
            counts[key] += 1
        if item.get("missing_from_manifest"):
            counts["missing_from_manifest"] += 1
    return counts


def create_scan_state(
    request: Dict[str, Any],
    work_snapshot: Dict[str, Any],
    *,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    request = validate_request(request)
    work_snapshot = validate_work_snapshot(work_snapshot, request)
    now_dt = _now_datetime(now)
    timestamp = _iso(now_dt)
    profile = profile_for_request(request)
    items: Dict[str, Dict[str, Any]] = {}
    for source_item in work_snapshot["items"]:
        document_id = document_id_for_url(source_item["url"])
        if document_id in items:
            raise StateError(f"duplicate document identity: {source_item['url']}")
        items[document_id] = {
            "document_id": document_id,
            "url": source_item["url"],
            "filename": source_item["filename"],
            "crawled_at": source_item.get("crawled_at"),
            "content": {
                "sha256": source_item.get("file_hash"),
                "md5": source_item.get("md5"),
            },
            "state": "pending",
            "attempts": 0,
            "last_error_kind": None,
            "result": None,
            "updated_at": None,
            "missing_from_manifest": False,
        }
    discovery = copy.deepcopy(work_snapshot.get("discovery") or {})
    discovery.setdefault("pages_crawled", None)
    discovery.setdefault("status", "unknown")
    discovery["finished"] = True
    discovery.setdefault("coverage_limitations", [])
    if discovery.get("pages_crawled") is None:
        discovery["coverage_limitations"].append("page_count_unknown")
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "scan_id": scan_id_for_request(request),
        "issue_number": request.get("issue_number"),
        "crawl_run_id": request["crawl_run_id"],
        "request": request,
        "request_fingerprint": request_fingerprint(request),
        "scope": {
            "seed_url": request["crawl_url"],
            "site": request["site"],
            "crawler": request["crawler_version"],
        },
        "limits": {
            "max_discovery_pages": request["max_pages"],
            "batch_pdf_limit": request["max_pdfs"],
        },
        "profile": profile,
        "status": "queued",
        "revision": 0,
        "attempt": 0,
        "next_retry_at": None,
        "lease": None,
        "discovery": discovery,
        "work": {
            "total": len(items),
            "counts": _count_items(items),
            "items": items,
        },
        "publication": {"status": "pending", "report_id": None},
        "terminal_reason": None,
        "last_reason": None,
        "created_at": timestamp,
        "updated_at": timestamp,
    }


def validate_state(state: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(state, dict):
        raise StateError("scan state must be a JSON object")
    if state.get("schema_version") != STATE_SCHEMA_VERSION:
        raise StateError("unsupported scan-state schema_version")
    if not isinstance(state.get("scan_id"), str) or not SAFE_SCAN_ID.fullmatch(state["scan_id"]):
        raise StateError("scan state has an unsafe scan_id")
    request = state.get("request")
    if not isinstance(request, dict):
        raise StateError("scan state request is missing")
    if scan_id_for_request(validate_request(request)) != state["scan_id"]:
        raise StateError("scan state scan_id does not match its request")
    work = state.get("work")
    if not isinstance(work, dict) or not isinstance(work.get("items"), dict):
        raise StateError("scan state work.items is missing")
    counts = _count_items(work["items"])
    if work.get("counts") != counts:
        raise StateError("scan state work counts do not match its items")
    if work.get("total") != counts["total"]:
        raise StateError("scan state work.total does not match its items")
    if not isinstance(state.get("revision"), int) or state["revision"] < 0:
        raise StateError("scan state revision is invalid")
    lease = state.get("lease")
    if lease is not None and not isinstance(lease, dict):
        raise StateError("scan state lease is invalid")
    return state


def load_state(
    state_dir: str | Path,
    scan_id: str,
    *,
    allow_backup: bool = True,
) -> Dict[str, Any]:
    path = state_path(state_dir, scan_id)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return validate_state(value)
    except (OSError, ValueError) as exc:
        backup = path.with_suffix(path.suffix + ".bak")
        if allow_backup and backup.exists():
            try:
                return validate_state(json.loads(backup.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        raise StateError(f"could not load scan state {scan_id}: {exc}") from exc


def append_checkpoint(state_dir: str | Path, state: Dict[str, Any]) -> Dict[str, Any]:
    record = {
        "schema_version": STATE_SCHEMA_VERSION,
        "scan_id": state["scan_id"],
        "revision": state["revision"],
        "attempt": state["attempt"],
        "status": state["status"],
        "counts": copy.deepcopy(state["work"]["counts"]),
        "recorded_at": state.get("updated_at"),
    }
    path = checkpoint_path(state_dir, state["scan_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record


def read_checkpoints(
    state_dir: str | Path, scan_id: str, *, repair: bool = False
) -> List[Dict[str, Any]]:
    """Read the ledger; ignore (and optionally truncate) a torn trailing line."""
    path = checkpoint_path(state_dir, scan_id)
    if not path.exists():
        return []
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    records: List[Dict[str, Any]] = []
    consumed = 0
    for index, line in enumerate(lines):
        if not line.strip():
            consumed += len(line)
            continue
        try:
            value = json.loads(line.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("checkpoint record is not an object")
        except (UnicodeDecodeError, ValueError) as exc:
            tail = b"".join(lines[index + 1 :]).strip()
            if tail:
                raise StateError("checkpoint ledger has a corrupt non-tail line") from exc
            break
        records.append(value)
        consumed += len(line)
    if repair and consumed != len(raw):
        path.write_bytes(raw[:consumed])
    return records


def save_state(
    state: Dict[str, Any],
    state_dir: str | Path = DEFAULT_STATE_DIR,
    *,
    checkpoint: bool = True,
) -> Path:
    validate_state(state)
    path = state_path(state_dir, state["scan_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the last valid revision for recovery from an interrupted/torn write.
    if path.exists():
        try:
            validate_state(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        else:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    _atomic_write(path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    if checkpoint:
        append_checkpoint(state_dir, state)
    return path


# ---------------------------------------------------------------------------
# Leases and progress
# ---------------------------------------------------------------------------


def _lease_is_active(lease: Optional[Dict[str, Any]], now_dt: datetime) -> bool:
    if not isinstance(lease, dict) or not lease.get("expires_at"):
        return False
    try:
        return _now_datetime(lease["expires_at"]) > now_dt
    except ValueError:
        return False


def acquire_lease(
    state: Dict[str, Any],
    worker_run_id: Any,
    attempt: Any,
    *,
    now: Optional[datetime | str] = None,
    ttl_minutes: int = DEFAULT_LEASE_MINUTES,
) -> Dict[str, Any]:
    validate_state(state)
    if state.get("status") in TERMINAL_STATUSES or state.get("status") == "publication_pending":
        raise StateError(
            f"scan {state['scan_id']} is {state.get('status')}; it cannot acquire a new lease"
        )
    now_dt = _now_datetime(now)
    worker = str(worker_run_id).strip()
    if not worker:
        raise StateError("worker_run_id is required for a lease")
    attempt_num = int(attempt)
    if attempt_num < 0:
        raise StateError("attempt must be non-negative")
    lease = state.get("lease")
    if _lease_is_active(lease, now_dt) and not (
        lease and str(lease.get("worker_run_id")) == worker and int(lease.get("attempt", -1)) == attempt_num
    ):
        raise LeaseConflict(
            f"scan {state['scan_id']} is leased by worker "
            f"{lease.get('worker_run_id')} attempt {lease.get('attempt')}"
        )
    new_state = copy.deepcopy(state)
    new_state["revision"] = int(new_state.get("revision", 0)) + 1
    expires = now_dt + timedelta(minutes=ttl_minutes)
    new_state["lease"] = {
        "worker_run_id": worker,
        "attempt": attempt_num,
        "revision": new_state["revision"],
        "acquired_at": _iso(now_dt),
        "expires_at": _iso(expires),
    }
    new_state["status"] = "in_progress"
    new_state["attempt"] = attempt_num
    new_state["updated_at"] = _iso(now_dt)
    return validate_state(new_state)


def _require_active_lease(
    state: Dict[str, Any],
    worker_run_id: Any,
    attempt: Any,
    *,
    now: Optional[datetime | str] = None,
) -> None:
    now_dt = _now_datetime(now)
    lease = state.get("lease")
    if not isinstance(lease, dict):
        raise LeaseConflict("scan has no active lease")
    if str(lease.get("worker_run_id")) != str(worker_run_id):
        raise LeaseConflict("lease belongs to a different worker")
    if int(lease.get("attempt", -1)) != int(attempt):
        raise LeaseConflict("lease belongs to a different attempt")
    if int(lease.get("revision", -1)) != int(state.get("revision", -2)):
        raise LeaseConflict("lease revision is stale")
    if not _lease_is_active(lease, now_dt):
        raise LeaseConflict("lease has expired")


def _bump(state: Dict[str, Any], now_dt: datetime) -> None:
    state["revision"] = int(state.get("revision", 0)) + 1
    if isinstance(state.get("lease"), dict):
        state["lease"]["revision"] = state["revision"]
    state["updated_at"] = _iso(now_dt)


def _same_content(
    previous: Dict[str, Any], current: Dict[str, Any]
) -> bool:
    for key in ("sha256", "md5"):
        before = previous.get(key)
        after = current.get(key)
        if before and after and before != after:
            return False
    return True


def sync_progress(
    state: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    *,
    worker_run_id: Any,
    attempt: Any,
    expected_revision: Optional[int] = None,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Apply manifest results to this scan's per-document work state.

    The lease prevents a restarted/older worker from mutating a newer attempt.
    A changed content hash starts a new observation instead of reusing the old
    result for different bytes.
    """
    validate_state(state)
    now_dt = _now_datetime(now)
    _require_active_lease(state, worker_run_id, attempt, now=now_dt)
    if expected_revision is not None and int(expected_revision) != int(state["revision"]):
        raise LeaseConflict("expected revision does not match scan state")

    engine = state["profile"]["engine"]
    site = state["scope"]["site"]
    by_key: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("site") == site and isinstance(entry.get("url"), str):
            by_key.setdefault((site, entry["url"]), []).append(entry)

    timestamp = _iso(now_dt)
    for item in state["work"]["items"].values():
        candidates = by_key.get((site, item["url"]), [])
        if not candidates:
            item["missing_from_manifest"] = True
            continue
        entry = candidates[0]
        item["missing_from_manifest"] = False
        new_content = {
            "sha256": entry.get("file_hash"),
            "md5": entry.get("md5"),
        }
        old_content = item.get("content") or {}
        if not _same_content(old_content, new_content):
            item["previous_content"] = {
                **old_content,
                "replaced_at": timestamp,
            }
            item["content"] = new_content
            item["state"] = "pending"
            item["attempts"] = 0
            item["last_error_kind"] = None
            item["result"] = None
            item["content_changed_at"] = timestamp
            continue
        if (not old_content.get("sha256") and new_content.get("sha256")) or (
            not old_content.get("md5") and new_content.get("md5")
        ):
            item["content"] = new_content

        analysis = get_engine_analysis(entry, engine)
        status = analysis.get("status")
        previous_state = item.get("state", "pending")
        if status == "analysed":
            reused_from = analysis.get("reused_from")
            reused = isinstance(reused_from, dict)
            if previous_state not in {"completed", "reused"}:
                item["attempts"] = int(item.get("attempts", 0)) + 1
            item["state"] = "reused" if reused else "completed"
            item["last_error_kind"] = None
            item["result"] = {
                "status": "analysed",
                "profile_fingerprint": state["profile"]["fingerprint"],
                "analysed_at": analysis.get("analysed_at"),
                "cache_key": cache_key_for_document(item, state["profile"]),
                "reused_from": reused_from if reused else None,
            }
        elif status == "error":
            kind = analysis.get("error_kind")
            item["attempts"] = int(item.get("attempts", 0)) + 1
            item["last_error_kind"] = kind
            item["result"] = None
            if kind in TERMINAL_ERROR_KINDS:
                item["state"] = "excluded"
            elif item["attempts"] >= MAX_DOCUMENT_ATTEMPTS:
                item["state"] = "terminal_error"
            else:
                item["state"] = "retryable_error"
        elif previous_state in {"running", "retryable_error"}:
            item["state"] = "pending"
        item["updated_at"] = timestamp

    state["work"]["counts"] = _count_items(state["work"]["items"])
    _bump(state, now_dt)
    return validate_state(state)


def record_content_observations(
    state: Dict[str, Any],
    observations: Sequence[Dict[str, Any]],
    *,
    worker_run_id: Any,
    attempt: Any,
    expected_revision: Optional[int] = None,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Record changed bytes seen during targeted refetch without reusing them.

    The previous content stays the basis of the pending work item; the new
    observation is stored explicitly for a fresh crawl to adopt.  No download
    is substituted into the old result.
    """
    validate_state(state)
    now_dt = _now_datetime(now)
    _require_active_lease(state, worker_run_id, attempt, now=now_dt)
    if expected_revision is not None and int(expected_revision) != int(state["revision"]):
        raise LeaseConflict("expected revision does not match scan state")
    by_url = {item["url"]: item for item in state["work"]["items"].values()}
    changed = False
    timestamp = _iso(now_dt)
    for observation in observations:
        item = by_url.get(observation.get("url"))
        if item is None:
            continue
        content = item.get("content") or {}
        if (
            content.get("sha256") == observation.get("sha256")
            and content.get("md5") == observation.get("md5")
        ):
            continue
        observations_list = item.setdefault("content_observations", [])
        observations_list.append(
            {
                "url": observation.get("url"),
                "sha256": observation.get("sha256"),
                "md5": observation.get("md5"),
                "observed_at": observation.get("observed_at") or timestamp,
            }
        )
        # Keep only recent evidence in the per-document state.
        item["content_observations"] = observations_list[-5:]
        changed = True
    if changed:
        _bump(state, now_dt)
    return validate_state(state)


def apply_lifecycle_decision(
    state: Dict[str, Any],
    decision: Dict[str, Any],
    *,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Move the durable state to the shared Phase 0 lifecycle outcome."""
    validate_state(state)
    if decision.get("scan_id") != state["scan_id"]:
        raise StateError("decision scan_id does not match scan state")
    outcome = decision.get("outcome")
    if outcome not in {
        "complete",
        "retry_scheduled",
        "incomplete",
        "publication_pending",
        "failed",
        "cancelled",
    }:
        raise StateError(f"unsupported lifecycle outcome: {outcome!r}")
    now_dt = _now_datetime(now)
    state["status"] = outcome
    state["attempt"] = int(decision.get("attempt", state.get("attempt", 0)))
    state["last_reason"] = decision.get("reason")
    state["terminal_reason"] = (
        decision.get("reason") if outcome in TERMINAL_STATUSES else None
    )
    state["next_retry_at"] = _iso(now_dt) if outcome == "retry_scheduled" else None
    if decision.get("publication_ok") and decision.get("report_valid"):
        state["publication"] = {"status": "published", "report_id": state["scan_id"]}
    elif outcome == "publication_pending":
        state["publication"] = {
            "status": "pending_retry",
            "report_id": state["scan_id"],
            "reason": decision.get("reason"),
        }
    state["work"]["counts"] = _count_items(state["work"]["items"])
    state["lease"] = None
    _bump(state, now_dt)
    return validate_state(state)


def plan_next_batch(
    state: Dict[str, Any], limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Return eligible remaining work for the next bounded worker."""
    validate_state(state)
    if limit is None:
        limit = int(state["limits"].get("batch_pdf_limit") or 200)
    limit = max(0, int(limit))
    items = sorted(state["work"]["items"].values(), key=lambda item: item.get("url", ""))
    eligible = [
        copy.deepcopy(item)
        for item in items
        if item.get("state") in {"pending", "retryable_error"}
    ]
    return eligible[:limit]


def state_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    validate_state(state)
    return {
        "scan_id": state["scan_id"],
        "status": state["status"],
        "revision": state["revision"],
        "attempt": state["attempt"],
        "counts": state["work"]["counts"],
        "lease": state.get("lease"),
        "publication": state.get("publication"),
        "remaining": len(plan_next_batch(state, limit=state["work"]["total"])),
    }


def list_states(state_dir: str | Path = DEFAULT_STATE_DIR) -> List[Dict[str, Any]]:
    directory = Path(state_dir)
    if not directory.is_dir():
        return []
    summaries: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            summaries.append(state_summary(load_state(directory, path.stem)))
        except (StateError, ValueError):
            continue
    return summaries


def actionable_states(
    state_dir: str | Path = DEFAULT_STATE_DIR,
    *,
    now: Optional[datetime | str] = None,
) -> List[Dict[str, Any]]:
    """Return read-only dispatch candidates: queued/retryable with remaining work."""
    now_dt = _now_datetime(now)
    directory = Path(state_dir)
    candidates: List[Dict[str, Any]] = []
    if not directory.is_dir():
        return candidates
    for path in sorted(directory.glob("*.json")):
        try:
            state = load_state(directory, path.stem)
        except StateError:
            continue
        if state.get("status") not in {"queued", "retry_scheduled", "in_progress"}:
            continue
        if _lease_is_active(state.get("lease"), now_dt):
            continue
        batch = plan_next_batch(state, limit=1)
        if not batch:
            continue
        candidates.append(
            {
                "scan_id": state["scan_id"],
                "issue_number": state.get("issue_number"),
                "status": state["status"],
                "attempt": state["attempt"],
                "next_retry_at": state.get("next_retry_at"),
                "batch_limit": state["limits"].get("batch_pdf_limit"),
                "first_work_url": batch[0]["url"],
            }
        )
    return candidates


def snapshot_from_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Reconstruct the frozen Phase 0 work snapshot from durable state."""
    validate_state(state)
    return {
        "schema_version": 1,
        "scan_id": state["scan_id"],
        "request_fingerprint": state["request_fingerprint"],
        "engine": state["profile"]["engine"],
        "site": state["scope"]["site"],
        "generated_at": state["created_at"],
        "discovery": copy.deepcopy(state["discovery"]),
        "items": [
            {
                "url": item["url"],
                "filename": item["filename"],
                "md5": (item.get("content") or {}).get("md5"),
                "file_hash": (item.get("content") or {}).get("sha256"),
                "crawled_at": item.get("crawled_at"),
            }
            for item in state["work"]["items"].values()
        ],
    }


def find_state_by_crawl_run_id(
    state_dir: str | Path, crawl_run_id: Any
) -> Optional[Dict[str, Any]]:
    directory = Path(state_dir)
    if not directory.is_dir():
        return None
    matches: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            state = load_state(directory, path.stem)
        except StateError:
            continue
        if str(state.get("crawl_run_id")) == str(crawl_run_id):
            matches.append(state)
    if len(matches) > 1:
        raise StateError(
            f"multiple durable states claim crawl_run_id {crawl_run_id}"
        )
    return matches[0] if matches else None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: str | Path, value: Any) -> None:
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _github_outputs(path: Optional[str], values: Dict[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            if value is None:
                continue
            text = str(value)
            if "\n" not in text and "\r" not in text:
                handle.write(f"{key}={text}\n")


def _create_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    request = validate_request(_read_json(args.request))
    snapshot = validate_work_snapshot(_read_json(args.work), request)
    return create_scan_state(request, snapshot, now=args.now or None)


def create_command(args: argparse.Namespace) -> int:
    state = _create_from_args(args)
    path = state_path(args.state_dir, state["scan_id"])
    if path.exists() and args.if_exists == "keep":
        existing = load_state(args.state_dir, state["scan_id"])
        print(f"Kept existing scan state {existing['scan_id']} revision {existing['revision']}")
        _github_outputs(args.github_output, {"scan_id": existing["scan_id"], "revision": existing["revision"]})
        return 0
    save_state(state, args.state_dir)
    print(f"Created scan state {state['scan_id']} with {state['work']['total']} work item(s)")
    _github_outputs(args.github_output, {"scan_id": state["scan_id"], "revision": state["revision"]})
    return 0


def acquire_command(args: argparse.Namespace) -> int:
    path = state_path(args.state_dir, args.scan_id) if args.scan_id else None
    if path and path.exists():
        state = load_state(args.state_dir, args.scan_id)
    else:
        state = _create_from_args(args)
        if args.scan_id and state["scan_id"] != args.scan_id:
            raise StateError("scan_id does not match the request")
    state = acquire_lease(
        state,
        args.worker_run_id,
        args.attempt,
        ttl_minutes=int(args.ttl_minutes),
    )
    save_state(state, args.state_dir)
    print(
        f"Acquired lease for {state['scan_id']} attempt {state['attempt']} "
        f"revision {state['revision']}"
    )
    _github_outputs(
        args.github_output,
        {
            "scan_id": state["scan_id"],
            "revision": state["revision"],
            "attempt": state["attempt"],
            "lease_expires_at": state["lease"]["expires_at"],
        },
    )
    return 0


def sync_command(args: argparse.Namespace) -> int:
    state = load_state(args.state_dir, args.scan_id)
    entries = load_manifest(args.manifest)
    state = sync_progress(
        state,
        entries,
        worker_run_id=args.worker_run_id,
        attempt=args.attempt,
        expected_revision=args.expected_revision,
    )
    save_state(state, args.state_dir)
    print(
        f"Synced {state['scan_id']} revision {state['revision']}: "
        f"{json.dumps(state['work']['counts'], sort_keys=True)}"
    )
    _github_outputs(args.github_output, {"revision": state["revision"]})
    return 0


def observe_command(args: argparse.Namespace) -> int:
    """Record changed content that a separate analysis job saw while refetching."""
    state = load_state(args.state_dir, args.scan_id)
    observations = _read_json(args.observations)["observations"]
    if observations:
        state = record_content_observations(
            state,
            observations,
            worker_run_id=args.worker_run_id,
            attempt=args.attempt,
            expected_revision=args.expected_revision,
        )
        save_state(state, args.state_dir)
    print(f"Recorded {len(observations)} content observation(s) for {state['scan_id']}")
    _github_outputs(args.github_output, {"revision": state["revision"]})
    return 0


def apply_decision_command(args: argparse.Namespace) -> int:
    state = load_state(args.state_dir, args.scan_id)
    decision = _read_json(args.decision)
    state = apply_lifecycle_decision(state, decision)
    save_state(state, args.state_dir)
    print(
        f"Applied lifecycle decision to {state['scan_id']}: "
        f"{state['status']} revision {state['revision']}"
    )
    _github_outputs(args.github_output, {"revision": state["revision"], "status": state["status"]})
    return 0


def plan_command(args: argparse.Namespace) -> int:
    state = load_state(args.state_dir, args.scan_id)
    batch = plan_next_batch(state, limit=args.limit)
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "scan_id": state["scan_id"],
        "status": state["status"],
        "counts": state["work"]["counts"],
        "batch": batch,
    }
    if args.output:
        _write_json(args.output, payload)
    print(json.dumps(payload, indent=2))
    return 0


def list_command(args: argparse.Namespace) -> int:
    payload = list_states(args.state_dir)
    if args.output:
        _write_json(args.output, payload)
    print(json.dumps(payload, indent=2))
    return 0


def dispatch_plan_command(args: argparse.Namespace) -> int:
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "actionable": actionable_states(args.state_dir, now=args.now or None),
    }
    if args.output:
        _write_json(args.output, payload)
    print(json.dumps(payload, indent=2))
    return 0


def repair_command(args: argparse.Namespace) -> int:
    records = read_checkpoints(args.state_dir, args.scan_id, repair=True)
    print(f"Checkpoint ledger for {args.scan_id}: {len(records)} valid record(s)")
    return 0


def restore_artifacts_command(args: argparse.Namespace) -> int:
    state = find_state_by_crawl_run_id(args.state_dir, args.crawl_run_id)
    if state is None:
        print(
            f"No durable state found for crawl run {args.crawl_run_id}; "
            "the original crawl metadata artifact is still required."
        )
        return 0
    durable_state = validate_state(state)
    meta_dir = Path(args.scan_meta_dir)
    meta_dir.mkdir(parents=True, exist_ok=True)
    request_path = meta_dir / "request.json"
    work_path = meta_dir / "work_items.json"
    if not request_path.exists():
        _write_json(request_path, durable_state["request"])
        print(f"Restored {request_path} from durable scan state")
    if not work_path.exists():
        _write_json(work_path, snapshot_from_state(durable_state))
        print(f"Restored {work_path} from durable scan state")
    _github_outputs(args.github_output, {"scan_id": durable_state["scan_id"]})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_sources(command_parser: argparse.ArgumentParser) -> None:
        command_parser.add_argument("--request", required=True)
        command_parser.add_argument("--work", required=True)
        command_parser.add_argument("--now", default=None)

    create = subparsers.add_parser("create", help="Create durable scan state")
    add_sources(create)
    create.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    create.add_argument("--if-exists", choices=("keep", "replace"), default="keep")
    create.add_argument("--github-output", default=None)
    create.set_defaults(func=create_command)

    acquire = subparsers.add_parser("acquire", help="Acquire a bounded worker lease")
    add_sources(acquire)
    acquire.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    acquire.add_argument("--scan-id", default="")
    acquire.add_argument("--worker-run-id", required=True)
    acquire.add_argument("--attempt", required=True, type=int)
    acquire.add_argument("--ttl-minutes", default=DEFAULT_LEASE_MINUTES, type=int)
    acquire.add_argument("--github-output", default=None)
    acquire.set_defaults(func=acquire_command)

    sync = subparsers.add_parser("sync", help="Sync manifest progress into scan state")
    sync.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    sync.add_argument("--scan-id", required=True)
    sync.add_argument("--manifest", required=True)
    sync.add_argument("--worker-run-id", required=True)
    sync.add_argument("--attempt", required=True, type=int)
    sync.add_argument("--expected-revision", type=int, default=None)
    sync.add_argument("--github-output", default=None)
    sync.set_defaults(func=sync_command)

    observe = subparsers.add_parser(
        "observe", help="Record content observations from the analysis job"
    )
    observe.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    observe.add_argument("--scan-id", required=True)
    observe.add_argument("--observations", required=True)
    observe.add_argument("--worker-run-id", required=True)
    observe.add_argument("--attempt", required=True, type=int)
    observe.add_argument("--expected-revision", type=int, default=None)
    observe.add_argument("--github-output", default=None)
    observe.set_defaults(func=observe_command)

    apply_decision = subparsers.add_parser(
        "apply-decision", help="Apply the shared lifecycle outcome to scan state"
    )
    apply_decision.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    apply_decision.add_argument("--scan-id", required=True)
    apply_decision.add_argument("--decision", required=True)
    apply_decision.add_argument("--github-output", default=None)
    apply_decision.set_defaults(func=apply_decision_command)

    plan = subparsers.add_parser("plan", help="Show eligible next work from durable state")
    plan.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    plan.add_argument("--scan-id", required=True)
    plan.add_argument("--limit", type=int, default=None)
    plan.add_argument("--output", default=None)
    plan.set_defaults(func=plan_command)

    list_parser = subparsers.add_parser("list", help="List durable scan states")
    list_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    list_parser.add_argument("--output", default=None)
    list_parser.set_defaults(func=list_command)

    dispatch = subparsers.add_parser(
        "dispatch-plan", help="Show queued/retryable scans with remaining work (read-only)"
    )
    dispatch.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    dispatch.add_argument("--now", default=None)
    dispatch.add_argument("--output", default=None)
    dispatch.set_defaults(func=dispatch_plan_command)

    repair = subparsers.add_parser("repair", help="Drop a torn trailing checkpoint record")
    repair.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    repair.add_argument("--scan-id", required=True)
    repair.set_defaults(func=repair_command)

    restore = subparsers.add_parser(
        "restore-artifacts", help="Restore request/work scope from durable state when an artifact is absent"
    )
    restore.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    restore.add_argument("--crawl-run-id", required=True)
    restore.add_argument("--scan-meta-dir", default="scan-meta")
    restore.add_argument("--github-output", default=None)
    restore.set_defaults(func=restore_artifacts_command)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (StateError, LeaseConflict) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
