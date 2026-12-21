#!/usr/bin/env python3
"""Create and verify a small publication-integrity manifest for a report."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence

SCHEMA_VERSION = 1


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_path(path: Path, root: Path) -> str:
    return Path(os.path.relpath(path.resolve(), root.resolve())).as_posix()


def build_report_integrity(
    report_id: str,
    generated_at: str,
    files: Iterable[str | Path],
    *,
    root: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Build an integrity manifest for existing report files.

    Paths are recorded relative to *root* (the repository root by default).
    The file list is sorted and de-duplicated so repeated builds are stable.
    """
    base = Path(root or Path.cwd()).resolve()
    records = []
    seen = set()
    for value in files:
        path = Path(value)
        if not path.is_absolute():
            path = base / path
        path = path.resolve()
        if not path.is_file():
            continue
        relative = _relative_path(path, base)
        if relative in seen:
            continue
        seen.add(relative)
        records.append(
            {
                "path": relative,
                "size_bytes": path.stat().st_size,
                "sha256": _digest(path),
            }
        )
    records.sort(key=lambda record: record["path"])
    return {
        "schema_version": SCHEMA_VERSION,
        "report_id": report_id,
        "generated_at": generated_at,
        "root": ".",
        "files": records,
        "file_count": len(records),
        "total_bytes": sum(record["size_bytes"] for record in records),
    }


def write_report_integrity(
    manifest_path: str | Path,
    report_id: str,
    generated_at: str,
    files: Iterable[str | Path],
    *,
    root: Optional[str | Path] = None,
) -> Path:
    target = Path(manifest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest = build_report_integrity(
        report_id, generated_at, files, root=root
    )
    target.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return target


def verify_report_integrity(
    manifest: Dict[str, Any],
    *,
    root: Optional[str | Path] = None,
    expected_report_id: Optional[str] = None,
) -> list[str]:
    """Return a list of integrity problems; an empty list means verified."""
    if not isinstance(manifest, dict):
        return ["integrity manifest is not an object"]
    errors: list[str] = []
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append("unsupported integrity manifest schema_version")
    if expected_report_id and manifest.get("report_id") != expected_report_id:
        errors.append("integrity manifest report_id does not match")
    base = Path(root or Path.cwd()).resolve()
    records = manifest.get("files")
    if not isinstance(records, list) or not records:
        return errors + ["integrity manifest has no file records"]
    for record in records:
        if not isinstance(record, dict):
            errors.append("integrity record is not an object")
            continue
        relative = record.get("path")
        if not isinstance(relative, str) or not relative or os.path.isabs(relative):
            errors.append(f"invalid integrity path: {relative!r}")
            continue
        path = (base / relative).resolve()
        try:
            path.relative_to(base)
        except ValueError:
            errors.append(f"path escapes root: {relative}")
            continue
        if not path.is_file():
            errors.append(f"missing report file: {relative}")
            continue
        if record.get("size_bytes") != path.stat().st_size:
            errors.append(f"size mismatch: {relative}")
        if record.get("sha256") != _digest(path):
            errors.append(f"sha256 mismatch: {relative}")
    if manifest.get("file_count") != len(records):
        errors.append("file_count does not match files")
    return errors


def load_report_integrity(path: str | Path) -> Dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("integrity manifest must be a JSON object")
    return value


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("--report-id", default=None)
    args = parser.parse_args(argv)
    try:
        manifest = load_report_integrity(args.manifest)
        errors = verify_report_integrity(
            manifest, root=args.root, expected_report_id=args.report_id
        )
    except (OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    if errors:
        for error in errors:
            print(f"::error::{error}", file=sys.stderr)
        return 1
    print(f"Verified {manifest['file_count']} report file(s) for {manifest.get('report_id')}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
