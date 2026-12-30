#!/usr/bin/env python3
"""Shared, testable scan request and closure rules for GitHub Actions.

Phase 0 deliberately keeps this module small.  A scan request is identified by
its original crawl run ID, which is carried into every automatic continuation
so the same immutable crawl artifacts can be restored.  The module:

* validates the request metadata written by the crawl workflow;
* freezes the pending work list that the analysis workflow must cover;
* decides whether a scan is complete, retryable, publishing, failed, or
  incomplete; and
* applies that decision to the originating issue through the GitHub API.

It is not the durable checkpoint store planned for Phase 1.  Until that store
exists, the original crawl artifact is the bounded input-recovery mechanism.
"""

from __future__ import annotations

# Lifecycle decisions intentionally use a readable early-return matrix.
# pylint: disable=too-many-return-statements,too-many-boolean-expressions

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:  # Works both when executed from scripts/ and when imported by tests.
    from manifest import (
        MAX_DOCUMENT_ATTEMPTS,
        ROBOTS_DISALLOWED,
        UNREADABLE_FILE,
        get_engine_analysis,
        load_manifest,
        pending_entries,
        save_manifest,
    )
    from report_coverage import (
        build_scan_coverage,
        render_coverage_comment,
        report_links_for_scan,
    )
    from report_integrity import load_report_integrity, verify_report_integrity
except ImportError:  # pragma: no cover - exercised only by package imports
    from scripts.manifest import (
        MAX_DOCUMENT_ATTEMPTS,
        ROBOTS_DISALLOWED,
        UNREADABLE_FILE,
        get_engine_analysis,
        load_manifest,
        pending_entries,
        save_manifest,
    )
    from scripts.report_coverage import (
        build_scan_coverage,
        render_coverage_comment,
        report_links_for_scan,
    )
    from scripts.report_integrity import load_report_integrity, verify_report_integrity


SCHEMA_VERSION = 1
MAX_CONTINUE_ATTEMPTS = 5
# Crawl inputs are restored for the automatic continuation window only.
ARTIFACT_RETENTION_DAYS = 1

GENERATION_MARKER_PREFIX = "pdf-crawler-scan-generation"
STATUS_MARKER_PREFIX = "pdf-crawler-scan-status"

MANAGED_LABELS: Tuple[str, ...] = (
    "scan-queued",
    "scan-in-progress",
    "scan-partial",
    "scan-complete",
    "scan-failed",
    "scan-publication-pending",
    "scan-cancelled",
)

OUTCOME_LABELS: Dict[str, str] = {
    "complete": "scan-complete",
    "retry_scheduled": "scan-partial",
    "incomplete": "scan-partial",
    "publication_pending": "scan-publication-pending",
    "failed": "scan-failed",
    "cancelled": "scan-cancelled",
}

TERMINAL_ERROR_KINDS = frozenset(
    {
        "unsupported_file_type",
        "oversized_file",
        "content_changed",
        UNREADABLE_FILE,
        ROBOTS_DISALLOWED,
    }
)

LABEL_DEFINITIONS: Dict[str, Dict[str, str]] = {
    "scan-publication-pending": {
        "color": "fbca04",
        "description": "A result is generated but has not been published yet",
    },
    "scan-cancelled": {
        "color": "ededed",
        "description": "Scan execution was cancelled and is not a completion",
    },
}


class LifecycleError(ValueError):
    """The scan request, work snapshot, or report failed validation."""


class GitHubAPIError(RuntimeError):
    """A GitHub API request failed after bounded retries."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Request metadata
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(target)


def _read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _positive_int(value: Any, name: str, *, allow_empty: bool = False) -> Optional[int]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_empty:
            return None
        raise LifecycleError(f"{name} is required")
    if isinstance(value, bool):
        raise LifecycleError(f"{name} must be a positive integer")
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise LifecycleError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise LifecycleError(f"{name} must be a positive integer")
    return parsed


def _boolean(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in ("true", "1", "yes"):
        return True
    if normalized in ("false", "0", "no", ""):
        return False
    raise LifecycleError(f"{name} must be true or false")


def site_for_url(url: str) -> str:
    """Return the same site key used by scripts/crawl.py."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise LifecycleError("crawl_url is not a valid URL") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LifecycleError("crawl_url must be an http(s) URL with a host")
    if parsed.username is not None or parsed.password is not None:
        raise LifecycleError("crawl_url must not include credentials")
    if any(character.isspace() or ord(character) < 32 for character in url):
        raise LifecycleError("crawl_url must not contain whitespace or control characters")
    site = parsed.netloc.lower().removeprefix("www.")
    if not site or site in (".", "..") or any(character in "/\\\x00" for character in site):
        raise LifecycleError("crawl_url has an unsafe site scope")
    return site


def _safe_filename(filename: str) -> str:
    if (
        not isinstance(filename, str)
        or not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
        or any(ord(character) < 32 for character in filename)
    ):
        raise LifecycleError(f"unsafe filename in work snapshot: {filename!r}")
    return filename


def scan_id_for_request(request: Dict[str, Any]) -> str:
    """Return the stable identity for this crawl generation."""
    issue_number = request.get("issue_number")
    prefix = f"issue-{issue_number}" if issue_number else "manual"
    return f"{prefix}-crawl-{request['crawl_run_id']}"


