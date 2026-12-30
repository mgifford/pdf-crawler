#!/usr/bin/env python3
"""Coverage-aware scan summaries derived from durable scan state.

The manifest and legacy report counts are cumulative site views.  This module
turns the request-specific Phase 1 state into a compact, consistent summary of
what was planned, completed, reused, left pending, or excluded.  It also
renders the single bot-owned status comment used for a logical scan.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

try:
    from manifest import get_engine_analysis
except ImportError:  # pragma: no cover - package imports
    from scripts.manifest import get_engine_analysis


COVERAGE_SCHEMA_VERSION = 1
STATUS_MARKER_PREFIX = "pdf-crawler-scan-status"

OUTCOME_LABELS = {
    "complete": "complete",
    "retry_scheduled": "incomplete — retry scheduled",
    "incomplete": "incomplete",
    "publication_pending": "publication pending",
    "failed": "failed",
    "cancelled": "cancelled",
}


def _unique_content_identities(items: Sequence[Dict[str, Any]]) -> tuple[int, int]:
    identities = set()
    unknown = 0
    for item in items:
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        sha = content.get("sha256")
        md5 = content.get("md5")
        if sha:
            identities.add(f"sha256:{sha}")
        elif md5:
            identities.add(f"md5:{md5}")
        else:
            unknown += 1
    return len(identities), unknown


def build_scan_coverage(
    request: Dict[str, Any],
    state: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    *,
    generated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a request-scoped coverage object from authoritative scan state."""
    work = state.get("work") or {}
    items = list((work.get("items") or {}).values())
    counts = dict(work.get("counts") or {})
    total = int(counts.get("total", len(items)))
    engine = (state.get("profile") or {}).get("engine") or request.get("crawler_version")
    entries_by_url: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        if entry.get("site") == request.get("site") and isinstance(entry.get("url"), str):
            entries_by_url.setdefault(entry["url"], entry)

    no_issues = 0
    issues = 0
    evaluated_without_report = 0
    not_evaluated = total
    error_classes: Counter[str] = Counter()
    unique_content, unknown_content = _unique_content_identities(items)
    for item in items:
        item_state = item.get("state")
        if item_state in {"completed", "reused"}:
            not_evaluated -= 1
            entry = entries_by_url.get(item.get("url"))
            analysis = get_engine_analysis(entry or {}, str(engine))
            report = analysis.get("report")
            if not isinstance(report, dict):
                evaluated_without_report += 1
            elif report.get("Accessible") is True:
                no_issues += 1
            else:
                issues += 1
        if item_state in {"retryable_error", "terminal_error", "excluded"}:
            error_classes[item.get("last_error_kind") or "unknown"] += 1

    evaluated = no_issues + issues + evaluated_without_report
    profile = state.get("profile") or {}
    return {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "scan_id": state.get("scan_id"),
        "issue_number": state.get("issue_number"),
        "scope": {
            "crawl_url": request.get("crawl_url"),
            "site": request.get("site"),
            "engine": engine,
            "scan_language": request.get("scan_language"),
            "max_pages": request.get("max_pages"),
            "max_pdfs": request.get("max_pdfs"),
            "run_verapdf": bool(request.get("run_verapdf")),
        },
        "discovery": {
            "pages_crawled": (state.get("discovery") or {}).get("pages_crawled"),
            "pages_blocked": (state.get("discovery") or {}).get("pages_blocked"),
            "robots_skipped": (state.get("discovery") or {}).get("robots_skipped"),
            "status": (state.get("discovery") or {}).get("status"),
            "started_at": state.get("created_at"),
        },
        "profile": {
            "engine": profile.get("engine", engine),
            "fingerprint": profile.get("fingerprint"),
            "rules_sha256": profile.get("rules_sha256"),
            "run_verapdf": bool(profile.get("run_verapdf")),
            # Do not invent a checker version when the state does not carry one.
            "checker_version": profile.get("checker_version"),
        },
        "coverage": {
            "unique_pdf_urls": total,
            "unique_content_identities": unique_content,
            "content_identity_unknown": unknown_content,
            "planned_evaluations": total,
            "completed_evaluations": int(counts.get("completed", 0)),
            "reused_evaluations": int(counts.get("reused", 0)),
            "pending_evaluations": int(counts.get("pending", 0)),
            "retryable_errors": int(counts.get("retryable_errors", 0)),
            "terminal_errors": int(counts.get("terminal_errors", 0)),
            "excluded_evaluations": int(counts.get("excluded", 0)),
            "missing_from_manifest": int(counts.get("missing_from_manifest", 0)),
            "evaluated": evaluated,
            "not_evaluated": max(0, not_evaluated),
            "coverage_ratio": round(evaluated / total, 4) if total else None,
        },
        "outcomes": {
            "no_automated_issues_detected": no_issues,
            "automated_issues_detected": issues,
            "evaluated_without_readable_report": evaluated_without_report,
        },
        "errors_by_kind": dict(sorted(error_classes.items())),
        "state": {
            "status": state.get("status"),
            "revision": state.get("revision"),
            "attempt": state.get("attempt"),
            "updated_at": state.get("updated_at"),
        },
        "publication": dict(state.get("publication") or {}),
    }


