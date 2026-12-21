"""Tests for the seven-day per-scan archive retention helper."""

# pylint: disable=redefined-outer-name

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import prune_scan_data  # noqa: E402


NOW = "2026-12-21T12:00:00+00:00"


def _write_archive(root: Path, name: str, payload: bytes = b"x") -> Path:
    path = root / name
    if name.endswith(".html"):
        path.write_bytes(payload)
        return path
    path.mkdir(parents=True)
    (path / "report.json").write_bytes(payload)
    return path


def _fixture(tmp_path):
    root = tmp_path / "docs" / "reports"
    root.mkdir(parents=True)
    old_name = "2026-12-01_10-00-00-000_old.gov.html"
    old_dir = Path(old_name).stem
    recent_name = "2026-12-20_10-00-00-000_recent.gov.html"
    recent_dir = Path(recent_name).stem
    orphan_name = "2026-12-02_10-00-00-000_orphan.gov.html"
    _write_archive(root, old_name, b"old")
    _write_archive(root, old_dir, b"old" * 20)
    _write_archive(root, recent_name, b"recent")
    _write_archive(root, recent_dir, b"recent" * 20)
    _write_archive(root, orphan_name, b"orphan")
    (root / "report.json").write_text("{}", encoding="utf-8")
    (root / "manifest.yaml").write_text("[]\n", encoding="utf-8")
    index = root / "index.json"
    index.write_text(
        json.dumps(
            [
                {
                    "date": "2026-12-01T10:00:00+00:00",
                    "site": "old.gov",
                    "archive_file": old_name,
                },
                {
                    "date": "2026-12-20T10:00:00+00:00",
                    "site": "recent.gov",
                    "archive_file": recent_name,
                },
                {
                    "date": "not-a-date",
                    "site": "unknown.gov",
                    "archive_file": "missing.html",
                },
            ],
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return root, index, old_name, old_dir, recent_name, recent_dir, orphan_name


def test_dry_run_plans_only_expired_archive_paths(tmp_path):
    root, index, old_name, old_dir, recent_name, recent_dir, orphan_name = _fixture(tmp_path)
    before = index.read_text(encoding="utf-8")
    plan = prune_scan_data.plan_prune(root, index, now=NOW)
    removed = {item["path"] for item in plan["removals"]}
    assert removed == {old_name, old_dir, orphan_name}
    assert plan["dry_run"] is True
    assert plan["index_entries_removed"] == 1
    assert plan["index_entries_kept"] == 2
    assert plan["bytes_to_reclaim"] == 3 + 60 + 6
    assert (root / old_name).exists()
    assert (root / orphan_name).exists()
    assert (root / recent_name).exists()
    assert (root / recent_dir).exists()
    assert index.read_text(encoding="utf-8") == before


def test_apply_removes_expired_data_and_keeps_recent_and_current(tmp_path):
    root, index, old_name, old_dir, recent_name, recent_dir, orphan_name = _fixture(tmp_path)
    plan = prune_scan_data.apply_prune(prune_scan_data.plan_prune(root, index, now=NOW))
    assert plan["applied"] is True
    assert plan["dry_run"] is False
    assert not (root / old_name).exists()
    assert not (root / old_dir).exists()
    assert not (root / orphan_name).exists()
    assert (root / recent_name).exists()
    assert (root / recent_dir).exists()
    assert (root / "report.json").exists()
    assert (root / "manifest.yaml").exists()
    entries = json.loads(index.read_text(encoding="utf-8"))
    assert [entry["site"] for entry in entries] == ["recent.gov", "unknown.gov"]
    assert "expired" not in index.read_text(encoding="utf-8")


def test_apply_is_idempotent(tmp_path):
    root, index, *_ = _fixture(tmp_path)
    prune_scan_data.apply_prune(prune_scan_data.plan_prune(root, index, now=NOW))
    second = prune_scan_data.plan_prune(root, index, now=NOW)
    assert second["removals"] == []
    assert second["index_entries_removed"] == 0
    prune_scan_data.apply_prune(second)
    assert json.loads(index.read_text(encoding="utf-8"))[0]["site"] == "recent.gov"


def test_unsafe_index_path_is_not_deleted(tmp_path):
    root, index, *_ = _fixture(tmp_path)
    outside = tmp_path / "outside.html"
    outside.write_text("private", encoding="utf-8")
    entries = json.loads(index.read_text(encoding="utf-8"))
    entries.append(
        {
            "date": "2026-12-01T00:00:00+00:00",
            "site": "unsafe",
            "archive_file": "../outside.html",
        }
    )
    index.write_text(json.dumps(entries), encoding="utf-8")
    plan = prune_scan_data.plan_prune(root, index, now=NOW)
    assert "../outside.html" not in {item["path"] for item in plan["removals"]}
    prune_scan_data.apply_prune(plan)
    assert outside.exists()


def test_cli_is_dry_run_unless_apply_requested(tmp_path, capsys):
    root, index, old_name, *_ = _fixture(tmp_path)
    args = [
        "--archive-root",
        str(root),
        "--archive-index",
        str(index),
        "--now",
        NOW,
    ]
    assert prune_scan_data.main(args) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert (root / old_name).exists()
    assert prune_scan_data.main(args + ["--apply"]) == 0
    assert "APPLIED" in capsys.readouterr().out
    assert not (root / old_name).exists()


def test_invalid_retention_window_is_rejected(tmp_path):
    root, index, *_ = _fixture(tmp_path)
    try:
        prune_scan_data.plan_prune(root, index, days=0, now=NOW)
    except ValueError as exc:
        assert "at least 1" in str(exc)
    else:
        raise AssertionError("days=0 should be rejected")
