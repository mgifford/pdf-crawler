#!/usr/bin/env python3
"""Read-only reconciliation inventory for historical one-time scan requests.

This helper answers a narrow question: what evidence exists for each open
`SCAN:` / `PDF-CRAWL:` request, and what is the most conservative next
disposition?  It never changes issues, labels, reports, manifests, state files,
or launches workflows.  The default command reads local archive/manifest/state
files plus read-only GitHub issue/run metadata and writes only a local
Markdown/JSON plan.
"""

# Parsing/classification helpers intentionally return early for readability.
# pylint: disable=too-many-return-statements

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

try:
    from manifest import get_engine_analysis, load_manifest
    from scan_lifecycle import GitHubAPIError, GitHubClient, site_for_url
    from scan_state import StateError, load_state
except ImportError:  # pragma: no cover - package imports
    from scripts.manifest import get_engine_analysis, load_manifest
    from scripts.scan_lifecycle import GitHubAPIError, GitHubClient, site_for_url
    from scripts.scan_state import StateError, load_state


SCHEMA_VERSION = 1
DEFAULT_REPO = "mgifford/pdf-crawler"
DEFAULT_MANIFEST = "reports/manifest.yaml"
DEFAULT_ARCHIVE_INDEX = "docs/reports/index.json"
DEFAULT_ARCHIVE_ROOT = "docs/reports"
DEFAULT_STATE_DIR = "reports/scan-state"
DEFAULT_OUTPUT_JSON = "reports/reconciliation/phase2-plan.json"
DEFAULT_OUTPUT_MD = "reports/reconciliation/phase2-plan.md"
PILOT_ISSUE = 309

SCAN_PREFIXES = ("SCAN:", "PDF-CRAWL:")
RUN_URL_RE = re.compile(r"/actions/runs/([0-9]+)")
ISSUE_URL_RE = re.compile(r"/issues/([0-9]+)")
ISSUE_REF_RE = re.compile(r"(?<![\w&])#([0-9]+)\b")


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def is_scan_title(title: str) -> bool:
    return str(title or "").startswith(SCAN_PREFIXES)


def _extract_url(text: str) -> Optional[str]:
    match = re.search(r"https?://[^\s<>`]+", text or "")
    if match:
        return match.group(0).rstrip(".,);]")
    bare = re.search(r"(?im)^\s*([a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?)\s*$", text or "")
    if bare:
        return f"https://{bare.group(1)}"
    bare_in_title = re.search(
        r"(?i)(?:SCAN:|PDF-CRAWL:)\s*([a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?)", text or ""
    )
    if bare_in_title:
        return f"https://{bare_in_title.group(1)}"
    return None


def _canonical_seed(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
    )


def _engine_from_title(title: str) -> str:
    stripped = re.sub(r"^(?:SCAN:|PDF-CRAWL:)\s*", "", title or "", flags=re.I).strip()
    if re.search(r"(?:^|\s)BLOOM$", stripped, re.I) or re.search(
        r"(?:^|\s)B$", stripped, re.I
    ):
        return "bloom"
    return "original"


def _language_from_title(title: str) -> Optional[str]:
    stripped = re.sub(r"^(?:SCAN:|PDF-CRAWL:)\s*", "", title or "", flags=re.I).strip()
    if re.search(r"(?:^|\s|\|)(?:FRENCH|FRANCAIS|FR)(?:\s|\||$)", stripped, re.I):
        return "fr"
    if re.search(r"(?:^|\s|\|)(?:ENGLISH|EN)(?:\s|\||$)", stripped, re.I):
        return "en"
    return None


def _limit_from_body(body: str, field: str) -> Optional[int]:
    match = re.search(rf"(?im)^{re.escape(field)}:\s*([0-9]+)\s*$", body or "")
    if not match:
        return None
    value = int(match.group(1))
    return value if value > 0 else None