def report_links_for_scan(
    report_index: Sequence[Dict[str, Any]],
    scan_id: str,
    pages_base: str,
) -> Optional[Dict[str, str]]:
    """Return stable archive links for an exact scan ID, or None."""
    if not pages_base or not scan_id:
        return None
    for entry in report_index:
        if entry.get("scan_id") != scan_id:
            continue
        archive_file = entry.get("archive_file")
        if not isinstance(archive_file, str) or not archive_file:
            continue
        stem = Path(archive_file).stem
        base = pages_base.rstrip("/")
        reports = f"{base}/reports"
        return {
            "html": f"{reports}/{archive_file}",
            "json": f"{reports}/{stem}/report.json",
            "csv": f"{reports}/{stem}/report.csv",
            "structured_json": f"{reports}/{stem}/report_structured.json",
            "history": f"{base}/reports.html",
        }
    return None


def render_coverage_comment(
    decision: Dict[str, Any],
    coverage: Dict[str, Any],
    *,
    report_links: Optional[Dict[str, str]] = None,
    run_url: Optional[str] = None,
) -> str:
    """Render the concise, stable-marker status comment for one scan."""
    scan_id = str(decision.get("scan_id") or coverage.get("scan_id") or "")
    outcome = str(decision.get("outcome") or coverage.get("state", {}).get("status") or "unknown")
    label = OUTCOME_LABELS.get(outcome, outcome.replace("_", " "))
    counts = coverage.get("coverage") or {}
    profile = coverage.get("profile") or {}
    scope = coverage.get("scope") or {}
    discovery = coverage.get("discovery") or {}
    total = int(counts.get("planned_evaluations") or 0)
    evaluated = int(counts.get("evaluated") or 0)
    ratio = counts.get("coverage_ratio")
    percent = f"{float(ratio) * 100:.1f}%" if isinstance(ratio, (int, float)) else "unknown"

    lines = [
        f"<!-- {STATUS_MARKER_PREFIX}: {scan_id} -->",
        f"## Scan status: {label}",
        "",
        f"- **Scope:** {scope.get('crawl_url') or 'unknown'}",
        f"- **Discovery:** {discovery.get('pages_crawled') if discovery.get('pages_crawled') is not None else 'unknown'} pages visited"
        + (f" · {discovery['pages_blocked']} blocked by the site" if discovery.get("pages_blocked") else "")
        + (f" · {discovery['robots_skipped']} links not opened because of robots.txt" if discovery.get("robots_skipped") else "")
        + f" · started {discovery.get('started_at') or 'unknown'}",
        f"- **Limits:** {scope.get('max_pages')} pages requested · {scope.get('max_pdfs')} PDFs per batch",
        f"- **Checker:** {profile.get('engine') or scope.get('engine') or 'unknown'}"
        f" · profile fingerprint `{str(profile.get('fingerprint') or 'unknown')[:16]}`"
        f" · veraPDF {'on' if profile.get('run_verapdf') else 'off'}",
        "",
        "| Coverage | Count |",
        "| --- | ---: |",
        f"| Unique PDF URLs | {counts.get('unique_pdf_urls', 0)} |",
        f"| Distinct content identities | {counts.get('unique_content_identities', 0)} |",
        f"| Planned engine evaluations | {counts.get('planned_evaluations', 0)} |",
        f"| Completed evaluations | {counts.get('completed_evaluations', 0)} |",
        f"| Reused results | {counts.get('reused_evaluations', 0)} |",
        f"| Pending | {counts.get('pending_evaluations', 0)} |",
        f"| Retryable errors | {counts.get('retryable_errors', 0)} |",
        f"| Terminal errors | {counts.get('terminal_errors', 0)} |",
        f"| Excluded | {counts.get('excluded_evaluations', 0)} |",
        f"| Missing from manifest | {counts.get('missing_from_manifest', 0)} |",
        "",
        f"- **No automated issues detected:** {coverage.get('outcomes', {}).get('no_automated_issues_detected', 0)}",
        f"- **Automated issues detected:** {coverage.get('outcomes', {}).get('automated_issues_detected', 0)}",
        f"- **Not evaluated:** {counts.get('not_evaluated', 0)}",
        f"- **Analysis coverage:** {percent} ({evaluated}/{total})",
        f"- **Last updated:** {coverage.get('state', {}).get('updated_at') or coverage.get('generated_at')}",
    ]
    errors = coverage.get("errors_by_kind") or {}
    if errors:
        lines.append(
            "- **Error kinds:** "
            + ", ".join(f"{kind}: {count}" for kind, count in sorted(errors.items()))
        )
    message = str(decision.get("message") or "").strip()
    if message:
        lines += ["", f"**Next action:** {message}"]
    if run_url:
        lines += ["", f"[View workflow run]({run_url})"]
    if report_links:
        links = [
            f"[HTML report]({report_links['html']})",
            f"[JSON report]({report_links['json']})",
            f"[CSV report]({report_links['csv']})",
            f"[Structured JSON]({report_links['structured_json']})",
            f"[Report history]({report_links['history']})",
        ]
        lines += ["", " · ".join(links)]
    lines += [
        "",
        "Automated checks cover a subset of accessibility requirements. "
        "“No automated issues detected” is not a WCAG or PDF/UA conformance claim.",
    ]
    return "\n".join(lines).rstrip() + "\n"
