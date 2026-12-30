#!/usr/bin/env python3
"""Targeted, bounded refetch of missing pending PDFs from durable scan state.

Only URLs already present in the scan's frozen work list are considered.  The
refetch is sequential, respects robots.txt for the declared user agent, caps
response size, uses a timeout and delay, verifies the original content hashes,
and refuses to substitute changed bytes into an existing result.  New bytes
are recorded as an explicit content observation for a fresh crawl instead.

A file that robots.txt does not allow is recorded in the manifest as an error,
because trying it again in the same scan would give the same answer.
"""

# The filename safety check is intentionally explicit.
# pylint: disable=too-many-boolean-expressions

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser

try:
    from manifest import ROBOTS_DISALLOWED, load_manifest, mark_error, save_manifest
    from scan_lifecycle import LifecycleError, site_for_url
    from scan_state import (
        LeaseConflict,
        StateError,
        load_state,
        record_content_observations,
        save_state,
        validate_state,
    )
except ImportError:  # pragma: no cover - package imports
    from scripts.manifest import (
        ROBOTS_DISALLOWED,
        load_manifest,
        mark_error,
        save_manifest,
    )
    from scripts.scan_lifecycle import LifecycleError, site_for_url
    from scripts.scan_state import (
        LeaseConflict,
        StateError,
        load_state,
        record_content_observations,
        save_state,
        validate_state,
    )


SCHEMA_VERSION = 1
USER_AGENT = "pdf-crawler-refetch/1.0"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_DELAY_SECONDS = 1.0
DEFAULT_MAX_BYTES = 200 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
FETCH_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