def request_fingerprint(request: Dict[str, Any]) -> str:
    """Hash the immutable, normalised request fields."""
    comparable = {
        "schema_version": request["schema_version"],
        "crawl_run_id": request["crawl_run_id"],
        "issue_number": request.get("issue_number"),
        "crawl_url": request["crawl_url"],
        "site": request["site"],
        "max_pages": request["max_pages"],
        "max_pdfs": request["max_pdfs"],
        "run_verapdf": request["run_verapdf"],
        "crawler_version": request["crawler_version"],
        "scan_language": request["scan_language"],
        "notes": request.get("notes", ""),
    }
    encoded = json.dumps(comparable, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_request(
    raw: Dict[str, Any],
    *,
    expected_crawl_run_id: Any = None,
    expected_issue_number: Any = None,
) -> Dict[str, Any]:
    """Validate and normalise crawl request metadata.

    The original crawl run ID and request fields are immutable for the life of
    the scan.  Any mismatch with the continuation's expected identity fails
    closed rather than letting a stale worker finalise another request.
    """
    if not isinstance(raw, dict):
        raise LifecycleError("scan request metadata must be a JSON object")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise LifecycleError(
            f"unsupported scan request schema_version: {raw.get('schema_version')!r}"
        )

    crawl_run_id = str(raw.get("crawl_run_id", "")).strip()
    if not re.fullmatch(r"[1-9][0-9]*", crawl_run_id):
        raise LifecycleError("crawl_run_id must be a positive GitHub run ID")
    if expected_crawl_run_id not in (None, ""):
        if str(expected_crawl_run_id).strip() != crawl_run_id:
            raise LifecycleError(
                "crawl_run_id does not match the workflow trigger or continuation input"
            )

    issue_number = _positive_int(raw.get("issue_number"), "issue_number", allow_empty=True)
    if expected_issue_number not in (None, ""):
        try:
            expected_issue = int(str(expected_issue_number).strip())
        except ValueError as exc:
            raise LifecycleError("expected issue number must be numeric") from exc
        if issue_number != expected_issue:
            raise LifecycleError("issue_number does not match the triggering issue")

    crawl_url = str(raw.get("crawl_url", "")).strip()
    site = site_for_url(crawl_url)
    supplied_site = str(raw.get("site", "")).strip().lower()
    if supplied_site and supplied_site != site:
        raise LifecycleError("site does not match crawl_url")

    max_pages = _positive_int(raw.get("max_pages", 2500), "max_pages")
    max_pdfs = _positive_int(raw.get("max_pdfs", 200), "max_pdfs")
    crawler_version = str(raw.get("crawler_version", "original")).strip().lower()
    if crawler_version not in ("original", "bloom"):
        raise LifecycleError("crawler_version must be 'original' or 'bloom'")
    scan_language = str(raw.get("scan_language", "en")).strip().lower()
    if scan_language not in ("en", "fr"):
        raise LifecycleError("scan_language must be 'en' or 'fr'")

    notes = str(raw.get("notes", "") or "")
    if len(notes) > 500:
        raise LifecycleError("notes must be 500 characters or fewer")

    request: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "crawl_run_id": crawl_run_id,
        "issue_number": issue_number,
        "crawl_url": crawl_url,
        "site": site,
        "max_pages": max_pages,
        "max_pdfs": max_pdfs,
        "run_verapdf": _boolean(raw.get("run_verapdf", False), "run_verapdf"),
        "crawler_version": crawler_version,
        "scan_language": scan_language,
        "notes": notes,
    }
    for optional in ("repository", "source"):
        if isinstance(raw.get(optional), str) and raw[optional].strip():
            request[optional] = raw[optional].strip()
    return request


