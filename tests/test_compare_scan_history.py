"""Offline tests for the coverage-aware saved-report comparison."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import compare_scan_history  # noqa: E402


def _entry(
    url: str,
    *,
    sha: str = "same",
    accessible: bool = False,
    status: str = "analysed",
    engine: str = "bloom",
    profile: str | None = "p1",
):
    report = {"Accessible": accessible} if status == "analysed" else None
    analysis = {
        "status": status,
        "report": report,
        "errors": [] if status == "analysed" else ["failure"],
    }
    if profile:
        analysis["profile_fingerprint"] = profile
    return {
        "url": url,
        "site": "example.test",
        "status": status,
        "engine": engine,
        "engine_status": status,
        "report": report,
        "file_hash": sha,
        "md5": "legacy",
        "analyses": {engine: analysis},
    }


def _snapshot(entries, generated_at="2026-01-01T00:00:00+00:00", scan_id=None):
    report = {
        "summary": {
            "generated_at": generated_at,
            "total_files": len(entries),
            "analysed": sum(1 for e in entries if e.get("status") == "analysed"),
        },
        "files": entries,
    }
    if scan_id:
        report["scan"] = {"id": scan_id, "engine": "bloom", "site": "example.test"}
    return report


def _pair():
    before = _snapshot(
        [
            _entry("https://example.test/a.pdf", accessible=True),
            _entry("https://example.test/b.pdf", accessible=False),
            _entry("https://example.test/c.pdf", accessible=False),
            _entry("https://example.test/d.pdf", accessible=True),
            _entry("https://example.test/e.pdf", status="error"),
            _entry("https://example.test/f.pdf", accessible=False),
            _entry("https://example.test/g.pdf", status="error"),
            _entry("https://example.test/h.pdf", sha="old", accessible=False),
            _entry("https://example.test/i.pdf", profile=None),
            _entry("https://example.test/j.pdf"),
            _entry("https://example.test/k.pdf"),
        ],
        "2026-01-01T00:00:00+00:00",
        "before-scan",
    )
    after = _snapshot(
        [
            _entry("https://example.test/a.pdf", accessible=False),
            _entry("https://example.test/b.pdf", accessible=True),
            _entry("https://example.test/c.pdf", accessible=False),
            _entry("https://example.test/d.pdf", accessible=True),
            _entry("https://example.test/e.pdf", accessible=False),
            _entry("https://example.test/f.pdf", status="error"),
            _entry("https://example.test/g.pdf", status="error"),
            _entry("https://example.test/h.pdf", sha="new", accessible=True),
            _entry("https://example.test/i.pdf"),
            _entry("https://example.test/j.pdf", engine="original"),
            _entry("https://example.test/l.pdf"),
        ],
        "2026-02-01T00:00:00+00:00",
        "after-scan",
    )
    return before, after


def test_comparison_keeps_discovery_content_and_accessibility_separate():
    before, after = _pair()
    result = compare_scan_history.compare_reports(
        before, after, before_label="#305", after_label="#309"
    )
    assert result["discovery"]["observed_before"] == 11
    assert result["discovery"]["observed_after"] == 11
    assert result["discovery"]["common_urls"] == 10
    assert result["discovery"]["newly_observed"] == 1
    assert result["discovery"]["no_longer_observed"] == 1
    assert result["discovery"]["observed_again"] is None
    assert result["content"]["unchanged"] == 9
    assert result["content"]["changed"] == 1
    assert result["content"]["unknown"] == 0
    assert result["accessibility"]["comparable_pairs"] == 7
    assert result["accessibility"]["transitions"] == {
        "lost_coverage": 1,
        "new_findings": 1,
        "newly_verified_findings": 1,
        "persistent_findings": 1,
        "persistent_no_issues": 1,
        "resolved": 1,
        "still_not_evaluated": 1,
    }
    assert result["accessibility"]["not_comparable_reasons"] == {
        "content_not_same": 1,
        "engine_mismatch": 1,
        "profile_unknown": 1,
    }


def test_comparison_does_not_treat_unknown_or_changed_as_accessibility_trend():
    before, after = _pair()
    result = compare_scan_history.compare_reports(before, after)
    warnings = "\n".join(result["warnings"])
    assert "absence is not proof of deletion" in warnings
    assert "profile fingerprints" in warnings
    assert "different engines" in warnings
    assert "changed or unknown content" in warnings


def test_legacy_md5_is_labelled_and_sha_takes_precedence():
    before = _snapshot([{"url": "https://example.test/a.pdf", "md5": "m"}])
    after = _snapshot([{"url": "https://example.test/a.pdf", "md5": "m"}])
    out = compare_scan_history.compare_reports(before, after)
    assert out["content"]["unchanged_legacy_md5"] == 1
    # A differing SHA-256 takes precedence over the legacy matching MD5.
    before["files"][0]["file_hash"] = "sha-1"
    after["files"][0]["file_hash"] = "sha-2"
    out = compare_scan_history.compare_reports(before, after)
    assert out["content"]["changed"] == 1
    # Missing content identities are unknown, never silently unchanged.
    after["files"][0].pop("file_hash")
    after["files"][0].pop("md5")
    out = compare_scan_history.compare_reports(before, after)
    assert out["content"]["unknown"] == 1


def test_markdown_records_limitations_without_trend_claim():
    before, after = _pair()
    result = compare_scan_history.compare_reports(before, after)
    markdown = compare_scan_history.render_markdown(result)
    assert "# Coverage-aware scan comparison" in markdown
    assert "## Discovery (observation, not publication history)" in markdown
    assert "## Content at shared URLs" in markdown
    assert "## Accessibility outcomes" in markdown
    assert "profile unknown" in markdown
    assert "not proof" in markdown
    assert "No comparable accessibility pairs" not in markdown
