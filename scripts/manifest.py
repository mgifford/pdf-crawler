"""
Manifest management for the PDF crawler.

The manifest is a YAML file that keeps track of every PDF discovered across
crawl runs.  Each entry records:

  url      – the canonical URL where the file was found
  md5      – MD5 hash of the file contents (used to detect changed files)
  filename – local filename (basename only, no directory)
  site     – originating domain
  crawled_at – ISO-8601 timestamp of the crawl that first found this file
  status   – "pending" | "analysed" | "error"
  report   – nested mapping of accessibility check results (filled by analyser)
  errors   – list of human-readable error strings (filled by analyser)

The manifest is stored at ``reports/manifest.yaml`` by default.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


DEFAULT_MANIFEST_PATH = Path("reports") / "manifest.yaml"

# A PDF that fails this many times in one scan is not tried again.
MAX_DOCUMENT_ATTEMPTS = 2

# Error kind for a file that cannot be read as a PDF, so was not checked.
UNREADABLE_FILE = "unreadable_file"

# Error kind for a file that robots.txt does not allow the crawler to download.
ROBOTS_DISALLOWED = "robots_disallowed"


# The manifest is tens of megabytes, so use libyaml when PyYAML was built with it.
_SafeLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_SafeDumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


class _NoAliasDumper(_SafeDumper):
    """YAML dumper that never emits anchors/aliases."""

    def ignore_aliases(self, data):  # type: ignore[override]
        return True


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

def _md5(path: str | Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _legacy_original_analysed(entry: Dict[str, Any]) -> bool:
    """Return True when legacy top-level fields indicate an analysed result.

    Older manifest entries store status/report/errors only at the top level.
    During migration to engine-specific analyses, treat that state as analysed
    for the original engine so unchanged files are not rescanned.
    """
    return entry.get("status") == "analysed"


def get_engine_analysis(
    entry: Dict[str, Any], crawler_version: str = "original"
) -> Dict[str, Any]:
    """Return only the requested engine's analysis state.

    Legacy entries with no engine map hold top-level results for the original
    engine only.  A missing bloom result, or a missing engine inside an
    existing map, must not inherit another engine's top-level report.
    """
    analyses = entry.get("analyses")
    if isinstance(analyses, dict) and analyses:
        engine_data = analyses.get(crawler_version)
        if not isinstance(engine_data, dict):
            return {"status": "pending", "report": None, "errors": []}
        if (
            crawler_version == "original"
            and set(analyses.keys()) == {"original"}
            and engine_data.get("status") in (None, "pending")
            and _legacy_original_analysed(entry)
        ):
            return {
                **engine_data,
                "status": "analysed",
                "report": entry.get("report"),
                "errors": entry.get("errors") or [],
            }
        return engine_data
    if crawler_version == "original":
        return {
            "status": entry.get("status") or "pending",
            "report": entry.get("report"),
            "errors": entry.get("errors") or [],
        }
    return {"status": "pending", "report": None, "errors": []}


def _rewrite_duplicate_anchors(raw_yaml: str) -> tuple[str, bool]:
    """Rewrite duplicate ``&idNNN`` anchors to unique names in a single pass.

    PyYAML-generated aliases use identifiers like ``id001``.  If two YAML
    fragments with the same anchor names are accidentally concatenated,
    ``yaml.safe_load`` raises ``ComposerError`` for duplicate anchors.
    """

    token_re = re.compile(r"([&*])(id\d+)")
    seen_counts: Dict[str, int] = {}
    current_anchor_name: Dict[str, str] = {}
    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        token_type, name = match.groups()
        if token_type == "&":
            count = seen_counts.get(name, 0) + 1
            seen_counts[name] = count
            new_name = name if count == 1 else f"{name}_dup{count - 1}"
            current_anchor_name[name] = new_name
            if new_name != name:
                changed = True
            return f"&{new_name}"

        resolved = current_anchor_name.get(name, name)
        if resolved != name:
            changed = True
        return f"*{resolved}"

    rewritten = token_re.sub(_replace, raw_yaml)
    return rewritten, changed


def unreadable_errors(detail: str) -> List[str]:
    """Return the error text for a file that could not be read as a PDF."""
    return [
        "Could not be checked: the file could not be read. It may be damaged, "
        f"password protected or not a PDF. ({detail or 'no details'})"
    ]


def _correct_unreadable_results(entries: List[Dict[str, Any]]) -> None:
    """Turn unreadable files that older versions saved as analysed into errors."""
    for entry in entries:
        analyses = entry.get("analyses")
        records = list(analyses.values()) if isinstance(analyses, dict) else []
        for record in [entry, *records]:
            if not isinstance(record, dict) or record.get("status") != "analysed":
                continue
            if not (record.get("report") or {}).get("BrokenFile"):
                continue
            detail = "; ".join(str(error) for error in record.get("errors") or [])
            record["status"] = "error"
            record["report"] = None
            record["errors"] = unreadable_errors(detail)
            if record is not entry:
                record["error_kind"] = UNREADABLE_FILE
            elif not records:
                entry["analyses"] = {
                    "original": {
                        "status": "error",
                        "report": None,
                        "errors": list(record["errors"]),
                        "error_kind": UNREADABLE_FILE,
                    }
                }


def load_manifest(manifest_path: str | Path = DEFAULT_MANIFEST_PATH) -> List[Dict[str, Any]]:
    """Return the list of manifest entries, or an empty list if no file exists."""
    path = Path(manifest_path)
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as fh:
        raw_yaml = fh.read()
    try:
        data = yaml.load(raw_yaml, Loader=_SafeLoader)
    except yaml.composer.ComposerError as exc:
        if "duplicate anchor" not in str(exc):
            raise
        rewritten, changed = _rewrite_duplicate_anchors(raw_yaml)
        if not changed:
            raise
        # Self-heal malformed manifests so crawl/analyse can continue.
        path.write_text(rewritten, encoding="utf-8")
        data = yaml.load(rewritten, Loader=_SafeLoader)
    entries = data if isinstance(data, list) else []
    _correct_unreadable_results(entries)
    return entries


def save_manifest(
    entries: List[Dict[str, Any]],
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
) -> None:
    """Persist the manifest to disk."""
    path = Path(manifest_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        yaml.dump(
            entries,
            fh,
            allow_unicode=True,
            sort_keys=False,
            Dumper=_NoAliasDumper,
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_entry(
    url: str,
    local_path: str | Path,
    site: str,
    notes: str = "",
    link_text: str = "",
    crawler_version: str = "original",
) -> Dict[str, Any]:
    """Create a new manifest entry for *local_path*."""
    file_size_bytes = Path(local_path).stat().st_size
    entry: Dict[str, Any] = {
        "url": url,
        "md5": _md5(local_path),
        "file_hash": _sha256(local_path),
        "file_size_bytes": file_size_bytes,
        "filename": Path(local_path).name,
        "site": site,
        "crawled_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
        "report": None,
        "errors": [],
        "analyses": {
            crawler_version: {
                "status": "pending",
                "report": None,
                "errors": [],
                "analysed_at": None,
            }
        },
    }
    if notes:
        entry["notes"] = notes
    if link_text:
        entry["link_text"] = link_text
    return entry


def needs_analysis(
    entry: Dict[str, Any],
    local_path: str | Path,
    crawler_version: str = "original",
) -> bool:
    """Return True if *local_path* should be (re-)analysed.

    A file needs analysis when:
    - its status is "pending", or
    - the file exists on disk and its MD5 has changed since the last crawl.
    """
    engine_data = get_engine_analysis(entry, crawler_version)
    if engine_data.get("status") != "analysed":
        return True
    path = Path(local_path)
    if path.exists() and _md5(path) != entry.get("md5"):
        return True
    return False


def update_entry_from_file(
    entry: Dict[str, Any], local_path: str | Path
) -> Dict[str, Any]:
    """Refresh the MD5 and crawled_at fields when a file has been re-downloaded."""
    entry["md5"] = _md5(local_path)
    entry["file_hash"] = _sha256(local_path)
    entry["file_size_bytes"] = Path(local_path).stat().st_size
    entry["crawled_at"] = datetime.now(timezone.utc).isoformat()
    entry["status"] = "pending"
    entry["report"] = None
    entry["errors"] = []
    entry["analyses"] = {}
    return entry


def upsert_entry(
    entries: List[Dict[str, Any]],
    url: str,
    local_path: str | Path,
    site: str,
    notes: str = "",
    link_text: str = "",
    crawler_version: str = "original",
) -> tuple[List[Dict[str, Any]], bool]:
    """Add or update the manifest entry for *url*.

    Returns the updated list and a boolean indicating whether the file needs
    to be analysed (True) or can be skipped (False).
    """
    for entry in entries:
        if entry.get("url") == url:
            entry["file_size_bytes"] = Path(local_path).stat().st_size
            new_md5 = _md5(local_path)
            if new_md5 != entry.get("md5"):
                # File has changed – reset for re-analysis
                update_entry_from_file(entry, local_path)
                entry.setdefault("analyses", {})[crawler_version] = {
                    "status": "pending",
                    "report": None,
                    "errors": [],
                    "analysed_at": None,
                }
                if notes:
                    entry["notes"] = notes
                if link_text:
                    entry["link_text"] = link_text
                return entries, True
            # File unchanged – only skip if it has already been successfully
            # analysed.  If the status is 'pending' or 'error', we still need
            # to (re-)analyse it even though the content has not changed.
            had_analyses = isinstance(entry.get("analyses"), dict) and bool(
                entry.get("analyses")
            )
            analyses = entry.setdefault("analyses", {})
            engine_data = analyses.get(crawler_version)
            if engine_data is None:
                if (
                    not had_analyses
                    and crawler_version == "original"
                    and _legacy_original_analysed(entry)
                ):
                    analyses[crawler_version] = {
                        "status": "analysed",
                        "report": entry.get("report"),
                        "errors": entry.get("errors") or [],
                        "analysed_at": None,
                    }
                    needs_scan = False
                else:
                    analyses[crawler_version] = {
                        "status": "pending",
                        "report": None,
                        "errors": [],
                        "analysed_at": None,
                    }
                    entry["status"] = "pending"
                    entry["report"] = None
                    entry["errors"] = []
                    needs_scan = True
            else:
                if (
                    crawler_version == "original"
                    and set(analyses.keys()) == {"original"}
                    and engine_data.get("status") in (None, "pending")
                    and _legacy_original_analysed(entry)
                ):
                    engine_data["status"] = "analysed"
                    engine_data["report"] = entry.get("report")
                    engine_data["errors"] = entry.get("errors") or []
                needs_scan = engine_data.get("status") != "analysed"
                if needs_scan:
                    engine_data["status"] = "pending"
                    engine_data["report"] = None
                    engine_data["errors"] = []
                    engine_data["analysed_at"] = None
                    # A new scan may use a newer checker, so allow new attempts.
                    engine_data.pop("attempts", None)
                    engine_data.pop("error_kind", None)
                    entry["status"] = "pending"
                    entry["report"] = None
                    entry["errors"] = []
            if notes:
                entry["notes"] = notes
            if link_text:
                entry["link_text"] = link_text
            return entries, needs_scan

    # Brand-new entry
    entries.append(
        build_entry(
            url,
            local_path,
            site,
            notes=notes,
            link_text=link_text,
            crawler_version=crawler_version,
        )
    )
    return entries, True


def mark_analysed(
    entries: List[Dict[str, Any]],
    url: str,
    report: Dict[str, Any],
    errors: Optional[List[str]] = None,
    crawler_version: str = "original",
    profile_fingerprint: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Record analysis results for *url* in the manifest."""
    for entry in entries:
        if entry.get("url") == url:
            entry["status"] = "analysed"
            entry["report"] = report
            entry["errors"] = errors or []
            analyses = entry.setdefault("analyses", {})
            engine_record: Dict[str, Any] = {
                "status": "analysed",
                "report": report,
                "errors": errors or [],
                "analysed_at": datetime.now(timezone.utc).isoformat(),
            }
            if profile_fingerprint:
                engine_record["profile_fingerprint"] = profile_fingerprint
            analyses[crawler_version] = engine_record
            return entries
    return entries


