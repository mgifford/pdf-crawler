#!/usr/bin/env python3
"""Compare two saved scan reports without claiming changes that were not observed.

The comparison keeps three questions separate:

* discovery — which URLs were observed in each saved report;
* content — whether the bytes at a shared URL were unchanged, changed, or unknown;
* accessibility — outcome transitions only for matched, content-identical pairs
  with the same engine and an identical known profile fingerprint.

It reads report JSON only and never crawls, posts, mutates a manifest, or
creates a workflow run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

SCHEMA_VERSION = 1


def _canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def _entries_by_url(report: Dict[str, Any], site: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    entries: Dict[str, Dict[str, Any]] = {}
    for entry in report.get("files") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            continue
        if site and entry.get("site") != site:
            continue
        entries.setdefault(_canonical_url(entry["url"]), entry)
    return entries


def _entry_status(entry: Dict[str, Any]) -> str:
    return str(entry.get("engine_status") or entry.get("status") or "unknown")


def _entry_engine(entry: Dict[str, Any]) -> Optional[str]:
    return entry.get("engine") if isinstance(entry.get("engine"), str) else None


def _profile(entry: Dict[str, Any]) -> Optional[str]:
    engine = _entry_engine(entry)
    analyses = entry.get("analyses")
    if engine and isinstance(analyses, dict):
        engine_data = analyses.get(engine)
        if isinstance(engine_data, dict) and engine_data.get("profile_fingerprint"):
            return str(engine_data["profile_fingerprint"])
    if entry.get("profile_fingerprint"):
        return str(entry["profile_fingerprint"])
    return None


def _outcome(entry: Dict[str, Any]) -> Optional[str]:
    if _entry_status(entry) != "analysed":
        return None
    report = entry.get("report")
    if not isinstance(report, dict):
        return None
    return (
        "no_automated_issues_detected"
        if report.get("Accessible") is True
        else "automated_issues_detected"
    )


def _content_state(before: Dict[str, Any], after: Dict[str, Any]) -> str:
    before_sha = before.get("file_hash")
    after_sha = after.get("file_hash")
    if before_sha and after_sha:
        return "unchanged" if before_sha == after_sha else "changed"
    before_md5 = before.get("md5")
    after_md5 = after.get("md5")
    if before_md5 and after_md5:
        return (
            "unchanged_legacy_md5"
            if before_md5 == after_md5
            else "changed_legacy_md5"
        )
    return "unknown"


def _report_meta(report: Dict[str, Any], label: str) -> Dict[str, Any]:
    files = report.get("files") or []
    sites = sorted({str(e.get("site")) for e in files if e.get("site")})
    engines = sorted(
        {str(e.get("engine")) for e in files if isinstance(e.get("engine"), str)}
    )
    scan = report.get("scan") if isinstance(report.get("scan"), dict) else {}
    profiles = sorted(
        {profile for entry in files if isinstance(entry, dict) and (profile := _profile(entry))}
    )
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    return {
        "label": label,
        "scan_id": scan.get("id"),
        "declared_site": scan.get("site"),
        "declared_engine": scan.get("engine"),
        "sites": sites,
        "engines": engines,
        "generated_at": summary.get("generated_at"),
        "files_observed": len(files),
        "analysed": sum(1 for e in files if isinstance(e, dict) and _entry_status(e) == "analysed"),
        "not_analysed": sum(
            1 for e in files if isinstance(e, dict) and _entry_status(e) != "analysed"
        ),
        "profile_fingerprints": profiles,
    }


def _source_digest(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def compare_reports(
    before: Dict[str, Any],
    after: Dict[str, Any],
    *,
    before_label: str = "before",
    after_label: str = "after",
    before_source: Optional[str] = None,
    after_source: Optional[str] = None,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a three-dimensional comparison of two saved-report dictionaries."""
    before_meta = _report_meta(before, before_label)
    after_meta = _report_meta(after, after_label)
    before_entries = _entries_by_url(before, before_meta["declared_site"])
    after_entries = _entries_by_url(after, after_meta["declared_site"])
    before_urls = set(before_entries)
    after_urls = set(after_entries)
    common_urls = sorted(before_urls & after_urls)
    newly_observed = sorted(after_urls - before_urls)
    no_longer_observed = sorted(before_urls - after_urls)

    changed: List[Dict[str, Any]] = []
    unchanged = 0
    unchanged_legacy = 0
    unknown_content = 0
    changed_legacy = 0
    for url in common_urls:
        before_entry = before_entries[url]
        after_entry = after_entries[url]
        state = _content_state(before_entry, after_entry)
        if state == "changed":
            changed.append(
                {
                    "url": before_entry.get("url"),
                    "before_sha256": before_entry.get("file_hash"),
                    "after_sha256": after_entry.get("file_hash"),
                }
            )
        elif state == "changed_legacy_md5":
            changed_legacy += 1
        elif state == "unchanged":
            unchanged += 1
        elif state == "unchanged_legacy_md5":
            unchanged_legacy += 1
        else:
            unknown_content += 1

    transitions: Counter[str] = Counter()
    reason_counts: Counter[str] = Counter()
    for url in common_urls:
        before_entry = before_entries[url]
        after_entry = after_entries[url]
        if _content_state(before_entry, after_entry) not in {
            "unchanged",
            "unchanged_legacy_md5",
        }:
            reason_counts["content_not_same"] += 1
            continue
        if _entry_engine(before_entry) != _entry_engine(after_entry):
            reason_counts["engine_mismatch"] += 1
            continue
        before_profile = _profile(before_entry)
        after_profile = _profile(after_entry)
        if not before_profile or not after_profile:
            reason_counts["profile_unknown"] += 1
            continue
        if before_profile != after_profile:
            reason_counts["profile_mismatch"] += 1
            continue
        before_outcome = _outcome(before_entry)
        after_outcome = _outcome(after_entry)
        if before_outcome is None and after_outcome is None:
            transitions["still_not_evaluated"] += 1
        elif before_outcome is None:
            transitions[
                "newly_verified_findings"
                if after_outcome == "automated_issues_detected"
                else "newly_verified_no_issues"
            ] += 1
        elif after_outcome is None:
            transitions["lost_coverage"] += 1
        elif before_outcome == after_outcome:
            transitions[
                "persistent_findings"
                if after_outcome == "automated_issues_detected"
                else "persistent_no_issues"
            ] += 1
        elif after_outcome == "automated_issues_detected":
            transitions["new_findings"] += 1
        else:
            transitions["resolved"] += 1

    comparable = sum(transitions.values())
    warnings: List[str] = []
    if not before_meta["scan_id"] or not after_meta["scan_id"]:
        warnings.append(
            "At least one report has no scan ID; generation identity is incomplete, so this is an offline observation comparison."
        )
    if before_meta["declared_site"] and after_meta["declared_site"]:
        if before_meta["declared_site"] != after_meta["declared_site"]:
            warnings.append("The reports declare different sites.")
    if before_meta["declared_engine"] and after_meta["declared_engine"]:
        if before_meta["declared_engine"] != after_meta["declared_engine"]:
            warnings.append("The reports declare different engines.")
    if len(newly_observed) or len(no_longer_observed):
        warnings.append(
            "Discovery differences describe observation coverage only: absence is not proof of deletion and presence is not proof of publication."
        )
    if reason_counts["profile_unknown"]:
        warnings.append(
            "Accessibility comparison is limited: matched legacy records have no profile fingerprints, so compatible checks cannot be established."
        )
    if reason_counts["profile_mismatch"]:
        warnings.append("Matched records have different checker profile fingerprints.")
    if reason_counts["engine_mismatch"]:
        warnings.append("Matched records were evaluated by different engines.")
    if reason_counts["content_not_same"]:
        warnings.append(
            "Matched URLs with changed or unknown content were excluded from accessibility comparisons."
        )
    if comparable == 0:
        warnings.append("No comparable accessibility pairs were available.")

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now or datetime.now(timezone.utc).isoformat(),
        "before": {**before_meta, "source_sha256": _source_digest(before_source)},
        "after": {**after_meta, "source_sha256": _source_digest(after_source)},
        "discovery": {
            "observed_before": len(before_urls),
            "observed_after": len(after_urls),
            "common_urls": len(common_urls),
            "newly_observed": len(newly_observed),
            "no_longer_observed": len(no_longer_observed),
            "observed_again": None,
            "observed_again_note": "Requires an intermediate snapshot; not inferred from two reports.",
            "newly_observed_sample": newly_observed[:20],
            "no_longer_observed_sample": no_longer_observed[:20],
        },
        "content": {
            "common_urls": len(common_urls),
            "unchanged": unchanged,
            "changed": len(changed),
            "changed_legacy_md5": changed_legacy,
            "unchanged_legacy_md5": unchanged_legacy,
            "unknown": unknown_content,
            "changes": changed,
        },
        "accessibility": {
            "comparable_pairs": comparable,
            "not_comparable_reasons": dict(sorted(reason_counts.items())),
            "transitions": dict(sorted(transitions.items())),
            "not_evaluated_after": sum(
                1 for e in after_entries.values() if _entry_status(e) != "analysed"
            ),
            "not_evaluated_before": sum(
                1 for e in before_entries.values() if _entry_status(e) != "analysed"
            ),
            "note": (
                "Only matched URLs with same content, the same engine, identical known profile fingerprints, "
                "and readable results contribute to outcome transitions. Error/not-evaluated to finding is newly verified, never called a regression."
            ),
        },
        "warnings": warnings,
    }


