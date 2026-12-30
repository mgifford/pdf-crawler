"""Tests for scripts/manifest.py"""
# pylint: disable=redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison
# pylint: disable=wrong-import-order,unsubscriptable-object

import importlib.util
from pathlib import Path

import pytest
import yaml

# Allow importing from scripts/
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import manifest as manifest_module
from manifest import (
    _md5,
    build_entry,
    get_engine_analysis,
    load_manifest,
    mark_analysed,
    mark_error,
    needs_analysis,
    pending_entries,
    save_manifest,
    upsert_entry,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_pdf(tmp_path):
    """A small fake PDF file for hashing tests."""
    p = tmp_path / "test.pdf"
    p.write_bytes(b"%PDF-1.4 fake content")
    return p


@pytest.fixture()
def manifest_file(tmp_path):
    return tmp_path / "manifest.yaml"


# ---------------------------------------------------------------------------
# _md5
# ---------------------------------------------------------------------------

def test_md5_consistent(tmp_pdf):
    h1 = _md5(tmp_pdf)
    h2 = _md5(tmp_pdf)
    assert h1 == h2


def test_md5_changes_with_content(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"hello")
    h1 = _md5(p)
    p.write_bytes(b"world")
    h2 = _md5(p)
    assert h1 != h2


def test_md5_format(tmp_pdf):
    h = _md5(tmp_pdf)
    assert len(h) == 32
    assert all(c in "0123456789abcdef" for c in h)


# ---------------------------------------------------------------------------
# build_entry
# ---------------------------------------------------------------------------

def test_build_entry_structure(tmp_pdf):
    entry = build_entry("https://example.com/test.pdf", tmp_pdf, "example.com")
    assert entry["url"] == "https://example.com/test.pdf"
    assert entry["filename"] == "test.pdf"
    assert entry["site"] == "example.com"
    assert entry["status"] == "pending"
    assert entry["report"] is None
    assert entry["errors"] == []
    assert len(entry["md5"]) == 32
    assert len(entry["file_hash"]) == 64
    assert entry["file_size_bytes"] == tmp_pdf.stat().st_size
    assert "analyses" in entry
    assert "original" in entry["analyses"]


def test_build_entry_with_notes(tmp_pdf):
    entry = build_entry("https://example.com/test.pdf", tmp_pdf, "example.com", notes="Test org scan")
    assert entry["notes"] == "Test org scan"


def test_build_entry_without_notes_has_no_notes_key(tmp_pdf):
    entry = build_entry("https://example.com/test.pdf", tmp_pdf, "example.com")
    assert "notes" not in entry


# ---------------------------------------------------------------------------
# save_manifest / load_manifest
# ---------------------------------------------------------------------------

def test_save_and_load_roundtrip(manifest_file, tmp_pdf):
    entry = build_entry("https://example.com/a.pdf", tmp_pdf, "example.com")
    save_manifest([entry], manifest_file)
    loaded = load_manifest(manifest_file)
    assert len(loaded) == 1
    assert loaded[0]["url"] == entry["url"]
    assert loaded[0]["md5"] == entry["md5"]


def test_load_missing_manifest_returns_empty_list(tmp_path):
    result = load_manifest(tmp_path / "nonexistent.yaml")
    assert result == []


def test_save_creates_parent_dirs(tmp_path):
    deep_path = tmp_path / "a" / "b" / "c" / "manifest.yaml"
    save_manifest([], deep_path)
    assert deep_path.exists()


def test_save_manifest_does_not_emit_yaml_aliases(manifest_file, tmp_pdf):
    """save_manifest should not emit YAML anchors/aliases for shared objects."""
    entry = build_entry("https://example.com/a.pdf", tmp_pdf, "example.com")
    shared_report = {"Accessible": True}
    entry["status"] = "analysed"
    entry["report"] = shared_report
    entry["analyses"]["original"]["status"] = "analysed"
    entry["analyses"]["original"]["report"] = shared_report
    save_manifest([entry], manifest_file)

    raw = manifest_file.read_text(encoding="utf-8")
    assert "&id" not in raw
    assert "*id" not in raw


def test_load_manifest_repairs_duplicate_yaml_anchors(manifest_file):
    """load_manifest should recover when duplicate PyYAML anchors are present."""
    broken_yaml = "\n".join([
        "- url: a",
        "  report: &id001",
        "    Accessible: true",
        "  analyses:",
        "    original:",
        "      report: *id001",
        "- url: b",
        "  report: &id001",
        "    Accessible: false",
        "  analyses:",
        "    original:",
        "      report: *id001",
        "",
    ])
    manifest_file.write_text(
        broken_yaml,
        encoding="utf-8",
    )

    loaded = load_manifest(manifest_file)
    assert len(loaded) == 2
    assert loaded[0]["report"]["Accessible"] is True
    assert loaded[1]["report"]["Accessible"] is False

    # The repaired file should no longer contain duplicate id001 anchors.
    raw = manifest_file.read_text(encoding="utf-8")
    assert "&id001_dup1" in raw
    assert "*id001_dup1" in raw


# ---------------------------------------------------------------------------
# upsert_entry
# ---------------------------------------------------------------------------

def test_upsert_adds_new_entry(tmp_pdf, manifest_file):
    entries = []
    entries, needs_scan = upsert_entry(entries, "https://example.com/new.pdf", tmp_pdf, "example.com")
    assert len(entries) == 1
    assert needs_scan is True


def test_upsert_skip_unchanged(tmp_pdf, manifest_file):
    entries = []
    entries, _ = upsert_entry(entries, "https://example.com/doc.pdf", tmp_pdf, "example.com")
    # Mark it as analysed
    entries = mark_analysed(entries, "https://example.com/doc.pdf", {"Accessible": True})
    # Upsert again with same file (same MD5)
    entries, needs_scan = upsert_entry(entries, "https://example.com/doc.pdf", tmp_pdf, "example.com")
    assert needs_scan is False


def test_upsert_rescan_on_changed_content(tmp_path):
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"original content")
    url = "https://example.com/doc.pdf"
    entries = []
    entries, _ = upsert_entry(entries, url, p, "example.com")
    entries = mark_analysed(entries, url, {"Accessible": True})
    # Simulate file update
    p.write_bytes(b"updated content")
    entries, needs_scan = upsert_entry(entries, url, p, "example.com")
    assert needs_scan is True
    assert entries[0]["status"] == "pending"


