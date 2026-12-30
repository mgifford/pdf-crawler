"""Pass crawl results from the read-only job to the publishing job.

The crawl job visits arbitrary websites, so its token cannot write to the
repository.  ``export`` records how many files it saved.  ``check`` runs in the
publishing job and refuses missing, linked or malformed files, so a failed
download is never reported as a site without PDFs.

Neither command opens a PDF.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

sys.path.insert(0, str(Path(__file__).parent))

# pylint: disable=wrong-import-position
from analysis_handoff import handoff_file, read_json, write_json  # noqa: E402
from scan_lifecycle import LifecycleError  # noqa: E402

SCHEMA_VERSION = 1
SUMMARY_NAME = "summary.json"
SPOT_CHECK_NAME = "spot_check.json"
PAGE_LISTS = ("_crawled_pages.json", "_blocked_pages.json", "_robots_blocked.json")
URL_MAPS = ("_url_map.json",)
TEXT_MAPS = ("_referer_map.json", "_anchor_map.json")


def _count_files(crawled_dir: Path) -> int:
    """Count saved files, leaving out hidden ones, which are not uploaded."""
    if not crawled_dir.is_dir():
        return 0
    count = 0
    for path in crawled_dir.rglob("*"):
        if path.is_symlink():
            raise LifecycleError(f"crawled files contain a link: {path.name!r}")
        hidden = any(part.startswith(".") for part in path.relative_to(crawled_dir).parts)
        if path.is_file() and not hidden:
            count += 1
    return count


def _is_web_url(value: Any) -> bool:
    return isinstance(value, str) and value.lower().startswith(("http://", "https://"))


def _check_records(crawled_dir: Path) -> None:
    """Refuse crawl records that do not have the shape the spider writes."""
    for path in crawled_dir.glob("*/_*.json"):
        value = read_json(path)
        if path.name in PAGE_LISTS:
            valid = isinstance(value, list) and all(_is_web_url(item) for item in value)
        elif path.name in URL_MAPS:
            valid = isinstance(value, dict) and all(_is_web_url(v) for v in value.values())
        elif path.name in TEXT_MAPS:
            valid = isinstance(value, dict) and all(
                isinstance(v, str) for v in value.values()
            )
        else:
            valid = True
        if not valid:
            raise LifecycleError(f"crawl record {path.name} has unexpected content")


def export_command(args: argparse.Namespace) -> int:
    """Record the number of saved files and copy the spot-check diagnostics."""
    output = Path(args.handoff_dir)
    count = _count_files(Path(args.crawled_dir))
    write_json(
        output / SUMMARY_NAME, {"schema_version": SCHEMA_VERSION, "file_count": count}
    )
    spot_check = Path(args.spot_check)
    if spot_check.is_file():
        shutil.copyfile(spot_check, output / SPOT_CHECK_NAME)
    print(f"Exported a crawl summary for {count} file(s).")
    return 0


def check_command(args: argparse.Namespace) -> int:
    """Check the downloaded crawl results before anything is published."""
    root = Path(args.handoff_dir)
    handoff_file(root, SUMMARY_NAME)
    summary = read_json(root / SUMMARY_NAME)
    if not isinstance(summary, dict) or summary.get("schema_version") != SCHEMA_VERSION:
        raise LifecycleError("crawl summary has an unsupported schema")
    crawled_dir = Path(args.crawled_dir)
    crawled_dir.mkdir(parents=True, exist_ok=True)
    count = _count_files(crawled_dir)
    if summary.get("file_count") != count:
        raise LifecycleError(
            f"expected {summary.get('file_count')!r} crawled file(s) but received {count}"
        )
    _check_records(crawled_dir)
    if handoff_file(root, SPOT_CHECK_NAME, required=False) is not None:
        spot_check = read_json(root / SPOT_CHECK_NAME)
        if not isinstance(spot_check, dict):
            raise LifecycleError("spot-check diagnostics have unexpected content")
        write_json(Path(args.spot_check), spot_check)
    print(f"Checked {count} crawled file(s).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, func, text in (
        ("export", export_command, "Summarise results in the crawl job"),
        ("check", check_command, "Check results in the publishing job"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--crawled-dir", default="crawled_files")
        command.add_argument("--spot-check", default="scan-meta/spot_check.json")
        command.add_argument("--handoff-dir", default="crawl-handoff")
        command.set_defaults(func=func)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (LifecycleError, OSError, ValueError) as exc:
        print(f"::error::Crawl handoff failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
