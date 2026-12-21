#!/usr/bin/env python3
"""Reuse compatible analysed results across URLs/sites within a manifest.

A result is reusable only when:

* the content hash matches (SHA-256 preferred; a legacy MD5-only item is
  explicitly labelled and allowed when no SHA-256 is available), and
* the donor analysis was produced by the same engine/veraPDF/rules profile
  fingerprint.

Legacy results without a profile fingerprint remain readable but are never
treated as cache-compatible.  Results are copied as a new observation with a
``reused_from`` provenance record; the donor entry is left untouched.
"""

# The URL-derived DocCategory helper lives in pdf_analyser; importing it here
# lazily avoids a module cycle.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

try:
    from manifest import get_engine_analysis, load_manifest, save_manifest
    from scan_lifecycle import scan_id_for_request, validate_request
    from scan_state import StateError, load_state, profile_for_request, validate_state
except ImportError:  # pragma: no cover - package imports
    from scripts.manifest import get_engine_analysis, load_manifest, save_manifest
    from scripts.scan_lifecycle import scan_id_for_request, validate_request
    from scripts.scan_state import (
        StateError,
        load_state,
        profile_for_request,
        validate_state,
    )


SCHEMA_VERSION = 1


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


def _doc_category(
    report: Dict[str, Any], target: Dict[str, Any]
) -> None:
    """Recompute URL-derived metadata instead of copying it from a donor."""
    try:
        from pdf_analyser import classify_document_category
    except Exception:  # noqa: BLE001
        report.pop("DocCategory", None)
        return
    category = classify_document_category(
        str(target.get("url", "")),
        str(target.get("filename", "")),
        str(target.get("link_text", "")),
    )
    if category is None:
        report.pop("DocCategory", None)
    else:
        report["DocCategory"] = category


def _donor_index(
    entries: Sequence[Dict[str, Any]],
    engine: str,
    profile_fingerprint: str,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    by_sha: Dict[str, Dict[str, Any]] = {}
    by_md5: Dict[str, Dict[str, Any]] = {}
    for entry in sorted(entries, key=lambda value: str(value.get("url", ""))):
        analysis = get_engine_analysis(entry, engine)
        if analysis.get("status") != "analysed":
            continue
        if analysis.get("profile_fingerprint") != profile_fingerprint:
            continue
        if not isinstance(analysis.get("report"), dict):
            continue
        donor = {
            "url": entry.get("url", ""),
            "analysis": analysis,
            "entry": entry,
        }
        if entry.get("file_hash"):
            by_sha.setdefault(str(entry["file_hash"]), donor)
        if entry.get("md5"):
            by_md5.setdefault(str(entry["md5"]), donor)
    return by_sha, by_md5


def apply_cached_results(
    entries: Sequence[Dict[str, Any]],
    state: Dict[str, Any],
    request: Dict[str, Any],
    *,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Copy compatible analysed results to pending targets in *state*.

    Mutates the target entries (and nested report dicts) in *entries*.
    """
    request = validate_request(request)
    validate_state(state)
    if state.get("scan_id") != scan_id_for_request(request):
        raise StateError("scan state scan_id does not match request")
    if state.get("issue_number") != request.get("issue_number"):
        raise StateError("scan state issue_number does not match request")
    if state.get("crawl_run_id") != request["crawl_run_id"]:
        raise StateError("scan state crawl_run_id does not match request")

    engine = request["crawler_version"]
    profile = profile_for_request(request)
    profile_fp = profile["fingerprint"]
    timestamp = _now_iso(now)
    report: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "scan_id": state["scan_id"],
        "engine": engine,
        "profile_fingerprint": profile_fp,
        "state_profile_matches": state.get("profile", {}).get("fingerprint") == profile_fp,
        "examined": 0,
        "reused": 0,
        "skipped": [],
        "results": [],
    }
    if not report["state_profile_matches"]:
        report["skipped"].append(
            {"reason": "state_profile_mismatch", "count": state["work"]["counts"]["pending"]}
        )
        return report

    by_sha, by_md5 = _donor_index(entries, engine, profile_fp)
    target_by_key = {
        (str(entry.get("site", "")), str(entry.get("url", ""))): entry
        for entry in entries
    }
    site = state["scope"]["site"]

    for item in sorted(
        state["work"]["items"].values(), key=lambda value: str(value.get("url", ""))
    ):
        if item.get("state") not in {"pending", "retryable_error"}:
            continue
        report["examined"] += 1
        target = target_by_key.get((site, str(item["url"])))
        if target is None:
            report["skipped"].append({"url": item["url"], "reason": "target_not_in_manifest"})
            continue
        current = get_engine_analysis(target, engine)
        if current.get("status") == "analysed":
            report["skipped"].append({"url": item["url"], "reason": "already_analysed"})
            continue
        content = item.get("content") or {}
        donor = None
        hash_kind = ""
        digest = ""
        if content.get("sha256"):
            digest = str(content["sha256"])
            hash_kind = "sha256"
            donor = by_sha.get(digest)
        elif content.get("md5"):
            digest = str(content["md5"])
            hash_kind = "md5"
            donor = by_md5.get(digest)
        if donor is None:
            report["skipped"].append(
                {
                    "url": item["url"],
                    "reason": "no_compatible_profile_and_hash_match",
                    "hash_kind": hash_kind,
                    "content_hash": digest,
                }
            )
            continue

        copied = copy.deepcopy(donor["analysis"])
        copied_report = copy.deepcopy(copied.get("report") or {})
        if not isinstance(copied_report, dict):
            report["skipped"].append({"url": item["url"], "reason": "donor_report_invalid"})
            continue
        _doc_category(copied_report, target)
        copied["report"] = copied_report
        copied["profile_fingerprint"] = profile_fp
        copied["reused_from"] = {
            "url": donor["url"],
            "hash_kind": hash_kind,
            "content_hash": digest,
            "profile_fingerprint": profile_fp,
            "reused_at": timestamp,
        }
        analyses = target.get("analyses")
        if not isinstance(analyses, dict):
            analyses = {}
            target["analyses"] = analyses
        analyses[engine] = copied
        target["status"] = "analysed"
        target["report"] = copied_report
        target["errors"] = copied.get("errors") or []
        report["reused"] += 1
        report["results"].append(
            {
                "url": item["url"],
                "donor_url": donor["url"],
                "hash_kind": hash_kind,
                "content_hash": digest,
                "profile_fingerprint": profile_fp,
            }
        )
    return report


def _write_json(path: Optional[str], payload: Dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--state-dir", default="reports/scan-state")
    parser.add_argument("--scan-id", required=True)
    parser.add_argument("--report", default=None)
    parser.add_argument("--now", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        request = validate_request(json.loads(Path(args.request).read_text(encoding="utf-8")))
        state = load_state(args.state_dir, args.scan_id)
        entries = load_manifest(args.manifest)
        report = apply_cached_results(entries, state, request, now=args.now)
        if report["reused"]:
            save_manifest(entries, args.manifest)
        _write_json(args.report, report)
        print(
            f"Cache reuse for {state['scan_id']}: examined={report['examined']} "
            f"reused={report['reused']} skipped={len(report['skipped'])}"
        )
        return 0
    except (StateError, ValueError) as exc:
        print(f"::error::Cache reuse failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