def test_upsert_refreshes_file_size_on_unchanged_file(tmp_path):
    """Upsert should keep file_size_bytes in sync even when MD5 is unchanged."""
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"abc123")
    url = "https://example.com/doc.pdf"
    entries = []
    entries, _ = upsert_entry(entries, url, p, "example.com")
    entries = mark_analysed(entries, url, {"Accessible": True})

    # Simulate an old entry without file_size_bytes.
    entries[0].pop("file_size_bytes", None)
    entries, needs_scan = upsert_entry(entries, url, p, "example.com")

    assert needs_scan is False
    assert entries[0]["file_size_bytes"] == p.stat().st_size


def test_upsert_stores_notes_on_new_entry(tmp_pdf):
    entries = []
    entries, _ = upsert_entry(
        entries, "https://example.com/doc.pdf", tmp_pdf, "example.com",
        notes="Govt accessibility audit"
    )
    assert entries[0]["notes"] == "Govt accessibility audit"


def test_upsert_updates_notes_on_existing_unchanged_entry(tmp_pdf):
    entries = []
    entries, _ = upsert_entry(entries, "https://example.com/doc.pdf", tmp_pdf, "example.com")
    entries = mark_analysed(entries, "https://example.com/doc.pdf", {"Accessible": True})
    # Re-upsert with same content but new notes
    entries, _ = upsert_entry(
        entries, "https://example.com/doc.pdf", tmp_pdf, "example.com",
        notes="Updated notes"
    )
    assert entries[0]["notes"] == "Updated notes"


# ---------------------------------------------------------------------------
# mark_analysed / mark_error
# ---------------------------------------------------------------------------

def test_mark_analysed(tmp_pdf):
    entry = build_entry("https://example.com/a.pdf", tmp_pdf, "example.com")
    entries = [entry]
    report = {"Accessible": True, "TaggedTest": "Pass"}
    entries = mark_analysed(entries, "https://example.com/a.pdf", report, ["some log"])
    assert entries[0]["status"] == "analysed"
    assert entries[0]["report"]["Accessible"] is True  # pylint: disable=unsubscriptable-object
    assert entries[0]["errors"] == ["some log"]


def test_mark_error(tmp_pdf):
    entry = build_entry("https://example.com/b.pdf", tmp_pdf, "example.com")
    entries = [entry]
    entries = mark_error(entries, "https://example.com/b.pdf", ["PdfError: broken"])
    assert entries[0]["status"] == "error"
    assert "PdfError: broken" in entries[0]["errors"]