def _github_outputs(path: Optional[str], values: Dict[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            text = "" if value is None else str(value)
            if "\n" in text or "\r" in text:
                continue
            handle.write(f"{key}={text}\n")


def write_request(args: argparse.Namespace) -> int:
    raw = {
        "schema_version": SCHEMA_VERSION,
        "crawl_run_id": args.crawl_run_id,
        "issue_number": args.issue_number,
        "crawl_url": args.crawl_url,
        "site": args.site,
        "max_pages": args.max_pages,
        "max_pdfs": args.max_pdfs,
        "run_verapdf": args.run_verapdf,
        "crawler_version": args.crawler_version,
        "scan_language": args.scan_language,
        "notes": args.notes,
        "source": args.source,
    }
    request = validate_request(raw)
    _write_json(args.output, request)
    print(
        f"Wrote scan request for {scan_id_for_request(request)} "
        f"({request['site']}, {request['crawler_version']} engine)"
    )
    return 0


def validate_request_command(args: argparse.Namespace) -> int:
    raw = _read_json(args.request)
    attempt = max(0, int(args.attempt or 0))
    request = validate_request(
        raw,
        expected_crawl_run_id=args.expected_crawl_run_id,
        expected_issue_number=args.expected_issue_number,
    )
    outputs = {
        "crawl_run_id": request["crawl_run_id"],
        "issue_number": request.get("issue_number") or "",
        "crawl_url": request["crawl_url"],
        "crawl_site": request["site"],
        "max_pages": request["max_pages"],
        "max_pdfs": request["max_pdfs"],
        "run_verapdf": "true" if request["run_verapdf"] else "false",
        "crawler_version": request["crawler_version"],
        "scan_language": request["scan_language"],
        "continue_attempt": attempt,
        "scan_id": scan_id_for_request(request),
        "request_fingerprint": request_fingerprint(request),
    }
    _github_outputs(args.github_output, outputs)
    print(f"Validated scan request {outputs['scan_id']} for {request['crawl_url']}")
    return 0


# ---------------------------------------------------------------------------
# Frozen request scope
# ---------------------------------------------------------------------------


def _summarize_spot_check(spot_check: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(spot_check, dict):
        return None
    keys = (
        "seed_status",
        "robots_blocked",
        "robots_disallows",
        "sitemap_pdf_count",
        "sitemap_pdf_samples",
        "search_pdf_count",
        "search_pdf_samples",
    )
    summary = {key: spot_check[key] for key in keys if key in spot_check}
    return summary or None


def _page_count_from_dir(
    crawled_dir: str | Path | None, site: str, filename: str
) -> Optional[int]:
    if not crawled_dir:
        return None
    path = Path(crawled_dir) / site / filename
    try:
        pages = _read_json(path)
    except (OSError, ValueError):
        return None
    if isinstance(pages, list):
        return len(pages)
    return None


def _robots_skipped(crawled_dir: str | Path | None, site: str) -> Tuple[int, int]:
    """Count links that robots.txt does not allow, and how many are PDFs."""
    if not crawled_dir:
        return 0, 0
    try:
        links = _read_json(Path(crawled_dir) / site / "_robots_blocked.json")
    except (OSError, ValueError):
        return 0, 0
    if not isinstance(links, list):
        return 0, 0
    pdfs = sum(urllib.parse.urlsplit(str(link)).path.lower().endswith(".pdf") for link in links)
    return len(links), pdfs


def _has_downloaded_pdfs(crawled_dir: str | Path | None, site: str) -> bool:
    if not crawled_dir:
        return False
    site_dir = Path(crawled_dir) / site
    return site_dir.is_dir() and any(
        path.suffix.lower() == ".pdf" for path in site_dir.iterdir()
    )


def _discovery_state(pages_crawled: Optional[int]) -> str:
    if pages_crawled is None:
        return "unknown"
    if pages_crawled <= 0:
        return "no_pages_visited"
    return "pages_visited"


def build_work_snapshot(
    request: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    *,
    crawled_dir: str | Path | None = None,
    spot_check: Any = None,
) -> Dict[str, Any]:
    """Freeze the non-analysed work for this scan/engine.

    The snapshot lives in the original crawl's metadata artifact.  Later
    workers restore it instead of re-deriving scope from a cumulative manifest.
    """
    request = validate_request(request)
    engine = request["crawler_version"]
    site = request["site"]
    items: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for entry in pending_entries(list(entries), crawler_version=engine):
        if entry.get("site") != site:
            continue
        url = entry.get("url")
        filename = entry.get("filename")
        if not isinstance(url, str) or not url:
            raise LifecycleError("manifest entry has no usable URL")
        site_for_url(url)
        filename = _safe_filename(filename if isinstance(filename, str) else "")
        if url in seen:
            raise LifecycleError(f"duplicate manifest URL in scan scope: {url}")
        seen.add(url)
        items.append(
            {
                "url": url,
                "filename": filename,
                "md5": entry.get("md5"),
                "file_hash": entry.get("file_hash"),
                "crawled_at": entry.get("crawled_at"),
            }
        )
    items.sort(key=lambda item: item["url"])
    pages_crawled = _page_count_from_dir(crawled_dir, site, "_crawled_pages.json")
    pages_blocked = _page_count_from_dir(crawled_dir, site, "_blocked_pages.json")
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "scan_id": scan_id_for_request(request),
        "request_fingerprint": request_fingerprint(request),
        "engine": engine,
        "site": site,
        "generated_at": _now_iso(),
        "discovery": {
            "pages_crawled": pages_crawled,
            "status": _discovery_state(pages_crawled),
            "spot_check": _summarize_spot_check(spot_check),
        },
        "items": items,
    }
    if pages_blocked:
        snapshot["discovery"]["pages_blocked"] = pages_blocked
    robots_skipped, robots_skipped_pdfs = _robots_skipped(crawled_dir, site)
    if robots_skipped:
        snapshot["discovery"]["robots_skipped"] = robots_skipped
        snapshot["discovery"]["robots_skipped_pdfs"] = robots_skipped_pdfs
    if pages_crawled == 0 and _has_downloaded_pdfs(crawled_dir, site):
        # The sitemap or a search led to PDFs although no page could be read.
        snapshot["discovery"]["pdfs_without_pages"] = True
    return snapshot


def validate_work_snapshot(
    snapshot: Dict[str, Any], request: Dict[str, Any]
) -> Dict[str, Any]:
    if not isinstance(snapshot, dict):
        raise LifecycleError("work snapshot must be a JSON object")
    if snapshot.get("schema_version") != SCHEMA_VERSION:
        raise LifecycleError("unsupported work snapshot schema_version")
    expected_scan_id = scan_id_for_request(request)
    if snapshot.get("scan_id") != expected_scan_id:
        raise LifecycleError("work snapshot scan_id does not match this crawl generation")
    if snapshot.get("request_fingerprint") != request_fingerprint(request):
        raise LifecycleError("work snapshot request_fingerprint does not match this request")
    if snapshot.get("engine") != request["crawler_version"]:
        raise LifecycleError("work snapshot engine does not match this request")
    if snapshot.get("site") != request["site"]:
        raise LifecycleError("work snapshot site does not match this request")
    items = snapshot.get("items")
    if not isinstance(items, list):
        raise LifecycleError("work snapshot items must be a list")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            raise LifecycleError("work snapshot contains an invalid item")
        site_for_url(item["url"])
        if item["url"] in seen:
            raise LifecycleError("work snapshot contains a duplicate URL")
        seen.add(item["url"])
        _safe_filename(item.get("filename", ""))
    return snapshot


def build_work_command(args: argparse.Namespace) -> int:
    request = validate_request(_read_json(args.request))
    entries = load_manifest(args.manifest)
    spot_check = None
    if args.spot_check and Path(args.spot_check).exists():
        try:
            spot_check = _read_json(args.spot_check)
        except (OSError, ValueError):
            spot_check = None
    snapshot = build_work_snapshot(
        request,
        entries,
        crawled_dir=args.crawled_dir,
        spot_check=spot_check,
    )
    _write_json(args.output, snapshot)
    print(
        f"Froze {len(snapshot['items'])} pending PDF record(s) for "
        f"{snapshot['scan_id']} (discovery: {snapshot['discovery']['status']})"
    )
    return 0


def validate_work_command(args: argparse.Namespace) -> int:
    request = validate_request(_read_json(args.request))
    snapshot = validate_work_snapshot(_read_json(args.work), request)
    print(
        f"Validated frozen work list {snapshot['scan_id']} "
        f"({len(snapshot['items'])} item(s))"
    )
    return 0


# ---------------------------------------------------------------------------
# Progress and closure decision
# ---------------------------------------------------------------------------


def engine_status(entry: Dict[str, Any], engine: str) -> str:
    """Return completed, error, or pending for the requested engine."""
    status = get_engine_analysis(entry, engine).get("status")
    if status == "analysed":
        return "completed"
    if status == "error":
        return "error"
    return "pending"


def count_work_progress(
    snapshot: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    request: Dict[str, Any],
    attempt: int = 0,
) -> Dict[str, int]:
    engine = request["crawler_version"]
    site = request["site"]
    by_url: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("site") == site and isinstance(entry.get("url"), str):
            by_url.setdefault(entry["url"], []).append(entry)

    counts = {
        "total": len(snapshot["items"]),
        "completed": 0,
        "pending": 0,
        "errors": 0,
        "retryable_errors": 0,
        "exhausted_errors": 0,
        "terminal_exclusions": 0,
        "missing_from_manifest": 0,
        "missing_inputs": 0,
    }
    for item in snapshot["items"]:
        candidates = by_url.get(item["url"], [])
        if not candidates:
            counts["pending"] += 1
            counts["missing_from_manifest"] += 1
            continue
        # Prefer the first matching entry; manifest URLs are intended to be unique.
        status = engine_status(candidates[0], engine)
        if status == "completed":
            counts["completed"] += 1
        elif status == "error":
            counts["errors"] += 1
            analysis = get_engine_analysis(candidates[0], engine)
            # Older records have no count; they were tried in every attempt.
            tries = analysis.get("attempts") or attempt + 1
            if analysis.get("error_kind") in TERMINAL_ERROR_KINDS:
                counts["terminal_exclusions"] += 1
            elif tries >= MAX_DOCUMENT_ATTEMPTS:
                counts["exhausted_errors"] += 1
            else:
                counts["retryable_errors"] += 1
        else:
            counts["pending"] += 1
    return counts


def count_missing_inputs(
    snapshot: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    request: Dict[str, Any],
    crawled_dir: str | Path,
) -> int:
    """Count pending work whose PDF is not present in the restored artifact."""
    counts = count_work_progress(snapshot, entries, request)
    if counts["pending"] == 0:
        return 0
    by_url = {
        entry.get("url"): entry
        for entry in entries
        if entry.get("site") == request["site"]
    }
    missing = 0
    root = Path(crawled_dir) / request["site"]
    for item in snapshot["items"]:
        entry = by_url.get(item["url"])
        if entry is not None and engine_status(entry, request["crawler_version"]) != "pending":
            continue
        filename = _safe_filename(item.get("filename", ""))
        if not (root / filename).is_file():
            missing += 1
    return missing


def merge_engine_results(
    current_entries: Sequence[Dict[str, Any]],
    artifact_entries: Sequence[Dict[str, Any]],
    snapshot: Dict[str, Any],
    request: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Apply this scan's engine results to a newer manifest without clobbering it.

    A publication retry can run after another crawl has advanced the shared
    manifest.  Only the requested engine's result for URLs in this scan's
    frozen work list is copied from the saved analysis artifact.  All other
    entries, engine results, and metadata from the current manifest survive.
    """
    request = validate_request(request)
    snapshot = validate_work_snapshot(snapshot, request)
    engine = request["crawler_version"]
    site = request["site"]
    pipeline_entries = [copy.deepcopy(entry) for entry in current_entries]
    by_key: Dict[tuple[str, str], Dict[str, Any]] = {}
    for entry in pipeline_entries:
        key = (str(entry.get("site", "")), str(entry.get("url", "")))
        by_key[key] = entry

    artifact_by_key: Dict[tuple[str, str], Dict[str, Any]] = {}
    for entry in artifact_entries:
        key = (str(entry.get("site", "")), str(entry.get("url", "")))
        artifact_by_key[key] = entry

    for item in snapshot["items"]:
        key = (site, item["url"])
        artifact_entry = artifact_by_key.get(key)
        if artifact_entry is None:
            raise LifecycleError(
                f"analysis artifact has no manifest entry for work item {item['url']}"
            )
        target = by_key.get(key)
        if target is None:
            target = copy.deepcopy(artifact_entry)
            pipeline_entries.append(target)
            by_key[key] = target
        else:
            common_hash_keys = [
                name
                for name in ("file_hash", "md5")
                if artifact_entry.get(name) and target.get(name)
            ]
            if not common_hash_keys or any(
                artifact_entry.get(name) != target.get(name)
                for name in common_hash_keys
            ):
                raise LifecycleError(
                    "current manifest content identity does not match the saved "
                    f"analysis artifact for {item['url']}; start a fresh scan"
                )

        artifact_analyses = artifact_entry.get("analyses")
        if isinstance(artifact_analyses, dict) and isinstance(
            artifact_analyses.get(engine), dict
        ):
            engine_record = copy.deepcopy(artifact_analyses[engine])
        else:
            engine_record = get_engine_analysis(artifact_entry, engine)
        analyses = target.get("analyses")
        if not isinstance(analyses, dict):
            analyses = {}
            target["analyses"] = analyses
        analyses[engine] = engine_record

        # Keep the top-level legacy fields useful when this was the original
        # engine, without replacing another engine's newer top-level result.
        if engine == "original":
            target["status"] = engine_record.get("status")
            target["report"] = engine_record.get("report")
            target["errors"] = engine_record.get("errors") or []
    return pipeline_entries


def merge_results_command(args: argparse.Namespace) -> int:
    request = validate_request(_read_json(args.request))
    snapshot = validate_work_snapshot(_read_json(args.work), request)
    current_entries = load_manifest(args.current)
    artifact_entries = load_manifest(args.artifact)
    merged = merge_engine_results(
        current_entries, artifact_entries, snapshot, request
    )
    save_manifest(merged, args.output)
    print(
        f"Merged {request['crawler_version']} results for {len(snapshot['items'])} "
        f"work item(s) into the current manifest ({len(current_entries)} existing entries)."
    )
    return 0


def validate_report_identity(
    report: Any,
    request: Dict[str, Any],
    snapshot: Dict[str, Any],
) -> bool:
    """Check that report.json identifies this scan, engine, site, and work set."""
    if not isinstance(report, dict):
        return False
    scan = report.get("scan")
    if not isinstance(scan, dict):
        return False
    if scan.get("id") != scan_id_for_request(request):
        return False
    if scan.get("engine") != request["crawler_version"]:
        return False
    if scan.get("site") != request["site"]:
        return False
    files = report.get("files")
    if not isinstance(files, list):
        return False
    report_urls = {
        entry.get("url")
        for entry in files
        if isinstance(entry, dict) and isinstance(entry.get("url"), str)
    }
    work_urls = {item["url"] for item in snapshot["items"]}
    return work_urls.issubset(report_urls)


def _discovery_is_unreachable(snapshot: Dict[str, Any]) -> bool:
    discovery = snapshot.get("discovery") or {}
    pages = discovery.get("pages_crawled")
    if isinstance(pages, int) and pages > 0:
        return False
    spot_check = discovery.get("spot_check") or {}
    seed_status = spot_check.get("seed_status")
    if seed_status is None:
        return isinstance(pages, int) and pages == 0
    if not isinstance(seed_status, int) or seed_status >= 400:
        return True
    # The starting page opens, but the crawl itself read nothing.
    return pages == 0 and not discovery.get("pdfs_without_pages")


def _discovery_failure_message(snapshot: Dict[str, Any]) -> str:
    """Say why no page could be visited, and what the requester can do next."""
    discovery = snapshot.get("discovery") or {}
    spot_check = discovery.get("spot_check") or {}
    status = spot_check.get("seed_status")
    if spot_check.get("robots_blocked") or (
        discovery.get("robots_skipped") and isinstance(status, int) and status < 400
    ):
        cause = "The site's robots.txt does not allow the crawler to open the starting page."
        action = (
            "Trying again is unlikely to help. Ask the site owner to allow "
            "`pdf-crawler` in robots.txt, or close this issue."
        )
    elif not isinstance(status, int):
        cause = "The crawler could not connect to the site."
        action = (
            "Check the spelling of the address and whether the site is online. "
            "If both are fine, close and reopen this issue later to try again."
        )
    elif status < 400:
        cause = "The starting page opens, but the crawler could not read any pages."
        action = (
            "Check that the address is an ordinary web page, or submit a new scan "
            "with a more specific page, such as a documents page."
        )
    elif status in (401, 403):
        cause = f"The site refused the crawler (HTTP {status})."
        action = (
            "Trying again is unlikely to help. Ask the site owner to allow the "
            "crawler, or close this issue."
        )
    elif status in (404, 410):
        cause = f"The starting page was not found (HTTP {status})."
        action = "Check the address and submit a new scan with the correct one."
    elif status in (408, 429) or status >= 500:
        cause = f"The site was busy or had an error (HTTP {status})."
        action = (
            "This is often temporary. Close and reopen this issue later to try "
            "again."
        )
    else:
        cause = f"The site did not return the starting page (HTTP {status})."
        action = "Check that the address opens in a browser before trying again."
    return f"{cause} No pages were checked, so this is not a zero-PDF result. {action}"


def _robots_note(snapshot: Dict[str, Any]) -> str:
    """Say what robots.txt kept out of a finished scan, if anything."""
    skipped = (snapshot.get("discovery") or {}).get("robots_skipped") or 0
    if not skipped:
        return ""
    return (
        f" The site's robots.txt does not allow {skipped} link(s) that were found, "
        "so some PDFs may be missing."
    )


def _decision(
    request: Dict[str, Any],
    *,
    outcome: str,
    reason: str,
    counts: Dict[str, int],
    message: str,
    attempt: int,
    max_attempts: int,
    report_valid: bool,
    publication_ok: bool,
    artifact_available: bool,
) -> Dict[str, Any]:
    should_close = outcome == "complete"
    should_dispatch = outcome == "retry_scheduled" and attempt < max_attempts
    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": scan_id_for_request(request),
        "outcome": outcome,
        "reason": reason,
        "label": OUTCOME_LABELS[outcome],
        "should_close": should_close,
        "state_reason": "completed" if should_close else None,
        "should_dispatch": should_dispatch,
        "next_attempt": attempt + 1 if should_dispatch else None,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "counts": counts,
        "report_valid": report_valid,
        "publication_ok": publication_ok,
        "artifact_available": artifact_available,
        "message": message,
    }


def classify_scan(
    request: Dict[str, Any],
    snapshot: Dict[str, Any],
    entries: Sequence[Dict[str, Any]],
    *,
    attempt: int = 0,
    max_attempts: int = MAX_CONTINUE_ATTEMPTS,
    report_valid: bool = True,
    publication_ok: bool = True,
    artifact_available: bool = True,
    crawled_dir: str | Path | None = None,
) -> Dict[str, Any]:
    """Return the lifecycle outcome from verified facts, never global totals."""
    request = validate_request(request)
    snapshot = validate_work_snapshot(snapshot, request)
    attempt = max(0, int(attempt))
    max_attempts = max(0, int(max_attempts))
    counts = count_work_progress(snapshot, entries, request, attempt)
    if crawled_dir is not None and counts["pending"]:
        counts["missing_inputs"] = count_missing_inputs(
            snapshot, entries, request, crawled_dir
        )

    total = counts["total"]
    common = {
        "counts": counts,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "report_valid": report_valid,
        "publication_ok": publication_ok,
        "artifact_available": artifact_available,
    }

    if total == 0:
        discovery = snapshot.get("discovery") or {}
        pages = discovery.get("pages_crawled")
        if pages is None:
            return _decision(
                request,
                outcome="incomplete",
                reason="discovery_unverified",
                message=(
                    "Discovery did not record page coverage, so a zero-PDF result "
                    "cannot be verified. Start a fresh scan request."
                ),
                **common,
            )
        blocked = discovery.get("pages_blocked") or 0
        if blocked:
            return _decision(
                request,
                outcome="failed",
                reason="discovery_blocked",
                message=(
                    f"The site's bot protection blocked the crawler on {blocked} of "
                    f"{pages + blocked} page(s), so PDFs may have been missed and "
                    "this is not a zero-PDF result. Trying again is unlikely to "
                    "help. Ask the site owner to allow the crawler, or close this "
                    "issue."
                ),
                **common,
            )
        if _discovery_is_unreachable(snapshot):
            return _decision(
                request,
                outcome="failed",
                reason="discovery_unreachable",
                message=_discovery_failure_message(snapshot),
                **common,
            )
        robots_pdfs = discovery.get("robots_skipped_pdfs") or 0
        if robots_pdfs:
            return _decision(
                request,
                outcome="failed",
                reason="discovery_robots_disallowed",
                message=(
                    f"The crawler found {robots_pdfs} PDF(s), but robots.txt does "
                    "not allow it to download them. No PDFs were checked, so this "
                    "is not a zero-PDF result. Trying again is unlikely to help. "
                    "Ask the site owner to allow `pdf-crawler` in robots.txt, or "
                    "close this issue."
                ),
                **common,
            )
        if not report_valid:
            return _decision(
                request,
                outcome="incomplete",
                reason="report_invalid",
                message=(
                    "The reported zero-PDF result is missing a valid, matching report. "
                    "Inspect the workflow run before retrying."
                ),
                **common,
            )
        if not publication_ok:
            return _decision(
                request,
                outcome="publication_pending",
                reason="publication_pending",
                message=(
                    "Reports were generated but not published. Treat this scan as "
                    "unfinished. Retry publication with the analyse workflow's "
                    "publication_retry_run_id option (this run's ID); do not claim "
                    "completion or rerun the analysis."
                ),
                **common,
            )
        return _decision(
            request,
            outcome="complete",
            reason="verified_zero_discovery",
            message=(
                f"Discovery visited {pages} page(s) and found no PDFs. The verified "
                "report has been published." + _robots_note(snapshot)
            ),
            **common,
        )

    if (
        counts["completed"] == 0
        and _discovery_is_unreachable(snapshot)
        and not (snapshot.get("discovery") or {}).get("pdfs_without_pages")
    ):
        # Only PDFs left over from earlier scans are listed, and the site cannot
        # be reached to download them again.
        return _decision(
            request,
            outcome="failed",
            reason="discovery_unreachable",
            message=(
                f"{_discovery_failure_message(snapshot)} {total} PDF(s) listed by "
                "earlier scans could not be checked. This is not an accessibility "
                "result."
            ),
            **common,
        )

    if not artifact_available:
        return _decision(
            request,
            outcome="incomplete",
            reason="artifact_missing",
            message=(
                "The original crawl artifacts could not be restored. Missing inputs "
                "were not treated as analysis errors or completed results. Start a "
                "fresh scan request when ready."
            ),
            **common,
        )
    if counts["missing_from_manifest"]:
        return _decision(
            request,
            outcome="incomplete",
            reason="work_item_missing_from_manifest",
            message=(
                f"{counts['missing_from_manifest']} work item(s) are no longer present "
                "in the manifest. The scan is not complete; check concurrent manifest "
                "updates before retrying."
            ),
            **common,
        )
    if not report_valid:
        return _decision(
            request,
            outcome="incomplete",
            reason="report_invalid",
            message=(
                "The report was missing or did not match this scan, engine and work "
                "list. The scan remains open and is not marked complete."
            ),
            **common,
        )
    if not publication_ok:
        return _decision(
            request,
            outcome="publication_pending",
            reason="publication_pending",
            message=(
                "Reports were generated but not published. Treat this scan as "
                "unfinished. Retry publication with the analyse workflow's "
                "publication_retry_run_id option (this run's ID); the analysis "
                "should not need to run again."
            ),
            **common,
        )
    if counts["completed"] == total:
        blocked = (snapshot.get("discovery") or {}).get("pages_blocked") or 0
        return _decision(
            request,
            outcome="complete",
            reason="all_work_completed",
            message=(
                f"All {total} PDF record(s) in the frozen work list completed "
                "analysis. The verified report has been published."
                + (
                    f" The site's bot protection blocked {blocked} page(s), so "
                    "some PDFs may be missing."
                    if blocked
                    else ""
                )
                + _robots_note(snapshot)
            ),
            **common,
        )
    if (
        counts["pending"] == 0
        and counts["retryable_errors"] == 0
        and counts["exhausted_errors"] > 0
    ):
        message = (
            f"{counts['completed']} of {total} PDF(s) were checked. "
            f"{counts['exhausted_errors']} could not be checked after "
            f"{MAX_DOCUMENT_ATTEMPTS} tries because the analysis timed out or "
            "failed. These are limits of this tool, not accessibility failures, "
            "and they will not be retried automatically. Check them manually."
        )
        if counts["terminal_exclusions"]:
            message += (
                f" Another {counts['terminal_exclusions']} record(s) are excluded "
                "(unsupported, oversized or unreadable files, files blocked "
                "by robots.txt, or changed content)."
            )
        return _decision(
            request,
            outcome="incomplete",
            reason="analysis_errors_remaining",
            message=message,
            **common,
        )
    if (
        counts["pending"] == 0
        and counts["retryable_errors"] == 0
        and counts["terminal_exclusions"] > 0
    ):
        return _decision(
            request,
            outcome="incomplete",
            reason="terminal_exclusions",
            message=(
                f"{counts['terminal_exclusions']} record(s) are excluded from "
                "automated analysis (unsupported file type, over the size "
                "limit, could not be read, blocked by robots.txt, or content changed since the frozen inventory). They "
                "are not accessibility failures and will not be retried "
                "automatically. Review them manually or start a fresh request."
            ),
            **common,
        )
    if counts["missing_inputs"]:
        if attempt < max_attempts:
            return _decision(
                request,
                outcome="retry_scheduled",
                reason="missing_input",
                message=(
                    f"{counts['missing_inputs']} pending PDF(s) were not present in "
                    "the restored artifact. A continuation will retry the same "
                    "immutable crawl artifact."
                ),
                **common,
            )
        return _decision(
            request,
            outcome="incomplete",
            reason="missing_input",
            message=(
                f"{counts['missing_inputs']} pending PDF(s) still have no restored "
                "input after the continuation budget. Start a fresh scan request."
            ),
            **common,
        )
    if attempt >= max_attempts:
        reason = (
            "analysis_errors_remaining"
            if counts["retryable_errors"] or counts["exhausted_errors"]
            else "retry_budget_exhausted"
        )
        remaining = counts["pending"] + counts["errors"]
        if max_attempts == 0:
            message = (
                f"{remaining} work item(s) remain after this bounded manual analysis "
                "pass; no automatic continuation is queued. The partial report is "
                "not a completed scan."
            )
        else:
            message = (
                f"{remaining} work item(s) remain after {max_attempts} automatic "
                "continuation attempt(s); no automatic retry is queued. The partial "
                "report is not a completed scan."
            )
        failed = counts["retryable_errors"] + counts["exhausted_errors"]
        if failed:
            message += (
                f" {failed} record(s) could not be analysed because of tool "
                "errors, not accessibility failures."
            )
        if counts["terminal_exclusions"]:
            message += (
                f" {counts['terminal_exclusions']} record(s) are terminal "
                "exclusions (unsupported, oversized or unreadable files, files "
                "blocked by robots.txt, or changed content)."
            )
        message += " Submit a fresh scan request when ready."
        return _decision(
            request,
            outcome="incomplete",
            reason=reason,
            message=message,
            **common,
        )
    remaining = counts["pending"] + counts["errors"]
    reason = (
        "analysis_errors_remaining"
        if counts["retryable_errors"] and not counts["pending"]
        else "work_remaining"
    )
    return _decision(
        request,
        outcome="retry_scheduled",
        reason=reason,
        message=(
            f"{counts['completed']} of {total} work item(s) completed; {remaining} "
            f"remain. Continuation attempt {attempt + 1} of {max_attempts} will "
            "reuse the original crawl artifact."
        ),
        **common,
    )


def classify_command(args: argparse.Namespace) -> int:
    request = validate_request(_read_json(args.request))
    snapshot = validate_work_snapshot(_read_json(args.work), request)
    entries = load_manifest(args.manifest)
    report_valid = False
    if args.report and Path(args.report).exists():
        try:
            report_valid = validate_report_identity(_read_json(args.report), request, snapshot)
        except (OSError, ValueError):
            report_valid = False
    if args.integrity_manifest:
        try:
            integrity = load_report_integrity(args.integrity_manifest)
            integrity_errors = verify_report_integrity(
                integrity,
                root=args.integrity_root,
                expected_report_id=scan_id_for_request(request),
            )
        except (OSError, ValueError) as exc:
            integrity_errors = [f"could not read integrity manifest: {exc}"]
        if integrity_errors:
            report_valid = False
            for error in integrity_errors:
                print(f"::warning::Report integrity failed: {error}", file=sys.stderr)
    publication_ok = str(args.publication_status).strip().lower() == "success"
    artifact_available = str(args.artifact_available).strip().lower() == "true"
    decision = classify_scan(
        request,
        snapshot,
        entries,
        attempt=max(0, int(args.attempt or 0)),
        max_attempts=max(0, int(args.max_attempts)),
        report_valid=report_valid,
        publication_ok=publication_ok,
        artifact_available=artifact_available,
        crawled_dir=args.crawled_dir,
    )
    if args.output:
        _write_json(args.output, decision)
    print(
        f"Lifecycle: {decision['outcome']} ({decision['reason']}); "
        f"label={decision['label']}; close={decision['should_close']}; "
        f"dispatch={decision['should_dispatch']}"
    )
    print(decision["message"])
    return 0


# ---------------------------------------------------------------------------
# Issue finalisation
# ---------------------------------------------------------------------------


def generation_marker(run_id: Any) -> str:
    return f"<!-- {GENERATION_MARKER_PREFIX}: {run_id} -->"


def status_marker(scan_id: str) -> str:
    return f"<!-- {STATUS_MARKER_PREFIX}: {scan_id} -->"


def _marker_pattern(prefix: str) -> re.Pattern[str]:
    return re.compile(rf"<!--\s*{re.escape(prefix)}:\s*([^\s>]+)\s*-->")


def _is_actions_bot(comment: Dict[str, Any]) -> bool:
    return ((comment.get("user") or {}).get("login") or "").lower() == "github-actions[bot]"


def latest_generation_from_comments(comments: Sequence[Dict[str, Any]]) -> Optional[str]:
    pattern = _marker_pattern(GENERATION_MARKER_PREFIX)
    latest = None
    for comment in comments:
        if not _is_actions_bot(comment):
            continue
        body = comment.get("body") or ""
        for match in pattern.finditer(body):
            latest = match.group(1)
    return latest


def find_status_comment(
    comments: Sequence[Dict[str, Any]], scan_id: str
) -> Optional[Dict[str, Any]]:
    needle = status_marker(scan_id)
    for comment in comments:
        if _is_actions_bot(comment) and needle in (comment.get("body") or ""):
            return comment
    return None


def render_status_comment(
    decision: Dict[str, Any],
    *,
    base_comment: Optional[str] = None,
    run_url: Optional[str] = None,
) -> str:
    lines = [
        status_marker(decision["scan_id"]),
        f"**Scan status:** {decision['outcome'].replace('_', ' ')}",
        "",
        decision["message"],
    ]
    if run_url:
        lines += ["", f"[View workflow run]({run_url})"]
    if base_comment and decision["reason"] not in (
        "report_invalid",
        "artifact_missing",
        "publication_pending",
    ):
        lines += ["", "---", "", base_comment.rstrip()]
    return "\n".join(lines).rstrip() + "\n"


class GitHubClient:
    """Small GitHub REST client with bounded retry for transient failures."""

    def __init__(
        self,
        token: str,
        repository: str,
        *,
        api_url: str = "https://api.github.com",
        transport: Optional[Callable[[str, str, Optional[bytes]], Tuple[int, Any]]] = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 4,
    ) -> None:
        self.token = token
        self.repository = repository
        self.api_url = api_url.rstrip("/")
        self.transport = transport or self._urllib_transport
        self.sleep = sleep
        self.max_attempts = max_attempts

    def _urllib_transport(
        self, method: str, url: str, payload: Optional[bytes]
    ) -> Tuple[int, Any]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "pdf-crawler-scan-lifecycle",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=payload, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubAPIError(f"GitHub API request failed: {exc}") from exc
        if not raw:
            return status, None
        try:
            return status, json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return status, raw.decode("utf-8", errors="replace")

    def request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        expected: Sequence[int] = (200, 201, 204),
        allow_not_found: bool = False,
    ) -> Any:
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        transient = {429, 500, 502, 503, 504}
        last_error: Optional[GitHubAPIError] = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                status, value = self.transport(method, url, body)
            except GitHubAPIError as exc:
                if exc.status is None and attempt < self.max_attempts:
                    delay = min(2 ** (attempt - 1), 8)
                    print(
                        f"GitHub API {method} {path} network error; retrying in {delay}s",
                        file=sys.stderr,
                    )
                    self.sleep(delay)
                    last_error = exc
                    continue
                raise
            if status in expected:
                return value
            if status == 404 and allow_not_found:
                return None
            if status in transient and attempt < self.max_attempts:
                delay = min(2 ** (attempt - 1), 8)
                print(
                    f"GitHub API {method} {path} returned {status}; retrying in {delay}s",
                    file=sys.stderr,
                )
                self.sleep(delay)
                last_error = GitHubAPIError(f"GitHub API returned {status}: {value}", status)
                continue
            raise GitHubAPIError(
                f"GitHub API {method} {path} returned {status}: {value}", status
            )
        raise last_error or GitHubAPIError("GitHub API request failed")

    def get_issue(self, issue_number: int) -> Dict[str, Any]:
        value = self.request("GET", f"/repos/{self.repository}/issues/{issue_number}")
        if not isinstance(value, dict):
            raise GitHubAPIError("GitHub issue response was not an object")
        return value

    def list_comments(self, issue_number: int) -> List[Dict[str, Any]]:
        comments: List[Dict[str, Any]] = []
        page = 1
        while True:
            value = self.request(
                "GET",
                f"/repos/{self.repository}/issues/{issue_number}/comments"
                f"?per_page=100&page={page}",
            )
            if not isinstance(value, list):
                raise GitHubAPIError("GitHub comments response was not a list")
            comments.extend(value)
            if len(value) < 100:
                return comments
            page += 1
            if page > 100:
                raise GitHubAPIError("GitHub comments pagination exceeded 100 pages")

    def create_comment(self, issue_number: int, body: str) -> Dict[str, Any]:
        return self.request(
            "POST",
            f"/repos/{self.repository}/issues/{issue_number}/comments",
            {"body": body},
            expected=(201,),
        )

    def update_comment(self, comment_id: int, body: str) -> Dict[str, Any]:
        return self.request(
            "PATCH",
            f"/repos/{self.repository}/issues/comments/{comment_id}",
            {"body": body},
        )

    def ensure_label(self, name: str) -> None:
        encoded = urllib.parse.quote(name, safe="")
        if self.request(
            "GET",
            f"/repos/{self.repository}/labels/{encoded}",
            expected=(200,),
            allow_not_found=True,
        ) is not None:
            return
        definition = LABEL_DEFINITIONS.get(name, {})
        self.request(
            "POST",
            f"/repos/{self.repository}/labels",
            {
                "name": name,
                "color": definition.get("color", "ededed"),
                "description": definition.get("description", "PDF crawler scan state"),
            },
            expected=(201,),
        )

    def remove_label(self, issue_number: int, name: str) -> None:
        encoded = urllib.parse.quote(name, safe="")
        self.request(
            "DELETE",
            f"/repos/{self.repository}/issues/{issue_number}/labels/{encoded}",
            expected=(200, 204),
            allow_not_found=True,
        )

    def add_labels(self, issue_number: int, labels: Sequence[str]) -> None:
        self.request(
            "POST",
            f"/repos/{self.repository}/issues/{issue_number}/labels",
            {"labels": list(labels)},
        )

    def update_issue(self, issue_number: int, **fields: Any) -> Dict[str, Any]:
        return self.request(
            "PATCH",
            f"/repos/{self.repository}/issues/{issue_number}",
            fields,
        )

    def dispatch_workflow(
        self, workflow_id: str, ref: str, inputs: Dict[str, str]
    ) -> None:
        self.request(
            "POST",
            f"/repos/{self.repository}/actions/workflows/{workflow_id}/dispatches",
            {"ref": ref, "inputs": inputs},
            expected=(204,),
        )


def _set_outcome_labels(
    client: GitHubClient,
    issue_number: int,
    outcome_label: str,
) -> None:
    client.ensure_label(outcome_label)
    for label in MANAGED_LABELS:
        if label != outcome_label:
            client.remove_label(issue_number, label)
    client.add_labels(issue_number, [outcome_label])


def continuation_inputs(request: Dict[str, Any], next_attempt: int) -> Dict[str, str]:
    return {
        "keep_files": "false",
        "site": request["site"],
        "issue_number": str(request.get("issue_number") or ""),
        "crawl_url": request["crawl_url"],
        "crawl_run_id": request["crawl_run_id"],
        "max_pages": str(request["max_pages"]),
        "max_pdfs": str(request["max_pdfs"]),
        "run_verapdf": "true" if request["run_verapdf"] else "false",
        "crawler_version": request["crawler_version"],
        "scan_language": request["scan_language"],
        "continue_attempt": str(next_attempt),
    }


def _mark_dispatch_failure(decision: Dict[str, Any]) -> None:
    decision.update(
        {
            "outcome": "incomplete",
            "reason": "retry_dispatch_failed",
            "label": OUTCOME_LABELS["incomplete"],
            "should_dispatch": False,
            "next_attempt": None,
            "message": (
                "The continuation workflow could not be dispatched. The scan is "
                "still incomplete; inspect the workflow run and retry it."
            ),
        }
    )


def apply_decision(
    decision: Dict[str, Any],
    request: Dict[str, Any],
    client: GitHubClient,
    *,
    base_comment: Optional[str] = None,
    run_url: Optional[str] = None,
    ref: str = "main",
    status_body: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply one lifecycle decision to the originating open issue.

    Returns a small action record.  Safe by default: a closed issue, missing or
    changed generation marker, or API failure leaves the issue unclosed.
    """
    request = validate_request(request)
    if not request.get("issue_number"):
        return {"applied": False, "reason": "no_issue_number"}
    issue_number = int(request["issue_number"])
    issue = client.get_issue(issue_number)
    if issue.get("state") != "open":
        return {"applied": False, "reason": "issue_not_open"}

    comments = client.list_comments(issue_number)
    if latest_generation_from_comments(comments) != str(request["crawl_run_id"]):
        print(
            "Skipping finalisation: the newest scan generation marker does not "
            "match this crawl run.",
            file=sys.stderr,
        )
        return {"applied": False, "reason": "stale_or_missing_generation"}

    if decision.get("should_dispatch"):
        try:
            client.dispatch_workflow(
                "analyse.yml",
                ref,
                continuation_inputs(request, int(decision["next_attempt"])),
            )
        except GitHubAPIError as exc:
            print(f"Continuation dispatch failed: {exc}", file=sys.stderr)
            _mark_dispatch_failure(decision)

    body = status_body or render_status_comment(
        decision, base_comment=base_comment, run_url=run_url
    )
    existing = find_status_comment(comments, decision["scan_id"])
    if existing is not None:
        client.update_comment(int(existing["id"]), body)
    else:
        client.create_comment(issue_number, body)

    _set_outcome_labels(client, issue_number, decision["label"])

    if decision.get("should_close"):
        # Re-check state and generation immediately before the irreversible close.
        current = client.get_issue(issue_number)
        latest = latest_generation_from_comments(client.list_comments(issue_number))
        if current.get("state") != "open" or latest != str(request["crawl_run_id"]):
            return {"applied": False, "reason": "state_changed_before_close"}
        client.update_issue(
            issue_number,
            state="closed",
            state_reason=decision.get("state_reason") or "completed",
        )
        return {"applied": True, "closed": True, "outcome": decision["outcome"]}
    return {"applied": True, "closed": False, "outcome": decision["outcome"]}


def apply_command(args: argparse.Namespace) -> int:
    request = validate_request(_read_json(args.request))
    decision = _read_json(args.decision)
    if decision.get("scan_id") != scan_id_for_request(request):
        raise LifecycleError("decision scan_id does not match request")
    base_comment = None
    if args.comment_file and Path(args.comment_file).exists():
        try:
            base_comment = Path(args.comment_file).read_text(encoding="utf-8")
        except OSError:
            base_comment = None
    status_body = None
    if args.state_dir and args.manifest:
        try:
            try:
                from scan_state import StateError, load_state
            except ImportError:  # pragma: no cover - package imports
                from scripts.scan_state import StateError, load_state

            state = load_state(args.state_dir, decision["scan_id"])
            coverage = build_scan_coverage(
                request, state, load_manifest(args.manifest)
            )
            links = None
            if args.report_index and args.pages_base and decision.get("publication_ok"):
                report_index = json.loads(
                    Path(args.report_index).read_text(encoding="utf-8")
                )
                links = report_links_for_scan(
                    report_index, decision["scan_id"], args.pages_base
                )
            status_body = render_coverage_comment(
                decision,
                coverage,
                report_links=links,
                run_url=args.run_url or None,
            )
        except (StateError, OSError, ValueError):
            status_body = None
    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    repository = args.repository or os.environ.get("GITHUB_REPOSITORY") or ""
    if not token or not repository:
        raise LifecycleError("GitHub token and repository are required to apply a decision")
    client = GitHubClient(
        token,
        repository,
        api_url=args.api_url or os.environ.get("GITHUB_API_URL") or "https://api.github.com",
    )
    result = apply_decision(
        decision,
        request,
        client,
        base_comment=base_comment,
        run_url=args.run_url or None,
        ref=args.ref or "main",
        status_body=status_body,
    )
    if args.decision_output:
        _write_json(args.decision_output, decision)
    print(json.dumps(result, sort_keys=True))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _add_request_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--crawl-run-id", required=True)
    parser.add_argument("--issue-number", default="")
    parser.add_argument("--crawl-url", required=True)
    parser.add_argument("--site", default="")
    parser.add_argument("--max-pages", default="2500")
    parser.add_argument("--max-pdfs", default="200")
    parser.add_argument("--run-verapdf", default="false")
    parser.add_argument("--crawler-version", default="original")
    parser.add_argument("--scan-language", default="en")
    parser.add_argument("--notes", default="")
    parser.add_argument("--source", default="crawl.yml")
    parser.add_argument("--output", required=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    write = subparsers.add_parser("write-request", help="Write validated request metadata")
    _add_request_arguments(write)
    write.set_defaults(func=write_request)

    validate = subparsers.add_parser("validate-request", help="Validate request metadata")
    validate.add_argument("--request", required=True)
    validate.add_argument("--expected-crawl-run-id", default="")
    validate.add_argument("--expected-issue-number", default="")
    validate.add_argument("--attempt", default="0")
    validate.add_argument("--github-output", default="")
    validate.set_defaults(func=validate_request_command)

    work = subparsers.add_parser("build-work", help="Freeze pending work for this scan")
    work.add_argument("--request", required=True)
    work.add_argument("--manifest", required=True)
    work.add_argument("--output", required=True)
    work.add_argument("--crawled-dir", default=None)
    work.add_argument("--spot-check", default=None)
    work.set_defaults(func=build_work_command)

    merge = subparsers.add_parser(
        "merge-results", help="Merge this scan's engine results into a newer manifest"
    )
    merge.add_argument("--request", required=True)
    merge.add_argument("--work", required=True)
    merge.add_argument("--current", required=True)
    merge.add_argument("--artifact", required=True)
    merge.add_argument("--output", required=True)
    merge.set_defaults(func=merge_results_command)

    validate_work = subparsers.add_parser(
        "validate-work", help="Validate a frozen scan work snapshot"
    )
    validate_work.add_argument("--request", required=True)
    validate_work.add_argument("--work", required=True)
    validate_work.set_defaults(func=validate_work_command)

    classify = subparsers.add_parser("classify", help="Classify scan progress and closure")
    classify.add_argument("--request", required=True)
    classify.add_argument("--work", required=True)
    classify.add_argument("--manifest", required=True)
    classify.add_argument("--report", default=None)
    classify.add_argument("--crawled-dir", default=None)
    classify.add_argument("--attempt", default="0")
    classify.add_argument("--max-attempts", default=str(MAX_CONTINUE_ATTEMPTS))
    classify.add_argument("--publication-status", choices=("success", "pending"), required=True)
    classify.add_argument("--artifact-available", choices=("true", "false"), default="true")
    classify.add_argument(
        "--integrity-manifest",
        default=None,
        help="Optional report integrity manifest to verify before treating a report as valid",
    )
    classify.add_argument("--integrity-root", default=".")
    classify.add_argument("--output", required=True)
    classify.set_defaults(func=classify_command)

    apply = subparsers.add_parser("apply", help="Apply a lifecycle decision to its issue")
    apply.add_argument("--decision", required=True)
    apply.add_argument("--request", required=True)
    apply.add_argument("--comment-file", default=None)
    apply.add_argument("--state-dir", default=None)
    apply.add_argument("--manifest", default=None)
    apply.add_argument("--report-index", default=None)
    apply.add_argument("--pages-base", default="")
    apply.add_argument("--run-url", default="")
    apply.add_argument("--ref", default="main")
    apply.add_argument("--repository", default="")
    apply.add_argument("--token", default="")
    apply.add_argument("--api-url", default="")
    apply.add_argument("--decision-output", default="")
    apply.set_defaults(func=apply_command)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except LifecycleError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
