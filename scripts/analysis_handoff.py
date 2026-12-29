"""Pass analysis results from the read-only job to the publishing job.

The analysis job opens PDFs from arbitrary websites, so its token cannot write
to the repository.  ``export`` saves the small set of results that publishing
needs.  ``restore`` runs in the publishing job, treats those files as untrusted
data, and accepts only values that match this scan's frozen work list.

Neither command opens a PDF.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).parent))

# pylint: disable=wrong-import-position
from manifest import load_manifest, save_manifest  # noqa: E402
from scan_lifecycle import (  # noqa: E402
    LifecycleError,
    scan_id_for_request,
    validate_request,
    validate_work_snapshot,
)

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.yaml"
INPUTS_NAME = "inputs.json"
REFETCH_NAME = "refetch_report.json"
CSV_NAME = "crawled_urls.csv"
PAGES_NAME = "_crawled_pages.json"
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_PAGES = 1_000_000
_HASH_LENGTHS = {"md5": 32, "sha256": 64}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _load_scope(args: argparse.Namespace) -> tuple[Dict[str, Any], Dict[str, Any]]:
    request = validate_request(_read_json(Path(args.request)))
    return request, validate_work_snapshot(_read_json(Path(args.work)), request)


def _handoff_file(root: Path, name: str, *, required: bool = True) -> Optional[Path]:
    """Return a regular, reasonably sized handoff file."""
    path = root / name
    if not path.exists() and not path.is_symlink():
        if required:
            raise LifecycleError(f"analysis handoff is missing {name}")
        return None
    if path.is_symlink() or not path.is_file():
        raise LifecycleError(f"analysis handoff file {name} is not a regular file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise LifecycleError(f"analysis handoff file {name} is too large")
    return path


def export_command(args: argparse.Namespace) -> int:
    """Save this scan's results and input inventory for the publishing job."""
    request, snapshot = _load_scope(args)
    site_dir = Path(args.crawled_dir) / request["site"]
    output = Path(args.handoff_dir)
    output.mkdir(parents=True, exist_ok=True)

    urls = {item["url"] for item in snapshot["items"]}
    entries = [
        entry
        for entry in load_manifest(args.manifest)
        if entry.get("site") == request["site"] and entry.get("url") in urls
    ]
    save_manifest(entries, output / MANIFEST_NAME)

    pages_crawled = None
    try:
        pages = _read_json(site_dir / PAGES_NAME)
        if isinstance(pages, list):
            pages_crawled = len(pages)
    except (OSError, ValueError):
        pass
    remaining = sorted(
        {
            item["filename"]
            for item in snapshot["items"]
            if (site_dir / item["filename"]).is_file()
        }
    )
    _write_json(
        output / INPUTS_NAME,
        {
            "schema_version": SCHEMA_VERSION,
            "scan_id": scan_id_for_request(request),
            "pages_crawled": pages_crawled,
            "remaining_files": remaining,
        },
    )
    for source, name in (
        (site_dir / CSV_NAME, CSV_NAME),
        (Path(args.refetch_report), REFETCH_NAME),
    ):
        if source.is_file():
            shutil.copyfile(source, output / name)
    print(f"Exported {len(entries)} result(s); {len(remaining)} input file(s) remain.")
    return 0


def _valid_observations(report: Any, urls: set[str]) -> List[Dict[str, Any]]:
    """Keep only well-formed content hashes for documents in this scan."""
    observations = report.get("observations") if isinstance(report, dict) else None
    accepted: List[Dict[str, Any]] = []
    for item in observations if isinstance(observations, list) else []:
        if not isinstance(item, dict) or item.get("url") not in urls:
            continue
        if all(
            isinstance(item.get(name), str)
            and re.fullmatch(rf"[0-9a-f]{{{length}}}", item[name])
            for name, length in _HASH_LENGTHS.items()
        ):
            accepted.append({key: item[key] for key in ("url", "sha256", "md5")})
    return accepted


def restore_command(args: argparse.Namespace) -> int:
    """Validate the handoff and rebuild the inputs the publishing steps read."""
    request, snapshot = _load_scope(args)
    root = Path(args.handoff_dir)
    # merge-results reads this file later and copies only this scan's documents.
    _handoff_file(root, MANIFEST_NAME)
    _handoff_file(root, INPUTS_NAME)
    inputs = _read_json(root / INPUTS_NAME)
    if not isinstance(inputs, dict) or inputs.get("schema_version") != SCHEMA_VERSION:
        raise LifecycleError("analysis handoff has an unsupported schema")
    if inputs.get("scan_id") != scan_id_for_request(request):
        raise LifecycleError("analysis handoff belongs to a different scan")

    remaining = inputs.get("remaining_files")
    known_files = {item["filename"] for item in snapshot["items"]}
    if not isinstance(remaining, list) or any(
        not isinstance(name, str) or name not in known_files for name in remaining
    ):
        raise LifecycleError("analysis handoff lists files outside this scan")
    pages = inputs.get("pages_crawled")
    if pages is not None and (
        isinstance(pages, bool) or not isinstance(pages, int) or not 0 <= pages <= MAX_PAGES
    ):
        raise LifecycleError("analysis handoff has an invalid page count")

    site_dir = Path(args.crawled_dir) / request["site"]
    site_dir.mkdir(parents=True, exist_ok=True)
    # Later steps only check whether an input exists, so empty files are enough.
    for name in remaining:
        (site_dir / name).touch()
    if pages is not None:
        # Later steps only count these records.
        _write_json(site_dir / PAGES_NAME, [None] * pages)
    csv_path = _handoff_file(root, CSV_NAME, required=False)
    if csv_path is not None:
        shutil.copyfile(csv_path, site_dir / CSV_NAME)

    refetch_path = _handoff_file(root, REFETCH_NAME, required=False)
    observations = _valid_observations(
        _read_json(refetch_path) if refetch_path else {},
        {item["url"] for item in snapshot["items"]},
    )
    _write_json(Path(args.observations), {"observations": observations})
    print(f"Restored handoff for {inputs['scan_id']}: {len(remaining)} input(s) remain.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Save results in the analysis job")
    export.add_argument("--manifest", required=True)
    export.add_argument("--refetch-report", default="scan-meta/refetch_report.json")
    export.set_defaults(func=export_command)
    restore = commands.add_parser("restore", help="Check results in the publishing job")
    restore.add_argument("--observations", default="scan-meta/content_observations.json")
    restore.set_defaults(func=restore_command)
    for command in (export, restore):
        command.add_argument("--request", required=True)
        command.add_argument("--work", required=True)
        command.add_argument("--crawled-dir", default="crawled_files")
        command.add_argument("--handoff-dir", default="handoff")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (LifecycleError, OSError, ValueError) as exc:
        print(f"::error::Analysis handoff failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