def test_mark_error_records_machine_readable_kind(tmp_pdf):
    entry = build_entry("https://example.com/b.pdf", tmp_pdf, "example.com")
    entries = mark_error(
        [entry],
        "https://example.com/b.pdf",
        ["File too large to analyse"],
        crawler_version="original",
        error_kind="oversized_file",
    )
    assert entries[0]["analyses"]["original"]["error_kind"] == "oversized_file"


# ---------------------------------------------------------------------------
# pending_entries
# ---------------------------------------------------------------------------

def test_pending_entries_filter(tmp_pdf):
    e1 = build_entry("https://example.com/p.pdf", tmp_pdf, "example.com")
    e2 = build_entry("https://example.com/q.pdf", tmp_pdf, "example.com")
    e2["status"] = "analysed"
    result = pending_entries([e1, e2])
    assert len(result) == 1
    assert result[0]["url"] == "https://example.com/p.pdf"


def test_pending_entries_filter_per_engine(tmp_pdf):
    """pending_entries must be engine-aware when analyses are present."""
    e = build_entry("https://example.com/p.pdf", tmp_pdf, "example.com")
    e["analyses"]["original"]["status"] = "analysed"
    e["status"] = "analysed"
    e["report"] = {"Accessible": True}
    # Bloom has never run yet, so it must still be pending for bloom.
    assert pending_entries([e], crawler_version="original") == []
    bloom_pending = pending_entries([e], crawler_version="bloom")
    assert len(bloom_pending) == 1
    assert bloom_pending[0]["url"] == "https://example.com/p.pdf"


def test_pending_entries_does_not_borrow_original_result_for_bloom(tmp_pdf):
    """A legacy original-only entry still needs a bloom analysis."""
    entry = build_entry("https://example.com/p.pdf", tmp_pdf, "example.com")
    del entry["analyses"]
    entry["status"] = "analysed"
    entry["report"] = {"Accessible": True}

    assert pending_entries([entry], crawler_version="original") == []
    assert [e["url"] for e in pending_entries([entry], crawler_version="bloom")] == [
        "https://example.com/p.pdf"
    ]
    assert needs_analysis(entry, tmp_pdf, crawler_version="bloom") is True


def test_get_engine_analysis_does_not_borrow_missing_engine_result(tmp_pdf):
    """A top-level bloom report is not evidence that original was analysed."""
    entry = build_entry(
        "https://example.com/p.pdf", tmp_pdf, "example.com", crawler_version="bloom"
    )
    entry = mark_analysed(
        [entry],
        entry["url"],
        {"Accessible": False, "TaggedTest": "Fail"},
        crawler_version="bloom",
    )[0]

    assert get_engine_analysis(entry, "bloom")["status"] == "analysed"
    original = get_engine_analysis(entry, "original")
    assert original["status"] == "pending"
    assert original["report"] is None
    assert pending_entries([entry], crawler_version="original") == [entry]


def test_get_engine_analysis_keeps_original_legacy_migration(tmp_pdf):
    entry = build_entry("https://example.com/legacy.pdf", tmp_pdf, "example.com")
    entry["analyses"]["original"]["status"] = "pending"
    entry["status"] = "analysed"
    entry["report"] = {"Accessible": True}
    migrated = get_engine_analysis(entry, "original")
    assert migrated["status"] == "analysed"
    assert migrated["report"] == {"Accessible": True}
    assert pending_entries([entry], crawler_version="original") == []


# ---------------------------------------------------------------------------
# needs_analysis
# ---------------------------------------------------------------------------

def test_needs_analysis_pending(tmp_pdf):
    entry = build_entry("https://example.com/x.pdf", tmp_pdf, "example.com")
    assert needs_analysis(entry, tmp_pdf) is True


def test_needs_analysis_analysed_same_md5(tmp_pdf):
    entry = build_entry("https://example.com/x.pdf", tmp_pdf, "example.com")
    entry["status"] = "analysed"
    entry["analyses"]["original"]["status"] = "analysed"
    assert needs_analysis(entry, tmp_pdf) is False


def test_needs_analysis_engine_specific(tmp_pdf):
    """needs_analysis should return True for engines that have not analysed yet."""
    entry = build_entry("https://example.com/x.pdf", tmp_pdf, "example.com")
    entry["status"] = "analysed"
    entry["analyses"]["original"]["status"] = "analysed"
    assert needs_analysis(entry, tmp_pdf, crawler_version="original") is False
    assert needs_analysis(entry, tmp_pdf, crawler_version="bloom") is True