def parse_issue_scope(issue: Dict[str, Any]) -> Dict[str, Any]:
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = _extract_url(re.sub(r"^(?:SCAN:|PDF-CRAWL:)\s*", "", title, flags=re.I))
    url = url or _extract_url(body)
    site = None
    if url:
        try:
            site = site_for_url(url)
        except Exception:  # noqa: BLE001
            site = None
    page_field = _limit_from_body(body, "Number")
    pdf_field = _limit_from_body(body, "PDFs")
    scope = {
        "seed_url": url,
        "canonical_seed_url": _canonical_seed(url) if url else None,
        "site": site,
        "crawler": _engine_from_title(title),
        "run_verapdf": "verapdf" in title.lower(),
        "language": _language_from_title(title),
        "limits": {
            "max_pages": page_field if page_field is not None else 2500,
            "max_pdfs": pdf_field if pdf_field is not None else 200,
        },
        "limits_source": {
            "max_pages": "issue-body" if page_field is not None else "default",
            "max_pdfs": "issue-body" if pdf_field is not None else "default",
        },
    }
    key_material = {
        "canonical_seed_url": scope["canonical_seed_url"],
        "site": site,
        "crawler": scope["crawler"],
        "run_verapdf": scope["run_verapdf"],
        "language": scope["language"],
        "max_pages": scope["limits"]["max_pages"],
        "max_pdfs": scope["limits"]["max_pdfs"],
    }
    scope["scope_fingerprint"] = hashlib.sha256(
        json.dumps(key_material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return scope


def _integer(text: str) -> Optional[int]:
    digits = re.sub(r"[^0-9]", "", text or "")
    return int(digits) if digits else None


def parse_report_counts(body: str) -> Dict[str, int]:
    """Parse the count rows and partial-progress sentences of a bot comment."""
    counts: Dict[str, int] = {}
    for line in (body or "").splitlines():
        if "|" not in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        label = re.sub(r"[^a-z0-9 ]", " ", cells[0].lower())
        label = " ".join(label.split())
        value = _integer(cells[1])
        if value is None:
            continue
        if "total pdfs found" in label:
            counts["total"] = value
        elif label.startswith("analysed"):
            counts["analysed"] = value
        elif "pending analysis" in label:
            counts["pending"] = value
        elif "error" in label:
            counts["errors"] = value
        elif "accessible" in label:
            counts["accessible"] = value
        elif "issues found" in label:
            counts["issues_found"] = value
    match = re.search(
        r"(?:still\s+\*\*|pending PDFs remaining after this run:\s*\*\*)([0-9,]+)"
        r"(?:\s+pending PDFs)?\*\*",
        body or "",
        re.I,
    )
    if match:
        counts["pending"] = int(match.group(1).replace(",", ""))
    return counts


def _status_kind(body: str) -> str:
    lowered = (body or "").lower()
    if "partial scan paused" in lowered:
        return "paused"
    if "partial scan continues automatically" in lowered:
        return "continuing"
    if "accessibility analysis complete" in lowered:
        return "reported_complete"
    if "accessibility analysis incomplete" in lowered:
        return "reported_incomplete"
    if "scan restarted" in lowered or "crawl started" in lowered:
        return "started"
    if "scan failed" in lowered:
        return "failed"
    return "unknown"


def _comment_brief(comment: Dict[str, Any], counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    return {
        "created_at": comment.get("created_at") or comment.get("createdAt"),
        "html_url": comment.get("html_url") or comment.get("url"),
        "author": (comment.get("user") or {}).get("login")
        or (comment.get("author") or {}).get("login"),
        "kind": _status_kind(comment.get("body") or ""),
        "counts": counts or {},
        "run_id": _extract_run_id(comment),
    }


def _latest_status_comments(comments: Sequence[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    latest_status: Optional[Dict[str, Any]] = None
    latest_summary: Optional[Dict[str, Any]] = None
    latest_counts: Dict[str, int] = {}
    summary_counts: Dict[str, int] = {}
    for comment in comments:
        body = comment.get("body") or ""
        counts = parse_report_counts(body)
        kind = _status_kind(body)
        if kind != "unknown":
            latest_status = comment
            latest_counts = counts
        if "total" in counts or "analysed" in counts:
            latest_summary = comment
            summary_counts = counts
    if latest_status is not None:
        latest_counts = parse_report_counts(latest_status.get("body") or "")
    if latest_summary is not None:
        summary_counts = parse_report_counts(latest_summary.get("body") or "")
    else:
        latest_summary = latest_status
        summary_counts = dict(latest_counts)
    return (
        _comment_brief(latest_status, latest_counts) if latest_status else None,
        _comment_brief(latest_summary, summary_counts) if latest_summary else None,
    )


def _extract_run_id(comment: Optional[Dict[str, Any]]) -> Optional[str]:
    if not comment:
        return None
    for value in (comment.get("html_url"), comment.get("body")):
        match = RUN_URL_RE.search(str(value or ""))
        if match:
            return match.group(1)
    return None


def _issue_url_match(entry: Dict[str, Any], issue_number: int) -> bool:
    match = ISSUE_URL_RE.search(str(entry.get("issue_url") or ""))
    return bool(match and int(match.group(1)) == issue_number)


def partition_archive_entries(
    archive_index: Sequence[Dict[str, Any]], issue_number: int
) -> Tuple[Optional[Dict[str, Any]], int]:
    """Prefer exact issue links; keep site-only entries only as a count warning."""
    exact = [entry for entry in archive_index if _issue_url_match(entry, issue_number)]
    if exact:
        return sorted(exact, key=lambda entry: str(entry.get("date") or ""), reverse=True)[0], 0
    return None, 0


# ---------------------------------------------------------------------------
# Evidence analysis
# ---------------------------------------------------------------------------


def _error_class(analysis: Dict[str, Any]) -> str:
    kind = analysis.get("error_kind")
    if kind == "unsupported_file_type":
        return "unsupported_file_type"
    if kind == "oversized_file":
        return "oversized_file"
    if kind in {"unreadable_file", "robots_disallowed"}:
        return kind
    if kind == "timeout":
        return "timeout"
    text = " ".join(str(error) for error in (analysis.get("errors") or [])).lower()
    if "file not found" in text or "stale manifest entry" in text:
        return "missing_input"
    if "too large" in text:
        return "oversized_file"
    if "not a pdf" in text:
        return "unsupported_file_type"
    if "timeout" in text or "exceeded" in text:
        return "timeout"
    if "download" in text or "http" in text:
        return "download_error"
    if "pdf" in text or "parse" in text or "syntax" in text:
        return "pdf_analysis_error"
    return "unknown_error"


def manifest_view(
    entries: Sequence[Dict[str, Any]], site: Optional[str], engine: str
) -> Optional[Dict[str, Any]]:
    if not site:
        return None
    site_entries = [entry for entry in entries if entry.get("site") == site]
    counts = {"total": len(site_entries), "analysed": 0, "pending": 0, "errors": 0}
    error_classes: Counter[str] = Counter()
    pending_bytes = 0
    pending_hashes = set()
    for entry in site_entries:
        analysis = get_engine_analysis(entry, engine)
        status = analysis.get("status") or "pending"
        if status == "analysed":
            counts["analysed"] += 1
        elif status == "error":
            counts["errors"] += 1
            error_classes[_error_class(analysis)] += 1
        else:
            counts["pending"] += 1
            pending_bytes += int(entry.get("file_size_bytes") or 0)
            digest = entry.get("file_hash") or entry.get("md5")
            if digest:
                pending_hashes.add(digest)
    return {
        "engine": engine,
        "counts": counts,
        "error_classes": dict(sorted(error_classes.items())),
        "pending_bytes_estimate": pending_bytes,
        "pending_unique_content_hashes": len(pending_hashes),
    }


def _archive_info(
    archive_entry: Optional[Dict[str, Any]],
    archive_root: Optional[Path],
    current_urls: Optional[set[str]],
) -> Optional[Dict[str, Any]]:
    if not archive_entry:
        return None
    archive_file = archive_entry.get("archive_file")
    info: Dict[str, Any] = {
        "match": "exact_issue_comment_link",
        "date": archive_entry.get("date"),
        "archive_file": archive_file,
        "issue_url": archive_entry.get("issue_url"),
        "total": archive_entry.get("total"),
        "analysed": archive_entry.get("analysed"),
        "archive_exists": None,
        "report_json_readable": False,
        "archive_inventory_count": None,
        "archive_url_set_matches_current": None,
        "summary_matches_latest": None,
    }
    if not archive_root or not archive_file:
        return info
    html_path = archive_root / str(archive_file)
    info["archive_exists"] = html_path.is_file()
    stem = Path(str(archive_file)).stem
    report_path = archive_root / stem / "report.json"
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            info["report_json_readable"] = True
            files = report.get("files") or []
            urls = {entry.get("url") for entry in files if isinstance(entry, dict) and entry.get("url")}
            info["archive_inventory_count"] = len(urls)
            hashes = sorted(
                {
                    str(entry.get("file_hash") or entry.get("md5"))
                    for entry in files
                    if isinstance(entry, dict)
                    and (entry.get("file_hash") or entry.get("md5"))
                }
            )
            if hashes:
                info["content_fingerprint"] = hashlib.sha256(
                    "\n".join(hashes).encode("utf-8")
                ).hexdigest()
            if current_urls is not None:
                info["archive_url_set_matches_current"] = urls == current_urls
            summary = report.get("summary") or {}
            info["archive_summary"] = {
                key: summary.get(key)
                for key in ("total_files", "analysed", "pending", "errored", "accessible")
                if key in summary
            }
        except (OSError, ValueError):
            info["report_json_readable"] = False
    return info


def _overlap_groups(cases: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_content: Dict[str, List[str]] = defaultdict(list)
    for case in cases:
        fingerprint = ((case.get("archive") or {}).get("content_fingerprint"))
        if fingerprint:
            by_content[fingerprint].append(case["case_id"])
    groups = []
    for fingerprint, members in by_content.items():
        if len(members) > 1:
            groups.append(
                {
                    "kind": "identical_content_inventory",
                    "members": sorted(members),
                    "content_fingerprint": fingerprint,
                    "note": "Identical archived content-hash set: true duplicate candidates.",
                }
            )
    content_duplicate_members = {
        member
        for group in groups
        if group["kind"] == "identical_content_inventory"
        for member in group["members"]
    }
    by_scope: Dict[str, List[str]] = defaultdict(list)
    for case in cases:
        fingerprint = case["scope"].get("scope_fingerprint")
        if fingerprint:
            by_scope[fingerprint].append(case["case_id"])
    for fingerprint, members in by_scope.items():
        if len(members) > 1 and not (
            len(set(members) & content_duplicate_members) == len(members)
        ):
            fingerprints = {
                (case.get("archive") or {}).get("content_fingerprint")
                for case in cases
                if case["case_id"] in members
            }
            fingerprints.discard(None)
            same_content = len(fingerprints) == 1
            groups.append(
                {
                    "kind": "same_request_parameters",
                    "members": sorted(members),
                    "scope_fingerprint": fingerprint,
                    "identical_content_inventory": same_content if fingerprints else None,
                    "note": (
                        "Same request parameters and identical archived content hash set."
                        if same_content
                        else "Same request parameters, but identical archived content has not been established."
                    ),
                }
            )
    by_site: Dict[str, List[str]] = defaultdict(list)
    for case in cases:
        site = case["scope"].get("site")
        if site:
            by_site[site].append(case["case_id"])
    for site, members in by_site.items():
        if len(members) > 1 and not any(
            sorted(members) == sorted(group["members"]) for group in groups
        ):
            groups.append(
                {
                    "kind": "shared_site_only",
                    "members": sorted(members),
                    "note": "Same host is not sufficient evidence of duplicate content; review purpose and content hashes.",
                }
            )
    return groups


def _classify(
    *,
    labels: Sequence[str],
    latest_status: Optional[Dict[str, Any]],
    latest_run: Optional[Dict[str, Any]],
    state: Optional[Dict[str, Any]],
) -> str:
    run_state = (latest_run or {}).get("status")
    if run_state in {"queued", "in_progress"}:
        return "active_worker"
    labels_set = set(labels)
    if "scan-cancelled" in labels_set:
        return "cancelled"
    if state:
        status = state.get("status")
        if status in {"complete", "completed"}:
            return "completed_but_open"
        if status == "publication_pending":
            return "publication_pending"
        if status in {"retry_scheduled", "queued", "in_progress"}:
            return "durable_actionable"
        return f"durable_{status}"
    if "scan-complete" in labels_set:
        return "completed_but_open"
    kind = (latest_status or {}).get("kind")
    if "scan-partial" in labels_set:
        if kind in {"paused", "continuing"}:
            return "stranded_partial"
        return "partial_unknown"
    if "scan-failed" in labels_set:
        return "failed"
    if "scan-in-progress" in labels_set:
        return "stale_in_progress"
    return "unknown"


def _planned_action(
    classification: str,
    *,
    issue_number: int,
    inventory_snapshot_available: bool,
) -> Tuple[str, str]:
    if classification == "active_worker":
        return ("wait_for_active_worker", "Recheck after the active workflow completes.")
    if classification == "completed_but_open":
        return ("verify_report_identity_then_close", "Verify the report identity and durable state before a single closing reconciliation.")
    if classification == "publication_pending":
        return ("retry_publication_from_saved_artifact", "Use the approved publication-only retry path; do not reanalyse.")
    if classification == "stranded_partial":
        if issue_number == PILOT_ISSUE:
            return ("pilot_recovery_after_approval", "Approved pilot scope; collect exact inventory evidence and recover only bounded missing inputs.")
        if inventory_snapshot_available:
            return ("review_inventory_then_targeted_recovery", "Review the matching archived inventory before targeted recovery.")
        return ("collect_inventory_evidence_before_recovery", "Do not invent an inventory from the cumulative manifest; collect or approve a historical snapshot first.")
    if classification == "stale_in_progress":
        return ("verify_run_status_before_retry", "Check the latest Actions run and durable lease before retrying.")
    if classification == "failed":
        return ("review_failure_then_decide", "Review the failure class before offering a fresh request.")
    if classification in {"durable_actionable"}:
        return ("normal_scheduler_recheck", "Let the normal dispatcher retry with its bounded budget.")
    return ("manual_review", "No automated state change is safe without more evidence.")


def build_case(
    issue: Dict[str, Any],
    *,
    manifest_entries: Sequence[Dict[str, Any]],
    archive_index: Sequence[Dict[str, Any]],
    archive_root: Optional[Path],
    runs: Dict[str, Dict[str, Any]],
    artifacts: Dict[str, List[Dict[str, Any]]],
    states_by_issue: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    number = int(issue["number"])
    labels = sorted(
        label.get("name") if isinstance(label, dict) else str(label)
        for label in (issue.get("labels") or [])
    )
    comments = issue.get("comments") or []
    latest_status, latest_summary = _latest_status_comments(comments)
    scope = parse_issue_scope(issue)
    site_entries = [
        entry for entry in manifest_entries if entry.get("site") == scope.get("site")
    ]
    current_urls = {
        entry.get("url") for entry in site_entries if isinstance(entry.get("url"), str)
    }
    manifest_counts = manifest_view(
        manifest_entries, scope.get("site"), scope.get("crawler") or "original"
    )
    archive_entry, _ = partition_archive_entries(archive_index, number)
    archive = _archive_info(archive_entry, archive_root, current_urls or None)
    state_list = (states_by_issue or {}).get(number) or []
    state = sorted(state_list, key=lambda value: str(value.get("updated_at") or ""))[-1] if state_list else None
    run_id = (latest_status or {}).get("run_id")
    run = runs.get(str(run_id)) if run_id else None
    if run:
        run = {
            key: run.get(key)
            for key in (
                "id",
                "status",
                "conclusion",
                "created_at",
                "updated_at",
                "html_url",
                "event",
                "display_title",
            )
            if key in run
        }
    run_artifacts = []
    for artifact in artifacts.get(str(run_id), []) if run_id else []:
        run_artifacts.append(
            {
                "name": artifact.get("name"),
                "expired": artifact.get("expired"),
                "size_in_bytes": artifact.get("size_in_bytes"),
                "created_at": artifact.get("created_at"),
            }
        )
    latest_run_active = bool(run and run.get("status") in {"queued", "in_progress"})
    state_lease_active = bool(
        state
        and state.get("lease")
        and state.get("lease", {}).get("worker_run_id")
    )
    classification = _classify(
        labels=labels,
        latest_status=latest_status,
        latest_run=run,
        state=state,
    )
    inventory_snapshot_available = bool(
        archive
        and archive.get("report_json_readable")
        and archive.get("archive_inventory_count")
    )
    action, next_step = _planned_action(
        classification,
        issue_number=number,
        inventory_snapshot_available=inventory_snapshot_available,
    )
    summary_counts = (latest_summary or {}).get("counts") or {}
    archive_summary = (archive or {}).get("archive_summary") or {}
    archive_total_matches = (
        archive is not None
        and summary_counts.get("total") is not None
        and archive.get("total") == summary_counts.get("total")
    )
    archive_progress_matches = all(
        archive_summary.get(left) == summary_counts.get(right)
        for left, right in (("analysed", "analysed"), ("pending", "pending"), ("errored", "errors"))
        if archive_summary.get(left) is not None and summary_counts.get(right) is not None
    ) if archive_summary and summary_counts else None
    risk_flags = []
    if not inventory_snapshot_available:
        risk_flags.append("original_inventory_not_verified")
    if archive and not archive_total_matches:
        risk_flags.append("archive_total_differs_from_latest_report")
    if archive_summary and archive_progress_matches is False:
        risk_flags.append("archive_progress_differs_from_latest_report")
    if latest_run_active:
        risk_flags.append("active_workflow_run")
    if state_lease_active:
        risk_flags.append("active_durable_lease")
    if any(
        error_class in {"missing_input", "download_error"}
        for error_class in (manifest_counts or {}).get("error_classes", {})
    ):
        risk_flags.append("missing_input_errors_present")
    referenced = sorted(
        {
            int(value)
            for value in ISSUE_REF_RE.findall(str(issue.get("body") or ""))
            if int(value) != number
        }
    )
    case = {
        "case_id": f"issue-{number}",
        "issue_number": number,
        "issue": {
            "number": number,
            "title": issue.get("title"),
            "state": issue.get("state"),
            "labels": labels,
            "html_url": issue.get("html_url") or issue.get("url"),
            "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"),
        },
        "scope": scope,
        "latest_status": latest_status,
        "latest_summary": latest_summary,
        "manifest_snapshot": manifest_counts,
        "archive": archive,
        "durable_state": (
            {
                "scan_id": state.get("scan_id"),
                "status": state.get("status"),
                "revision": state.get("revision"),
                "attempt": state.get("attempt"),
                "lease": state.get("lease"),
                "publication": state.get("publication"),
            }
            if state
            else None
        ),
        "latest_run": run,
        "run_artifacts": run_artifacts,
        "classification": classification,
        "inventory_snapshot_available": inventory_snapshot_available,
        "archive_total_matches_latest_report": archive_total_matches,
        "archive_progress_matches_latest_report": archive_progress_matches,
        "referenced_issues": referenced,
        "planned_action": action,
        "next_step": next_step,
        "risk_flags": sorted(risk_flags),
    }
    return case


def build_reconciliation_plan(
    issues: Sequence[Dict[str, Any]],
    *,
    manifest_entries: Sequence[Dict[str, Any]],
    archive_index: Sequence[Dict[str, Any]],
    archive_root: Optional[Path] = None,
    runs: Optional[Dict[str, Dict[str, Any]]] = None,
    artifacts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    states_by_issue: Optional[Dict[int, List[Dict[str, Any]]]] = None,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    if now is None:
        generated = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        generated = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        generated = datetime.fromisoformat(str(now))
        if not generated.tzinfo:
            generated = generated.replace(tzinfo=timezone.utc)
    scan_issues = [
        issue
        for issue in issues
        if not issue.get("pull_request") and is_scan_title(issue.get("title"))
    ]
    cases = [
        build_case(
            issue,
            manifest_entries=manifest_entries,
            archive_index=archive_index,
            archive_root=archive_root,
            runs=runs or {},
            artifacts=artifacts or {},
            states_by_issue=states_by_issue,
        )
        for issue in sorted(scan_issues, key=lambda value: int(value["number"]))
    ]
    counts = Counter(case["classification"] for case in cases)
    summary = {
        "open_recognised_requests": len(cases),
        "by_classification": dict(sorted(counts.items())),
        "pilot_issue": PILOT_ISSUE,
        "pilot_present": any(case["issue_number"] == PILOT_ISSUE for case in cases),
        "reported_pending_estimate_sum": sum(
            int(((case.get("latest_summary") or {}).get("counts") or {}).get("pending") or 0)
            for case in cases
        ),
        "manifest_pending_bytes_estimate_sum": sum(
            int((case.get("manifest_snapshot") or {}).get("pending_bytes_estimate") or 0)
            for case in cases
        ),
        "inventory_snapshot_available_count": sum(
            1 for case in cases if case["inventory_snapshot_available"]
        ),
        "dry_run_only": True,
        "live_remediation_available": False,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated.astimezone(timezone.utc).isoformat(),
        "summary": summary,
        "execution_budget": {
            "analysis_job_timeout_minutes": 60,
            "analysis_soft_timeout_seconds": 2400,
            "crawl_job_timeout_minutes": 75,
            "manual_queue_job_timeout_minutes": 90,
            "note": (
                "GitHub hosted CPU is not a paid budget for this repository; "
                "bounded wall-clock timeout is the operating constraint. "
                "No per-request runtime estimate is claimed without observed timings."
            ),
        },
        "overlap_groups": _overlap_groups(cases),
        "excluded_issues": [
            "PRs and non-SCAN:/PDF-CRAWL: issues are out of scope",
            "#277 and #308 are not one-time scan requests",
            "closed #287/#87 are consistency evidence only and are not reopened",
        ],
        "approval_gate": (
            "Read-only plan. There is no live remediation entry point in this helper or a "
            "workflow. Any future issue/label/report change needs separate maintainer approval."
        ),
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# GitHub read-only cursor
# ---------------------------------------------------------------------------


def _list_open_scan_issues(client: Any, repository: str) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    page = 1
    while page <= 20:
        data = client.request(
            "GET", f"/repos/{repository}/issues?state=open&per_page=100&page={page}"
        )
        if not isinstance(data, list) or not data:
            break
        for issue in data:
            if issue.get("pull_request"):
                continue
            if is_scan_title(str(issue.get("title") or "")):
                issues.append(issue)
        if len(data) < 100:
            break
        page += 1
    return issues


def _safe_request(client: Any, path: str) -> Any:
    try:
        return client.request("GET", path)
    except GitHubAPIError:
        return None


def collect_read_only_evidence(
    client: Any, repository: str
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    issues = _list_open_scan_issues(client, repository)
    runs: Dict[str, Dict[str, Any]] = {}
    artifacts: Dict[str, List[Dict[str, Any]]] = {}
    for issue in issues:
        number = int(issue["number"])
        comments = client.list_comments(number)
        issue["comments"] = comments
        latest_status, _ = _latest_status_comments(comments)
        run_id = (latest_status or {}).get("run_id")
        if not run_id or run_id in runs:
            continue
        run = _safe_request(
            client, f"/repos/{repository}/actions/runs/{run_id}"
        )
        if isinstance(run, dict):
            runs[run_id] = run
        artifact_data = _safe_request(
            client, f"/repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100"
        )
        if isinstance(artifact_data, dict):
            artifacts[run_id] = artifact_data.get("artifacts") or []
        else:
            artifacts[run_id] = []
    return issues, runs, artifacts


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def render_markdown(plan: Dict[str, Any]) -> str:
    summary = plan["summary"]
    lines = [
        "# Phase 2 reconciliation dry-run inventory",
        "",
        f"Generated: `{plan['generated_at']}`",
        "",
        "> Read-only plan. It does not change issues, labels, reports, manifests, state, or launch workflows.",
        "",
        "## Summary",
        "",
        f"- Open recognised one-time scan requests: **{summary['open_recognised_requests']}**",
        f"- Classification: `{json.dumps(summary['by_classification'], sort_keys=True)}`",
        f"- Requests with an archived structured inventory available: **{summary['inventory_snapshot_available_count']}**",
        f"- Latest-reported pending count sum (not deduplicated): **{summary['reported_pending_estimate_sum']}**",
        f"- Current-manifest pending-bytes estimate sum (not deduplicated): **{summary['manifest_pending_bytes_estimate_sum']}**",
        f"- Wall-clock budget: analysis job {plan['execution_budget']['analysis_job_timeout_minutes']} min / "
        f"soft analyser {plan['execution_budget']['analysis_soft_timeout_seconds']} s; "
        f"crawl job {plan['execution_budget']['crawl_job_timeout_minutes']} min. Hosted CPU cost is not a budget input.",
        "",
        "## Proposed dispositions",
        "",
        "| Issue | Class | Reported total | Manifest view | Inventory snapshot | Planned action |",
        "|---:|---|---:|---|---|---|",
    ]
    for case in plan["cases"]:
        reported = (case.get("latest_summary") or {}).get("counts", {}).get("total")
        manifest = (case.get("manifest_snapshot") or {}).get("counts", {})
        manifest_text = (
            f"{manifest.get('analysed', 0)} analysed, {manifest.get('pending', 0)} pending, "
            f"{manifest.get('errors', 0)} errors"
            if manifest
            else "unknown"
        )
        snapshot = "available" if case["inventory_snapshot_available"] else "not verified"
        lines.append(
            f"| #{case['issue_number']} | {case['classification']} | "
            f"{reported if reported is not None else 'unknown'} | {manifest_text} | "
            f"{snapshot} | {case['planned_action']} |"
        )
    lines += ["", "## Evidence notes", ""]
    for case in plan["cases"]:
        lines.append(f"### #{case['issue_number']} — {case['issue']['title']}")
        status = case.get("latest_status") or {}
        notes = case.get("latest_summary") or {}
        lines.append(f"- Labels: `{', '.join(case['issue']['labels']) or 'none'}`")
        lines.append(
            f"- Latest reported counts: `{json.dumps(notes.get('counts', {}), sort_keys=True)}`"
        )
        if status:
            lines.append(
                f"- Latest status kind: `{status.get('kind')}` ([comment]({status.get('html_url') or ''}))"
            )
        archive = case.get("archive") or {}
        if archive:
            lines.append(
                f"- Archive: `{archive.get('archive_file')}`; "
                f"archive total {archive.get('total')}, "
                f"matches latest reported total: `{case.get('archive_total_matches_latest_report')}`; "
                f"progress matches: `{case.get('archive_progress_matches_latest_report')}`; "
                f"structured URL snapshot: `{case.get('inventory_snapshot_available')}`"
            )
        manifest = case.get("manifest_snapshot") or {}
        if manifest:
            lines.append(
                f"- Current manifest ({manifest.get('engine')}) view: "
                f"`{json.dumps(manifest.get('counts'), sort_keys=True)}`; "
                f"error classes: `{json.dumps(manifest.get('error_classes'), sort_keys=True)}`"
            )
        if case.get("referenced_issues"):
            lines.append(f"- References other issues: {', '.join('#' + str(n) for n in case['referenced_issues'])}")
        if case.get("risk_flags"):
            lines.append(f"- Risk flags: `{', '.join(case['risk_flags'])}`")
        lines.append(f"- Next step: {case['next_step']}")
        lines.append("")
    if plan.get("overlap_groups"):
        lines += ["## Overlap review (not automatic duplicates)", ""]
        for group in plan["overlap_groups"]:
            lines.append(
                f"- `{group['kind']}`: {', '.join('#' + member.split('-')[-1] for member in group['members'])} — {group['note']}"
            )
        lines.append("")
    lines += [
        "## Approval gate",
        "",
        plan["approval_gate"],
        "",
        "This helper has no write mode: no issue labels/comments, workflow dispatch, report changes, state writes, or downloads occur.",
    ]
    return "\n".join(lines) + "\n"


def _write_outputs(plan: Dict[str, Any], json_path: Path, markdown_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_path.write_text(render_markdown(plan), encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_state_map(state_dir: Path) -> Dict[int, List[Dict[str, Any]]]:
    by_issue: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    if not state_dir.is_dir():
        return by_issue
    for path in sorted(state_dir.glob("*.json")):
        try:
            state = load_state(state_dir, path.stem)
        except StateError:
            continue
        number = state.get("issue_number")
        if isinstance(number, int):
            by_issue[number].append(state)
    return by_issue


def _github_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if token:
        return token
    if args.use_gh_auth:
        try:
            return subprocess.check_output(["gh", "auth", "token"], text=True, timeout=20).strip()
        except Exception:  # noqa: BLE001
            return ""
    return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", "--repo", dest="repository", default=DEFAULT_REPO)
    parser.add_argument("--token", default="")
    parser.add_argument(
        "--use-gh-auth",
        action="store_true",
        help="Fall back to `gh auth token` when no token environment variable is set.",
    )
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST)
    parser.add_argument("--archive-index", default=DEFAULT_ARCHIVE_INDEX)
    parser.add_argument("--archive-root", default=DEFAULT_ARCHIVE_ROOT)
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    parser.add_argument("--output-json", default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--output-md", default=DEFAULT_OUTPUT_MD)
    parser.add_argument("--now", default=None)
    parser.add_argument("--print-json", action="store_true")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    token = _github_token(args)
    if not token:
        print(
            "::error::A read-only GitHub token is required. Set GITHUB_TOKEN or use --use-gh-auth.",
            file=sys.stderr,
        )
        return 2
    client = GitHubClient(token, args.repository)
    try:
        issues, runs, artifacts = collect_read_only_evidence(client, args.repository)
    except (GitHubAPIError, StateError, ValueError) as exc:
        print(f"::error::Could not collect read-only evidence: {exc}", file=sys.stderr)
        return 2
    plan = build_reconciliation_plan(
        issues,
        manifest_entries=load_manifest(args.manifest),
        archive_index=json.loads(Path(args.archive_index).read_text(encoding="utf-8")),
        archive_root=Path(args.archive_root),
        runs=runs,
        artifacts=artifacts,
        states_by_issue=_load_state_map(Path(args.state_dir)),
        now=args.now,
    )
    _write_outputs(plan, Path(args.output_json), Path(args.output_md))
    if args.print_json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        print(
            f"Wrote {args.output_json} and {args.output_md}: "
            f"{plan['summary']['open_recognised_requests']} open recognised request(s); "
            f"{json.dumps(plan['summary']['by_classification'], sort_keys=True)}"
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
