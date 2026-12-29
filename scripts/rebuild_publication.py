"""Rebuild one scan's publication on top of what another scan just published.

Every scan rewrites the same shared report files, so Git cannot combine two
publications.  This replaces the local publication commit with a new one: it
starts from the latest remote commit, merges this scan's saved results into that
manifest, and generates the reports again.  If anything fails, the original
local commit is restored so the recovery artifact still holds this scan's work.

It never crawls a site or opens a PDF, so publishing jobs can use it.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence

SCRIPTS = Path(__file__).resolve().parent
MANIFEST = Path("reports/manifest.yaml")
STATE_DIR = Path("reports/scan-state")
CSV_PATHS = (Path("reports/crawled_urls.csv"), Path("docs/reports/crawled_urls.csv"))
PUBLISHED_PATHS = ("reports/", "docs/report.html", "docs/reports.html", "docs/reports/")


def _run(*command: str) -> None:
    subprocess.run(command, check=True)


def _own_files(scan_id: str) -> List[Path]:
    """Return the files that belong to this scan alone."""
    files = [STATE_DIR / f"{scan_id}.{suffix}" for suffix in (
        "json", "json.bak", "checkpoints.jsonl"
    )]
    return [path for path in (*files, *CSV_PATHS) if path.is_file()]


def _rebuild(args: argparse.Namespace, original: str, saved: Path) -> None:
    own_files = _own_files(args.scan_id)
    for path in (MANIFEST, *own_files):
        (saved / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, saved / path)

    _run("git", "reset", "--hard", args.onto)
    for path in own_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved / path, path)
    _run(
        sys.executable, str(SCRIPTS / "scan_lifecycle.py"), "merge-results",
        "--request", args.request,
        "--work", args.work,
        "--current", str(MANIFEST),
        "--artifact", str(saved / MANIFEST),
        "--output", str(MANIFEST),
    )
    # Written by the report step: the same arguments, separated by NUL.
    report_args = Path(args.report_args).read_text(encoding="utf-8").split("\0")[:-1]
    _run(sys.executable, str(SCRIPTS / "generate_report.py"), *report_args)

    _run("git", "add", *PUBLISHED_PATHS)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], check=False).returncode:
        _run("git", "commit", "--quiet", "-C", original)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onto", required=True, help="Latest remote commit or branch")
    parser.add_argument("--scan-id", required=True)
    parser.add_argument("--request", default="scan-meta/request.json")
    parser.add_argument("--work", default="scan-meta/work_items.json")
    parser.add_argument(
        "--report-args", required=True,
        help="File with the NUL-separated generate_report.py arguments",
    )
    args = parser.parse_args(argv)

    original = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    try:
        with tempfile.TemporaryDirectory() as saved:
            _rebuild(args, original, Path(saved))
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"::warning::Could not rebuild the publication: {exc}", flush=True)
        _run("git", "reset", "--hard", original)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