class RefetchError(Exception):
    """A single URL could not be safely restored."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


def _now_iso(now: Optional[datetime | str] = None) -> str:
    if now is None:
        return datetime.now(timezone.utc).isoformat()
    if isinstance(now, datetime):
        value = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        value = datetime.fromisoformat(str(now))
        if not value.tzinfo:
            value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _content_type(headers: Any) -> str:
    getter = getattr(headers, "get_content_type", None)
    if callable(getter):
        try:
            return str(getter()).lower()
        except Exception:  # noqa: BLE001
            return ""
    if hasattr(headers, "get"):
        value = headers.get("Content-Type") or headers.get("content-type") or ""
        return str(value).split(";", 1)[0].strip().lower()
    return ""


def _content_length(headers: Any) -> Optional[int]:
    if not hasattr(headers, "get"):
        return None
    raw = headers.get("Content-Length") or headers.get("content-length")
    try:
        return int(str(raw).strip()) if raw is not None else None
    except ValueError:
        return None


def _read_limited(response: Any, max_bytes: int) -> bytes:
    declared = _content_length(getattr(response, "headers", None))
    if declared is not None and declared > max_bytes:
        raise RefetchError("too_large", f"Content-Length {declared} exceeds {max_bytes}")
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = response.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise RefetchError("too_large", f"Download exceeded {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _robots_for_origin(
    url: str,
    *,
    timeout: int,
    opener: Callable[..., Any],
    cache: Dict[str, Optional[RobotFileParser]],
) -> Optional[RobotFileParser]:
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin in cache:
        return cache[origin]
    robots_url = urljoin(origin + "/", "robots.txt")
    try:
        request = Request(robots_url, headers=FETCH_HEADERS)
        with opener(request, timeout=timeout) as response:
            raw = _read_limited(response, MAX_ROBOTS_BYTES)
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(raw.decode("utf-8", errors="replace").splitlines())
        cache[origin] = parser
    except HTTPError as exc:
        if exc.code in (404, 410):
            parser = RobotFileParser()
            parser.set_url(robots_url)
            parser.parse([])
            cache[origin] = parser
        else:
            cache[origin] = None
    except (URLError, TimeoutError, OSError, RefetchError):
        cache[origin] = None
    return cache[origin]


def _robots_allowed(
    url: str,
    *,
    timeout: int,
    opener: Callable[..., Any],
    cache: Dict[str, Optional[RobotFileParser]],
) -> Tuple[bool, str]:
    parser = _robots_for_origin(url, timeout=timeout, opener=opener, cache=cache)
    if parser is None:
        return False, "robots_unavailable"
    try:
        return bool(parser.can_fetch(USER_AGENT, url)), ROBOTS_DISALLOWED
    except Exception:  # noqa: BLE001
        return False, "robots_unavailable"


def _safe_work_url(url: str) -> str:
    """Validate an untrusted URL from state before making a network request."""
    try:
        site_for_url(url)
    except LifecycleError as exc:
        raise RefetchError("unsafe_url", str(exc)) from exc
    return url


def _is_pending_state(item: Dict[str, Any]) -> bool:
    return item.get("state") in {"pending", "retryable_error"}


def _target_path(crawled_dir: str | Path, site: str, filename: str) -> Path:
    if (
        not isinstance(filename, str)
        or not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
        or any(ord(char) < 32 for char in filename)
    ):
        raise RefetchError("unsafe_filename", f"unsafe filename: {filename!r}")
    return Path(crawled_dir) / site / filename


def _missing_pending_items(
    state: Dict[str, Any], crawled_dir: str | Path
) -> Tuple[List[Dict[str, Any]], int]:
    missing: List[Dict[str, Any]] = []
    present = 0
    site = state["scope"]["site"]
    for item in sorted(state["work"]["items"].values(), key=lambda value: value["url"]):
        if not _is_pending_state(item):
            continue
        path = _target_path(crawled_dir, site, item["filename"])
        if path.is_file():
            present += 1
        else:
            missing.append(item)
    return missing, present


def refetch_missing_inputs(
    state: Dict[str, Any],
    crawled_dir: str | Path,
    *,
    limit: Optional[int] = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    delay_seconds: float = DEFAULT_DELAY_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener: Optional[Callable[..., Any]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Refetch up to *limit* missing pending PDFs into *crawled_dir*.

    Returns a machine-readable summary.  Changed bytes are added to
    ``observations`` and are not written to disk; the caller records them into
    the durable state for a fresh crawl.
    """
    validate_state(state)
    if opener is None:
        opener = urlopen
    if sleep is None:
        sleep = time.sleep
    site = state["scope"]["site"]
    if limit is None:
        limit = int(state["limits"].get("batch_pdf_limit") or 200)
    limit = max(0, int(limit))
    missing, already_present = _missing_pending_items(state, crawled_dir)
    selected = missing[:limit]
    timestamp = _now_iso(now)
    results: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []
    robots_cache: Dict[str, Optional[RobotFileParser]] = {}
    downloaded = 0
    failed = 0

    for index, item in enumerate(selected):
        url = item["url"]
        try:
            _safe_work_url(url)
            path = _target_path(crawled_dir, site, item["filename"])
            content = item.get("content") or {}
            expected_sha = content.get("sha256")
            expected_md5 = content.get("md5")
            if not expected_sha and not expected_md5:
                raise RefetchError("missing_content_hash")
            if index and delay_seconds > 0:
                sleep(float(delay_seconds))
            allowed, robots_reason = _robots_allowed(
                url, timeout=timeout, opener=opener, cache=robots_cache
            )
            if not allowed:
                raise RefetchError(robots_reason)
            request = Request(url, headers=FETCH_HEADERS)
            try:
                with opener(request, timeout=timeout) as response:
                    final_url = response.geturl() if hasattr(response, "geturl") else url
                    if final_url != url:
                        _safe_work_url(final_url)
                        allowed_final, final_reason = _robots_allowed(
                            final_url,
                            timeout=timeout,
                            opener=opener,
                            cache=robots_cache,
                        )
                        if not allowed_final:
                            raise RefetchError(final_reason)
                    content_type = _content_type(getattr(response, "headers", None))
                    if content_type in {"text/html", "application/xhtml+xml"}:
                        raise RefetchError("not_a_pdf_response", content_type)
                    data = _read_limited(response, max_bytes)
            except HTTPError as exc:
                raise RefetchError(f"http_{exc.code}", str(exc)) from exc
            except (URLError, TimeoutError, OSError) as exc:
                raise RefetchError("download_failed", str(exc)) from exc

            actual_sha = hashlib.sha256(data).hexdigest()
            actual_md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
            if (expected_sha and actual_sha != expected_sha) or (
                expected_md5 and actual_md5 != expected_md5
            ):
                observations.append(
                    {
                        "url": url,
                        "sha256": actual_sha,
                        "md5": actual_md5,
                        "observed_at": timestamp,
                    }
                )
                raise RefetchError("content_changed")
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f".{path.name}.{os.getpid()}.part")
            temp.write_bytes(data)
            os.replace(temp, path)
            downloaded += 1
            results.append(
                {"url": url, "status": "downloaded", "sha256": actual_sha, "md5": actual_md5}
            )
        except RefetchError as exc:
            failed += 1
            results.append({"url": url, "status": "failed", "reason": exc.reason, "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            failed += 1
            results.append(
                {"url": url, "status": "failed", "reason": "unexpected_error", "message": str(exc)}
            )

    missing_after, present_after = _missing_pending_items(state, crawled_dir)
    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": state["scan_id"],
        "generated_at": timestamp,
        "limit": limit,
        "missing_before": len(missing),
        "already_present": already_present,
        "selected": len(selected),
        "downloaded": downloaded,
        "failed": failed,
        "missing_after": len(missing_after),
        "pending_present_after": present_after,
        "inputs_available": len(missing_after) == 0,
        "observations": observations,
        "results": results,
    }


def record_robots_blocks(
    manifest_path: str | Path, state: Dict[str, Any], results: Sequence[Dict[str, Any]]
) -> int:
    """Mark files blocked by robots.txt as errors, and return how many there are."""
    blocked = [r["url"] for r in results if r.get("reason") == ROBOTS_DISALLOWED]
    if not blocked:
        return 0
    entries = load_manifest(manifest_path)
    site = state["scope"]["site"]
    # mark_error() updates the entries in place.
    site_entries = [entry for entry in entries if entry.get("site") == site]
    for url in blocked:
        mark_error(
            site_entries,
            url,
            [
                "Could not be checked: the robots.txt file for this address does "
                "not allow the crawler to download it."
            ],
            crawler_version=state["profile"]["engine"],
            error_kind=ROBOTS_DISALLOWED,
            profile_fingerprint=state["profile"]["fingerprint"],
        )
    save_manifest(entries, manifest_path)
    return len(blocked)


def _write_report(path: Optional[str], payload: Dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _github_outputs(path: Optional[str], values: Dict[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            if isinstance(value, bool):
                value = "true" if value else "false"
            if value is not None and "\n" not in str(value) and "\r" not in str(value):
                handle.write(f"{key}={value}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default="reports/scan-state")
    parser.add_argument("--scan-id", required=True)
    parser.add_argument("--crawled-dir", default="crawled_files")
    parser.add_argument(
        "--manifest", default=None, help="Record files blocked by robots.txt here"
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--delay-seconds", type=float, default=DEFAULT_DELAY_SECONDS)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--worker-run-id", required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--expected-revision", type=int, default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument("--github-output", default=None)
    parser.add_argument("--now", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        state = load_state(args.state_dir, args.scan_id)
        if args.expected_revision is not None and int(args.expected_revision) != int(state["revision"]):
            raise LeaseConflict("expected revision does not match scan state")
        summary = refetch_missing_inputs(
            state,
            args.crawled_dir,
            limit=args.limit,
            timeout=args.timeout,
            delay_seconds=args.delay_seconds,
            max_bytes=args.max_bytes,
            now=args.now,
        )
        if summary["observations"]:
            state = record_content_observations(
                state,
                summary["observations"],
                worker_run_id=args.worker_run_id,
                attempt=args.attempt,
                expected_revision=args.expected_revision,
                now=args.now,
            )
            save_state(state, args.state_dir)
        if args.manifest:
            blocked = record_robots_blocks(args.manifest, state, summary["results"])
            print(f"Blocked by robots.txt, not retried: {blocked}")
        summary["state_revision"] = state["revision"]
        _write_report(args.report, summary)
        _github_outputs(
            args.github_output,
            {
                "revision": state["revision"],
                "downloaded": summary["downloaded"],
                "failed": summary["failed"],
                "missing_before": summary["missing_before"],
                "missing_after": summary["missing_after"],
                "inputs_available": summary["inputs_available"],
            },
        )
        print(
            f"Targeted refetch for {args.scan_id}: downloaded={summary['downloaded']} "
            f"failed={summary['failed']} missing_after={summary['missing_after']}"
        )
        return 0
    except (StateError, LeaseConflict) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