def test_upsert_engine_aware_skip_and_rescan(tmp_pdf):
    """Same file should skip for analysed engine and rescan for other engine."""
    url = "https://example.com/doc.pdf"
    entries = []
    entries, _ = upsert_entry(entries, url, tmp_pdf, "example.com", crawler_version="original")
    entries = mark_analysed(
        entries,
        url,
        {"Accessible": True},
        crawler_version="original",
    )

    # Original should skip because already analysed.
    entries, needs_scan_original = upsert_entry(
        entries,
        url,
        tmp_pdf,
        "example.com",
        crawler_version="original",
    )
    assert needs_scan_original is False

    # Bloom should require scan on the same unchanged file.
    entries, needs_scan_bloom = upsert_entry(
        entries,
        url,
        tmp_pdf,
        "example.com",
        crawler_version="bloom",
    )
    assert needs_scan_bloom is True


def test_upsert_does_not_migrate_bloom_results_to_original(tmp_pdf):
    """A top-level bloom result must not become the original engine result."""
    url = "https://example.com/bloom-only.pdf"
    entries = [build_entry(url, tmp_pdf, "example.com", crawler_version="bloom")]
    entries = mark_analysed(
        entries,
        url,
        {"Accessible": False, "TaggedTest": "Fail"},
        crawler_version="bloom",
    )

    entries, needs_scan = upsert_entry(
        entries, url, tmp_pdf, "example.com", crawler_version="original"
    )
    original = get_engine_analysis(entries[0], "original")
    assert needs_scan is True
    assert original["status"] == "pending"
    assert original["report"] is None
    assert get_engine_analysis(entries[0], "bloom")["status"] == "analysed"


def test_upsert_does_not_fill_pending_original_from_bloom_top_level(tmp_pdf):
    """A mixed-engine entry must keep the original engine pending."""
    url = "https://example.com/mixed.pdf"
    entries = [build_entry(url, tmp_pdf, "example.com", crawler_version="original")]
    entries = mark_analysed(
        entries,
        url,
        {"Accessible": False, "TaggedTest": "Fail"},
        crawler_version="bloom",
    )
    assert entries[0]["analyses"]["original"]["status"] == "pending"
    assert entries[0]["status"] == "analysed"

    entries, needs_scan = upsert_entry(
        entries, url, tmp_pdf, "example.com", crawler_version="original"
    )
    assert needs_scan is True
    assert entries[0]["analyses"]["original"]["status"] == "pending"


def test_needs_analysis_analysed_changed_md5(tmp_path):
    p = tmp_path / "f.pdf"
    p.write_bytes(b"v1")
    entry = build_entry("https://example.com/x.pdf", p, "example.com")
    entry["status"] = "analysed"
    p.write_bytes(b"v2")
    assert needs_analysis(entry, p) is True


# ---------------------------------------------------------------------------
# upsert_entry – notes on changed content (line 138)
# ---------------------------------------------------------------------------

def test_upsert_updates_notes_when_content_changes(tmp_path):
    """When a file's content changes, notes should also be updated."""
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"original content")
    url = "https://example.com/doc.pdf"
    entries = []
    entries, _ = upsert_entry(entries, url, p, "example.com")
    entries = mark_analysed(entries, url, {"Accessible": True})
    # Change file content
    p.write_bytes(b"updated content")
    entries, needs_scan = upsert_entry(entries, url, p, "example.com", notes="New notes")
    assert needs_scan is True
    assert entries[0].get("notes") == "New notes"


# ---------------------------------------------------------------------------
# mark_analysed / mark_error – unknown URL returns unchanged list
# ---------------------------------------------------------------------------

def test_mark_analysed_missing_url_returns_unchanged(tmp_pdf):
    """mark_analysed must return the unchanged list when the URL is not found."""
    entry = build_entry("https://example.com/a.pdf", tmp_pdf, "example.com")
    entries = [entry]
    result = mark_analysed(entries, "https://example.com/nonexistent.pdf", {"Accessible": True})
    # The list must be returned unchanged
    assert result is entries
    assert entries[0]["status"] == "pending"


def test_mark_error_missing_url_returns_unchanged(tmp_pdf):
    """mark_error must return the unchanged list when the URL is not found."""
    entry = build_entry("https://example.com/b.pdf", tmp_pdf, "example.com")
    entries = [entry]
    result = mark_error(entries, "https://example.com/nonexistent.pdf", ["some error"])
    assert result is entries
    assert entries[0]["status"] == "pending"


