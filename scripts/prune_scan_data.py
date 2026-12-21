#!/usr/bin/env python3
"""Prune archived per-scan report data older than the retention window.

The durable long-term record for a scan is its issue/queue trail.  Archived
HTML/JSON report copies are temporary working data and are removed after the
default seven-day window.  This helper is dry-run by default and only removes
top-level dated archive paths below the archive root plus their index entries;
manifest and current report files are never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_ARCHIVE_ROOT = "docs/reports"
DEFAULT_ARCHIVE_INDEX = "docs/reports/index.json"
DEFAULT_RETENTION_DAYS = 7
ARCHIVE_DATE_RE = re.compile(
    r"^(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})_"
    r"(?P<hour>[0-9]{2})-(?P<minute>[0-9]{2})-(?P<second>[0-9]{2})-(?P<millis>[0-9]{3})_"
)


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _path_timestamp(path: Path) -> Optional[datetime]:
    match = ARCHIVE_DATE_RE.match(path.name)
    if not match:
        return None
    try:
        return datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
            int(match.group("millis")) * 1000,
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None


def _entry_timestamp(entry: Dict[str, Any]) -> Optional[datetime]:
    parsed = _parse_timestamp(entry.get("date"))
    if parsed is not None:
        return parsed
    archive_file = entry.get("archive_file")
    if isinstance(archive_file, str):
        return _path_timestamp(Path(archive_file))
    return None


def _safe_child(root: Path, relative_name: Any) -> Optional[Path]:
    if not isinstance(relative_name, str) or not relative_name.strip():
        return None
    root = root.resolve()
    candidate = (root / relative_name).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _path_bytes(path: Path) -> int:
    if path.is_symlink():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for directory, _, filenames in os.walk(path):
        for filename in filenames:
            child = Path(directory) / filename
            try:
                total += child.stat().st_size
            except OSError:
                continue
    return total


def _load_index(index_path: Path) -> List[Dict[str, Any]]:
    value = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("archive index must be a JSON list of objects")
    return value


def plan_prune(
    archive_root: str | Path,
    archive_index: str | Path,
    *,
    days: int = DEFAULT_RETENTION_DAYS,
    now: Optional[datetime | str] = None,
) -> Dict[str, Any]:
    """Return a non-mutating purge plan for report archives older than *days*."""
    if days < 1:
        raise ValueError("days must be at least 1")
    root = Path(archive_root)
    index_path = Path(archive_index)
    if not root.is_dir():
        raise FileNotFoundError(f"archive root is not a directory: {root}")
    entries = _load_index(index_path)
    if now is None:
        current = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        current = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    else:
        parsed = _parse_timestamp(now)
        if parsed is None:
            raise ValueError("now must be an ISO timestamp")
        current = parsed
    cutoff = current - timedelta(days=days)

    removals: Dict[str, Dict[str, Any]] = {}
    kept_entries: List[Dict[str, Any]] = []
    removed_index_count = 0
    unreadable_entries = 0
    for entry in entries:
        stamp = _entry_timestamp(entry)
        if stamp is None:
            unreadable_entries += 1
            kept_entries.append(entry)
            continue
        if stamp >= cutoff:
            kept_entries.append(entry)
            continue
        removed_index_count += 1
        archive_file = entry.get("archive_file")
        if not isinstance(archive_file, str) or not archive_file:
            continue
        file_path = _safe_child(root, archive_file)
        directory_path = _safe_child(root, Path(archive_file).stem)
        for path in (file_path, directory_path):
            if path is None or not path.exists():
                continue
            rel = path.relative_to(root.resolve()).as_posix()
            removals[rel] = {
                "path": rel,
                "kind": "directory" if path.is_dir() else "file",
                "bytes": _path_bytes(path),
                "reason": "expired_indexed_archive",
            }

    # Remove old dated archives even when a stale index entry was already lost.
    for child in sorted(root.iterdir(), key=lambda value: value.name):
        stamp = _path_timestamp(child)
        if stamp is None or stamp >= cutoff:
            continue
        rel = child.name
        if rel not in removals:
            removals[rel] = {
                "path": rel,
                "kind": "directory" if child.is_dir() else "file",
                "bytes": _path_bytes(child),
                "reason": "expired_dated_archive",
            }

    return {
        "schema_version": 1,
        "generated_at": current.isoformat(),
        "cutoff": cutoff.isoformat(),
        "retention_days": days,
        "archive_root": str(root),
        "archive_index": str(index_path),
        "dry_run": True,
        "index_entries_before": len(entries),
        "index_entries_removed": removed_index_count,
        "index_entries_kept": len(kept_entries),
        "unreadable_index_entries_kept": unreadable_entries,
        "removals": [removals[key] for key in sorted(removals)],
        "file_count": sum(1 for item in removals.values() if item["kind"] == "file"),
        "directory_count": sum(1 for item in removals.values() if item["kind"] == "directory"),
        "bytes_to_reclaim": sum(item["bytes"] for item in removals.values()),
    }


def apply_prune(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Apply a plan produced by :func:`plan_prune`.

    The caller must explicitly request this operation; the CLI requires
    ``--apply``.  Only paths listed by the plan inside the validated root are
    removed, and the index is rewritten without its expired entries.
    """
    root = Path(str(plan["archive_root"])).resolve()
    index_path = Path(str(plan["archive_index"])).resolve()
    for item in plan.get("removals", []):
        target = _safe_child(root, item.get("path"))
        if target is None:
            raise ValueError(f"refusing unsafe removal path: {item.get('path')!r}")
        if target == root or not target.exists():
            continue
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()

    entries = _load_index(index_path)
    cutoff = _parse_timestamp(plan.get("cutoff"))
    if cutoff is None:
        raise ValueError("plan cutoff is not a valid timestamp")
    kept = []
    for entry in entries:
        stamp = _entry_timestamp(entry)
        if stamp is None or stamp >= cutoff:
            kept.append(entry)
    _atomic_write_json(index_path, kept)
    result = dict(plan)
    result["dry_run"] = False
    result["applied"] = True
    result["index_entries_after"] = len(kept)
    return result


def _atomic_write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def render_text(plan: Dict[str, Any]) -> str:
    state = "DRY RUN" if plan.get("dry_run", True) else "APPLIED"
    return (
        f"{state}: retention {plan['retention_days']} days, cutoff {plan['cutoff']}\n"
        f"Remove {len(plan['removals'])} archive path(s), "
        f"{plan['file_count']} file(s) and {plan['directory_count']} directory(ies), "
        f"reclaiming {plan['bytes_to_reclaim']} bytes.\n"
        f"Index entries: {plan['index_entries_before']} before -> "
        f"{plan.get('index_entries_after', plan['index_entries_kept'])} after; "
        f"{plan['index_entries_removed']} expired entries planned for removal.\n"
        "No manifest, current report, issue, workflow, or Git history is touched."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", default=DEFAULT_ARCHIVE_ROOT)
    parser.add_argument("--archive-index", default=DEFAULT_ARCHIVE_INDEX)
    parser.add_argument("--days", type=int, default=DEFAULT_RETENTION_DAYS)
    parser.add_argument("--now", default=None, help="Override current UTC ISO timestamp")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete the listed archive paths and rewrite the index. Default is dry-run.",
    )
    parser.add_argument("--output-json", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = plan_prune(
            args.archive_root,
            args.archive_index,
            days=args.days,
            now=args.now,
        )
        if args.apply:
            plan = apply_prune(plan)
        if args.output_json:
            Path(args.output_json).write_text(
                json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        print(render_text(plan))
    except (OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