def render_markdown(result: Dict[str, Any]) -> str:
    before = result["before"]
    after = result["after"]
    discovery = result["discovery"]
    content = result["content"]
    accessibility = result["accessibility"]
    lines = [
        "# Coverage-aware scan comparison",
        "",
        f"Generated: `{result['generated_at']}`",
        "",
        f"**Before:** {before['label']} — {before['files_observed']} observed records "
        f"({before['analysed']} analysed); report `{before.get('scan_id') or 'no scan ID'}`",
        f"**After:** {after['label']} — {after['files_observed']} observed records "
        f"({after['analysed']} analysed); report `{after.get('scan_id') or 'no scan ID'}`",
        "",
        "## Discovery (observation, not publication history)",
        "",
        "| Measure | Count |",
        "| --- | ---: |",
        f"| Observed before | {discovery['observed_before']} |",
        f"| Observed after | {discovery['observed_after']} |",
        f"| Common URLs | {discovery['common_urls']} |",
        f"| Newly observed | {discovery['newly_observed']} |",
        f"| No longer observed | {discovery['no_longer_observed']} |",
        "| Observed again | not assessable from two reports |",
        "",
        "A newly observed URL is only newly observed in this comparison; it is not proof that it was published between scans.",
        "",
        "## Content at shared URLs",
        "",
        "| Content state | Count |",
        "| --- | ---: |",
        f"| Unchanged (SHA-256) | {content['unchanged']} |",
        f"| Changed (SHA-256) | {content['changed']} |",
        f"| Unchanged (legacy MD5 only) | {content['unchanged_legacy_md5']} |",
        f"| Changed (legacy MD5 only) | {content['changed_legacy_md5']} |",
        f"| Unknown | {content['unknown']} |",
        "",
    ]
    if content["changes"]:
        lines += [
            "Changed content:",
            "",
            *[
                f"- {item['url']} — `{item['before_sha256'][:16]}…` → `{item['after_sha256'][:16]}…`"
                for item in content["changes"]
            ],
            "",
        ]
    lines += [
        "## Accessibility outcomes",
        "",
        f"**Comparable pairs:** {accessibility['comparable_pairs']}",
        "",
        "| Outcome transition | Count |",
        "| --- | ---: |",
    ]
    transitions = accessibility["transitions"]
    for key in (
        "resolved",
        "new_findings",
        "persistent_findings",
        "persistent_no_issues",
        "newly_verified_findings",
        "newly_verified_no_issues",
        "lost_coverage",
        "still_not_evaluated",
    ):
        if key in transitions:
            lines.append(f"| {key.replace('_', ' ')} | {transitions[key]} |")
    lines += [
        "",
        "Not comparable reasons: "
        + (
            ", ".join(f"{key.replace('_', ' ')}: {value}" for key, value in accessibility["not_comparable_reasons"].items())
            or "none"
        ),
        "",
    ]
    if result.get("warnings"):
        lines += ["## Limitations", ""] + [f"- {warning}" for warning in result["warnings"]] + [""]
    return "\n".join(lines).rstrip() + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, help="Path to the earlier report JSON")
    parser.add_argument("--after", required=True, help="Path to the later report JSON")
    parser.add_argument("--before-label", default="before")
    parser.add_argument("--after-label", default="after")
    parser.add_argument("--output-json", required=True)
    parser.add_argument("--output-md", required=True)
    parser.add_argument("--now", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    after = json.loads(Path(args.after).read_text(encoding="utf-8"))
    result = compare_reports(
        before,
        after,
        before_label=args.before_label,
        after_label=args.after_label,
        before_source=args.before,
        after_source=args.after,
        now=args.now,
    )
    json_path = Path(args.output_json)
    md_path = Path(args.output_md)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(result), encoding="utf-8")
    print(f"Wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