# ---------------------------------------------------------------------------
# libyaml and pure Python YAML code
# ---------------------------------------------------------------------------

@pytest.fixture(params=["default", "pure_python"])
def yaml_manifest(request, monkeypatch):
    """A fresh copy of the manifest module, with and without libyaml."""
    if request.param == "pure_python":
        for name in ("CSafeLoader", "CSafeDumper"):
            monkeypatch.delattr(yaml, name, raising=False)
    spec = importlib.util.spec_from_file_location(
        "manifest_under_test", manifest_module.__file__
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if request.param == "pure_python":
        assert module._SafeLoader is yaml.SafeLoader
        assert issubclass(module._NoAliasDumper, yaml.SafeDumper)
    return module


def test_libyaml_is_used_when_available():
    if not yaml.__with_libyaml__:
        pytest.skip("PyYAML was built without libyaml")
    assert manifest_module._SafeLoader is yaml.CSafeLoader
    assert issubclass(manifest_module._NoAliasDumper, yaml.CSafeDumper)


def test_yaml_code_paths_keep_values_and_emit_no_aliases(yaml_manifest, tmp_path):
    shared = {
        "Title": "Résumé – 日本語 😀",
        "Producer": "Engine v7\r\n; modified using iText® 5.5.12 ©2000-2017 " * 3,
        "Date": "2017-03-01 00:00:00+00:00",
        "Lang": "no",
        "Pages": 3,
        "Form": None,
        "Rules": [],
    }
    entries = [{"url": "https://example.com/a.pdf", "report": shared,
                "analyses": {"original": {"report": shared}}}]
    path = tmp_path / "manifest.yaml"
    yaml_manifest.save_manifest(entries, path)

    assert "id001" not in path.read_text(encoding="utf-8")
    assert yaml_manifest.load_manifest(path) == entries
    # Either implementation must be able to read what the other wrote.
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == entries
    assert load_manifest(path) == entries


def test_yaml_code_paths_repair_duplicate_anchors(yaml_manifest, tmp_path):
    path = tmp_path / "manifest.yaml"
    path.write_text(
        "- report: &id001 {A: 1}\n  copy: *id001\n"
        "- report: &id001 {A: 2}\n  copy: *id001\n",
        encoding="utf-8",
    )
    loaded = yaml_manifest.load_manifest(path)
    assert [entry["copy"]["A"] for entry in loaded] == [1, 2]
    assert "&id001_dup1" in path.read_text(encoding="utf-8")


def test_failed_attempts_are_counted_and_reset_by_a_new_scan(tmp_pdf):
    url = "https://example.com/a.pdf"
    entries, _ = upsert_entry([], url, tmp_pdf, "example.com")
    assert manifest_module.failed_attempts(entries[0]) == 0
    for expected in (1, 2):
        mark_error(entries, url, ["failed"], error_kind="timeout")
        assert manifest_module.failed_attempts(entries[0]) == expected

    entries, needs_scan = upsert_entry(entries, url, tmp_pdf, "example.com")
    assert needs_scan
    assert manifest_module.failed_attempts(entries[0]) == 0
    mark_error(entries, url, ["failed"])
    assert manifest_module.failed_attempts(entries[0]) == 1


def test_unreadable_files_saved_as_analysed_are_corrected_on_load(tmp_path):
    def entry(name, broken):
        report = {"BrokenFile": broken, "Accessible": None if broken else False}
        result = {"status": "analysed", "report": report, "errors": ["detail"]}
        return {
            "url": f"https://example.com/{name}.pdf", "site": "example.com", **result,
            "analyses": {"original": dict(result), "bloom": {"status": "pending"}},
        }

    path = tmp_path / "manifest.yaml"
    save_manifest([entry("damaged", True), entry("normal", False)], path)
    damaged, normal = load_manifest(path)
    record = damaged["analyses"]["original"]
    assert (damaged["status"], damaged["report"]) == ("error", None)
    assert (record["status"], record["report"]) == ("error", None)
    assert record["error_kind"] == "unreadable_file"
    assert "detail" in record["errors"][0]
    assert damaged["analyses"]["bloom"] == {"status": "pending"}
    assert normal == entry("normal", False)

    save_manifest([damaged, normal], path)
    assert load_manifest(path) == [damaged, normal]

    legacy = entry("legacy", True)
    del legacy["analyses"]
    save_manifest([legacy], path)
    record = load_manifest(path)[0]["analyses"]["original"]
    assert (record["status"], record["error_kind"]) == ("error", "unreadable_file")