def mark_error(
    entries: List[Dict[str, Any]],
    url: str,
    errors: List[str],
    crawler_version: str = "original",
    error_kind: Optional[str] = None,
    profile_fingerprint: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Record analysis failure for *url*."""
    for entry in entries:
        if entry.get("url") == url:
            entry["status"] = "error"
            entry["errors"] = errors
            analyses = entry.setdefault("analyses", {})
            engine_record: Dict[str, Any] = {
                "status": "error",
                "attempts": failed_attempts(entry, crawler_version) + 1,
                "report": None,
                "errors": errors,
                "analysed_at": datetime.now(timezone.utc).isoformat(),
            }
            if error_kind:
                engine_record["error_kind"] = error_kind
            if profile_fingerprint:
                engine_record["profile_fingerprint"] = profile_fingerprint
            analyses[crawler_version] = engine_record
            return entries
    return entries


def failed_attempts(entry: Dict[str, Any], crawler_version: str = "original") -> int:
    """Return how many times this file's analysis has failed in this scan."""
    engine_data = get_engine_analysis(entry, crawler_version)
    if engine_data.get("status") != "error":
        return 0
    return int(engine_data.get("attempts") or 0)


def pending_entries(
    entries: List[Dict[str, Any]],
    crawler_version: str = "original",
) -> List[Dict[str, Any]]:
    """Return entries pending for *crawler_version*."""
    return [
        entry
        for entry in entries
        if get_engine_analysis(entry, crawler_version).get("status") != "analysed"
    ]
