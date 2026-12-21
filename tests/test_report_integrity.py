"""Tests for the report publication integrity manifest."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import report_integrity  # noqa: E402


def _write_manifest(tmp_path):
    first = tmp_path / "reports" / "report.json"
    second = tmp_path / "docs" / "report.html"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_text('{"ok": true}\n', encoding="utf-8")
    second.write_text("<html>report</html>\n", encoding="utf-8")
    manifest = report_integrity.build_report_integrity(
        "issue-42-crawl-1",
        "2026-12-21T00:00:00+00:00",
        [first, second],
        root=tmp_path,
    )
    return manifest, first, second


def test_integrity_manifest_records_exact_paths_sizes_hashes_and_report_id(tmp_path):
    manifest, first, second = _write_manifest(tmp_path)
    assert manifest["schema_version"] == 1
    assert manifest["report_id"] == "issue-42-crawl-1"
    assert manifest["file_count"] == 2
    assert manifest["total_bytes"] == first.stat().st_size + second.stat().st_size
    paths = {record["path"] for record in manifest["files"]}
    assert paths == {"reports/report.json", "docs/report.html"}
    assert all(len(record["sha256"]) == 64 for record in manifest["files"])
    assert not report_integrity.verify_report_integrity(manifest, root=tmp_path)
    assert not report_integrity.verify_report_integrity(
        manifest, root=tmp_path, expected_report_id="issue-42-crawl-1"
    )


def test_integrity_verification_rejects_changed_size_or_hash(tmp_path):
    manifest, first, _ = _write_manifest(tmp_path)
    first.write_text('{"ok": false}\n', encoding="utf-8")
    errors = report_integrity.verify_report_integrity(manifest, root=tmp_path)
    assert any("size mismatch" in error for error in errors)
    assert any("sha256 mismatch" in error for error in errors)


def test_integrity_verification_rejects_missing_file_and_wrong_report(tmp_path):
    manifest, first, _ = _write_manifest(tmp_path)
    first.unlink()
    errors = report_integrity.verify_report_integrity(manifest, root=tmp_path)
    assert any("missing report file" in error for error in errors)
    wrong = dict(manifest)
    errors = report_integrity.verify_report_integrity(
        wrong, root=tmp_path, expected_report_id="another-scan"
    )
    assert any("report_id does not match" in error for error in errors)


def test_integrity_verification_rejects_escaping_paths(tmp_path):
    manifest, _, _ = _write_manifest(tmp_path)
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    manifest["files"].append(
        {"path": "../outside.txt", "size_bytes": 1, "sha256": "x" * 64}
    )
    manifest["file_count"] += 1
    errors = report_integrity.verify_report_integrity(manifest, root=tmp_path)
    assert any("escapes root" in error for error in errors)


def test_integrity_manifest_is_sorted_and_deduplicated(tmp_path):
    manifest, first, second = _write_manifest(tmp_path)
    duplicate = report_integrity.build_report_integrity(
        "id", "time", [second, first, first], root=tmp_path
    )
    assert [record["path"] for record in duplicate["files"]] == sorted(
        record["path"] for record in manifest["files"]
    )
    assert duplicate["file_count"] == 2
