"""Tests for scripts/generate_report.py"""
# pylint: disable=import-outside-toplevel,protected-access,unused-argument
# pylint: disable=use-maxsplit-arg

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from generate_report import (
    _archive_asset_names,
    _external_domain,
    _fmt,
    _icon,
    _summary_stats,
    generate_csv,
    generate_html,
    generate_markdown,
    generate_structured_json,
    generate_issue_comment,
    generate_reports_index_html,
    main as generate_main,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_entry(url, status="analysed", accessible=True, totally=False,
                broken=False, exempt=False, site="example.com"):
    report = {
        "Accessible": accessible,
        "TotallyInaccessible": totally,
        "BrokenFile": broken,
        "Exempt": exempt,
        "TaggedTest": "Pass" if accessible else "Fail",
        "EmptyTextTest": "Pass",
        "ProtectedTest": "Pass",
        "TitleTest": "Pass" if accessible else "Fail",
        "LanguageTest": "Pass" if accessible else "Fail",
        "BookmarksTest": "Pass",
        "Pages": 5,
    }
    return {
        "url": url,
        "filename": url.split("/")[-1],
        "site": site,
        "status": status,
        "report": report if status == "analysed" else None,
        "errors": [],
    }


# ---------------------------------------------------------------------------
# _summary_stats
# ---------------------------------------------------------------------------

def test_summary_stats_totals():
    entries = [
        _make_entry("https://a.com/1.pdf", accessible=True),
        _make_entry("https://a.com/2.pdf", accessible=False, totally=True),
        _make_entry("https://a.com/3.pdf", status="pending"),
        _make_entry("https://a.com/4.pdf", status="error"),
    ]
    stats = _summary_stats(entries)
    assert stats["total_files"] == 4
    assert stats["analysed"] == 2
    assert stats["pending"] == 1
    assert stats["errored"] == 1
    assert stats["accessible"] == 1
    assert stats["totally_inaccessible"] == 1


def test_summary_stats_empty():
    stats = _summary_stats([])
    assert stats["total_files"] == 0
    assert stats["analysed"] == 0


def test_summary_stats_sites():
    entries = [
        _make_entry("https://a.com/1.pdf", site="a.com"),
        _make_entry("https://a.com/2.pdf", site="a.com"),
        _make_entry("https://b.com/1.pdf", site="b.com"),
    ]
    stats = _summary_stats(entries)
    assert stats["sites"]["a.com"] == 2
    assert stats["sites"]["b.com"] == 1


# ---------------------------------------------------------------------------
# generate_markdown
# ---------------------------------------------------------------------------

def test_generate_markdown_contains_header():
    entries = [_make_entry("https://example.com/doc.pdf")]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "# PDF Accessibility Scan Report" in md


def test_generate_markdown_shows_file_link():
    entries = [_make_entry("https://example.com/my-doc.pdf")]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "my-doc.pdf" in md
    assert "https://example.com/my-doc.pdf" in md


def test_generate_markdown_no_analysed_shows_placeholder():
    entries = [_make_entry("https://example.com/doc.pdf", status="pending")]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "No analysed files yet" in md


def test_generate_markdown_errors_section():
    entry = _make_entry("https://example.com/broken.pdf")
    entry["errors"] = ["PdfError: corrupt stream"]
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "PdfError: corrupt stream" in md


def test_generate_markdown_summary_table():
    entries = [_make_entry("https://example.com/a.pdf")]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "Total files tracked" in md
    assert "| 1 |" in md


# ---------------------------------------------------------------------------
# generate_issue_comment
# ---------------------------------------------------------------------------

def test_issue_comment_contains_crawl_url():
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/1",
    )
    # The crawl URL should appear in the comment header (wrapped in backticks)
    assert "`https://example.com`" in comment


def test_issue_comment_partial_heading_does_not_claim_completion():
    entries = [
        _make_entry("https://example.com/done.pdf"),
        _make_entry("https://example.com/waiting.pdf", status="pending"),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "Accessibility analysis incomplete" in comment
    assert "partial report" in comment
    assert "Accessibility analysis complete" not in comment


def test_issue_comment_error_heading_does_not_claim_completion():
    entries = [
        _make_entry("https://example.com/done.pdf"),
        _make_entry("https://example.com/failed.pdf", status="error"),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "Accessibility analysis incomplete" in comment
    assert "not a complete report" in comment
    assert "Accessibility analysis complete" not in comment


def test_issue_comment_summary_counts():
    entries = [
        _make_entry("https://a.com/1.pdf", accessible=True),
        _make_entry("https://a.com/2.pdf", accessible=False),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://a.com",
        pages_base="",
        run_url="",
    )
    assert "| 2 |" in comment  # total PDFs
    assert "| 1 |" in comment  # accessible count


def test_issue_comment_site_filter():
    entries = [
        _make_entry("https://a.com/1.pdf", site="a.com"),
        _make_entry("https://b.com/1.pdf", site="b.com"),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://a.com",
        pages_base="",
        run_url="",
        site_filter="a.com",
    )
    # Only a.com's PDF appears in the table
    assert "a.com/1.pdf" in comment
    assert "b.com/1.pdf" not in comment


def test_issue_comment_contains_report_links():
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/99",
    )
    assert "report.md" in comment
    assert "report.json" in comment
    assert "report_structured.json" in comment
    # Without archive_name the cumulative report.html should be linked
    assert "report.html" in comment
    assert "reports.html" in comment
    assert "actions/runs/99" in comment


def test_issue_comment_uses_archive_link_when_archive_name_provided():
    """When archive_name is supplied, the HTML link should point to the per-scan
    archive rather than the cumulative report.html."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/99",
        archive_name="2026-01-01_00-00-00-000_example_com.html",
    )
    archive_assets = _archive_asset_names("2026-01-01_00-00-00-000_example_com")
    assert "reports/2026-01-01_00-00-00-000_example_com.html" in comment
    # The cumulative report.html should NOT be the HTML report link
    assert "/report.html" not in comment
    # Site-specific bundle links should be present
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['json']}" in comment
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['structured']}" in comment
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['csv']}" in comment
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['manifest']}" in comment
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['crawled_urls']}" in comment
    assert f"reports/2026-01-01_00-00-00-000_example_com/{archive_assets['zip']}" in comment
    # Reports history remains available
    assert "reports.html" in comment
    # Cumulative report assets must not be listed in site-specific issue comments
    assert "reports/report.md" not in comment
    assert "reports/report.json" not in comment
    assert "reports/report_structured.json" not in comment
    assert "reports/report.csv" not in comment
    assert "reports/manifest.yaml" not in comment
    assert "reports/crawled_urls.csv" not in comment


def test_issue_comment_no_archive_name_falls_back_to_cumulative_html():
    """Without archive_name the HTML report link should be the cumulative report.html."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="",
    )
    assert "report.html" in comment
    assert "Site-specific HTML report" not in comment


def test_issue_comment_archive_links_include_lang_query_when_default_lang_set():
    """Site-specific HTML/history links should include ?lang when default_lang is provided."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="",
        archive_name="2026-01-01_00-00-00-000_example_com.html",
        default_lang="fr",
    )
    assert "reports/2026-01-01_00-00-00-000_example_com.html?lang=fr" in comment
    assert "reports.html?lang=fr" in comment


def test_issue_comment_fallback_html_links_include_lang_query_when_default_lang_set():
    """Fallback HTML/history links should include ?lang when default_lang is provided."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="",
        default_lang="fr",
    )
    assert "report.html?lang=fr" in comment
    assert "reports.html?lang=fr" in comment


def test_issue_comment_pdf_table_rows():
    entries = [_make_entry("https://example.com/my.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "my.pdf" in comment
    assert "✅" in comment  # accessible pass icon


def test_issue_comment_truncates_large_lists():
    entries = [
        _make_entry(f"https://example.com/{i}.pdf")
        for i in range(50)
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        max_files=10,
    )
    assert "more PDFs" in comment


# ---------------------------------------------------------------------------
# _external_domain helper
# ---------------------------------------------------------------------------

def test_external_domain_same_site_returns_empty():
    """PDF hosted on the seed site must return an empty string."""
    entry = _make_entry("https://example.com/doc.pdf", site="example.com")
    assert _external_domain(entry) == ""


def test_external_domain_subdomain_returns_empty():
    """A subdomain of the seed site is not considered external."""
    entry = _make_entry("https://files.example.com/doc.pdf", site="example.com")
    assert _external_domain(entry) == ""


def test_external_domain_different_host_returns_hostname():
    """A PDF on a completely different host must return that host."""
    entry = _make_entry("https://cdn.othergov.org/doc.pdf", site="example.com")
    assert _external_domain(entry) == "cdn.othergov.org"


def test_external_domain_strips_www():
    """www. is stripped from both the PDF host and the seed site for comparison."""
    entry = _make_entry("https://www.example.com/doc.pdf", site="example.com")
    assert _external_domain(entry) == ""


def test_external_domain_missing_fields_returns_empty():
    """Missing url or site fields must return an empty string (no crash)."""
    assert _external_domain({}) == ""
    assert _external_domain({"url": "https://a.com/f.pdf"}) == ""
    assert _external_domain({"site": "a.com"}) == ""


# ---------------------------------------------------------------------------
# External domain indication – Markdown, CSV, issue comment, HTML
# ---------------------------------------------------------------------------

def _make_external_entry():
    """Return an analysed entry where the PDF is hosted on an external domain."""
    entry = _make_entry("https://cdn.othergov.org/annual-report.pdf", site="gov.ca")
    return entry


def test_generate_markdown_shows_ext_indicator_for_external_pdf():
    """Markdown file table must show '*(ext: …)*' in the Site column for external PDFs."""
    entry = _make_external_entry()
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "ext: cdn.othergov.org" in md


def test_generate_markdown_no_ext_indicator_for_same_site_pdf():
    """No '*(ext: …)*' must appear when the PDF is on the seed site."""
    entry = _make_entry("https://example.com/doc.pdf", site="example.com")
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "ext:" not in md


def test_generate_csv_has_external_domain_column():
    """CSV must include an 'external_domain' column."""
    entry = _make_external_entry()
    csv_text = generate_csv([entry])
    assert "external_domain" in csv_text.splitlines()[0]


def test_generate_csv_external_domain_populated_for_external_pdf():
    """CSV external_domain field must contain the external host for external PDFs."""
    entry = _make_external_entry()
    csv_text = generate_csv([entry])
    lines = csv_text.splitlines()
    header = lines[0].split(",")
    col_idx = header.index("external_domain")
    row = lines[1].split(",")
    assert row[col_idx] == "cdn.othergov.org"


def test_generate_csv_external_domain_empty_for_same_site_pdf():
    """CSV external_domain field must be empty when the PDF is on the seed site."""
    entry = _make_entry("https://example.com/doc.pdf", site="example.com")
    csv_text = generate_csv([entry])
    lines = csv_text.splitlines()
    header = lines[0].split(",")
    col_idx = header.index("external_domain")
    row = lines[1].split(",")
    assert row[col_idx] == ""


def test_generate_structured_json_shape():
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    data = generate_structured_json([entry], stats)
    assert "generated_at" in data
    assert "summary" in data
    assert "files" in data
    assert len(data["files"]) == 1
    first = data["files"][0]
    assert "structured_report" in first
    assert "structured_report_compatible" in first


def test_issue_comment_shows_ext_label_for_external_pdf():
    """Issue comment PDF table must include '*(ext: …)*' for externally hosted PDFs."""
    entry = _make_external_entry()
    comment = generate_issue_comment(
        [entry],
        crawl_url="https://gov.ca",
        pages_base="",
        run_url="",
    )
    assert "ext: cdn.othergov.org" in comment


def test_issue_comment_no_ext_label_for_same_site_pdf():
    """No '*(ext: …)*' must appear in issue comment when the PDF is on the seed site."""
    entry = _make_entry("https://example.com/doc.pdf", site="example.com")
    comment = generate_issue_comment(
        [entry],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "ext:" not in comment


def test_issue_comment_zero_pdfs_mentions_external_hosting():
    """The 'no PDFs found' diagnostic must mention external hosting instead of 'Different subdomain'."""
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/1",
        pages_crawled=5,
    )
    assert "External hosting" in comment
    assert "Different subdomain" not in comment


def test_generate_html_buildrow_has_external_domain_js():
    """HTML report's buildRow JS function must compute and display the external domain."""
    entry = _make_external_entry()
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    # The JS must contain the extDomain logic
    assert "extDomain" in html
    assert "no_follow" not in html  # spider meta – must not leak into HTML report


# ---------------------------------------------------------------------------
# generate_html
# ---------------------------------------------------------------------------

def test_generate_html_is_valid_html():
    entries = [_make_entry("https://example.com/doc.pdf")]
    stats = _summary_stats(entries)
    html = generate_html(entries, stats)
    assert html.startswith("<!DOCTYPE html>")
    assert "<html" in html
    assert "</html>" in html


def test_generate_html_embeds_json_data():
    entries = [_make_entry("https://example.com/doc.pdf")]
    stats = _summary_stats(entries)
    html = generate_html(entries, stats)
    # The JSON data block should be present
    assert 'id="report-data"' in html
    assert "https://example.com/doc.pdf" in html


def test_generate_html_empty_manifest():
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert "<!DOCTYPE html>" in html
    # Empty state message should be present in the JS
    assert "No scan data available yet" in html


def test_generate_html_contains_back_link():
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'href="./"' in html


def test_generate_html_notes_column_removed():
    """Notes column must no longer appear in the HTML report."""
    entry = _make_entry("https://example.com/doc.pdf")
    entry["notes"] = "Test notes for this scan"
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert '>Notes<' not in html


def test_generate_html_has_published_date_column():
    """Published Date column must appear in the HTML report."""
    entry = _make_entry("https://example.com/doc.pdf")
    entry["report"]["Date"] = "2021-05-10 08:00:00+00:00"
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert "Published Date" in html
    assert "2021-05-10" in html


def test_generate_html_has_sortable_headers():
    """Column headers in the PDF details table must have data-col attributes for sorting."""
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    # JS template uses data-col attribute on sortable headers
    assert 'data-col=' in html
    # Column key definitions must appear in the JS colDefs array
    assert "key: 'file'" in html
    assert "key: 'accessible'" in html
    assert "key: 'date'" in html


def test_generate_html_words_images_hidden_when_no_data():
    """JS must use hasWords/hasImages flags to conditionally show those columns."""
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    # These variables guard the conditional column rendering
    assert 'hasWords' in html
    assert 'hasImages' in html


def test_generate_html_words_images_shown_when_data_present():
    """Words and Images column key defs must be in JS when colDefs.push is present."""
    entry = _make_entry("https://example.com/doc.pdf")
    entry["report"]["Words"] = 500
    entry["report"]["Images"] = 3
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    # The JS push code for optional columns must be present
    assert "key: 'words'" in html
    assert "key: 'images'" in html


def test_generate_html_custom_back_url():
    stats = _summary_stats([])
    html = generate_html([], stats, back_url="../reports.html", back_label="Back to reports index")
    assert 'href="../reports.html"' in html
    assert "Back to reports index" in html


def test_generate_html_default_back_link_unchanged():
    """Existing default back-link behaviour must not be broken."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'href="./"' in html
    assert "Back to submission form" in html


# ---------------------------------------------------------------------------
# generate_reports_index_html
# ---------------------------------------------------------------------------

def test_generate_reports_index_html_is_valid_html():
    html = generate_reports_index_html([])
    assert html.startswith("<!DOCTYPE html>")
    assert "<html" in html
    assert "</html>" in html


def test_generate_reports_index_html_empty_state():
    html = generate_reports_index_html([])
    assert "No scan reports yet" in html


def test_generate_reports_index_html_fetches_index_json():
    """The page should load report data dynamically via fetch, not embed it."""
    html = generate_reports_index_html([])
    assert "fetch('reports/index.json')" in html
    # Data must NOT be inlined in a JSON script block
    assert 'id="reports-index"' not in html


def test_generate_reports_index_html_contains_back_link():
    html = generate_reports_index_html([])
    assert 'href="./"' in html


def test_generate_reports_index_html_accepts_reports_argument():
    """generate_reports_index_html accepts a list for API compatibility and returns valid HTML."""
    reports = [
        {
            "date": "2024-02-01T00:00:00+00:00",
            "site": "beta.com",
            "crawl_url": "https://beta.com",
            "run_url": "",
            "archive_file": "2024-02-01_00-00-00_beta.com.html",
            "total": 5,
            "analysed": 5,
            "accessible": 2,
        },
    ]
    html = generate_reports_index_html(reports)
    assert html.startswith("<!DOCTYPE html>")
    assert "fetch('reports/index.json')" in html


def test_generate_reports_index_html_no_workflow_link():
    """The 'Workflow' link must have been removed from the reports index template."""
    html = generate_reports_index_html([])
    # The old "Workflow" link text and its run_url binding must be gone
    assert "Workflow</a>" not in html
    assert "run_url" not in html


def test_generate_reports_index_html_has_issue_link():
    """The reports index template must render an issue link from the issue_url field."""
    html = generate_reports_index_html([])
    # JS that references issue_url to build the link
    assert "issue_url" in html
    assert "issueLabel" in html


def test_generate_reports_index_html_keeps_rerun_history():
    """The reports index must keep reruns instead of collapsing to latest only."""
    html = generate_reports_index_html([])
    assert "enrichRunInfo" in html
    assert "deduplicateReports" not in html


def test_generate_reports_index_html_shows_run_and_engine_columns():
    """The reports index must expose run history and engine/veraPDF visibility."""
    html = generate_reports_index_html([])
    assert "data-label=\"Run\"" in html
    assert "data-label=\"Engines\"" in html
    assert "data-label=\"veraPDF\"" in html
    assert "hasVeraPDF" in html


def test_generate_reports_index_html_has_sortable_headers():
    """The reports index table headers must be keyboard/mouse sortable."""
    html = generate_reports_index_html([])
    assert "bindSorting" in html
    assert "updateHeaders" in html
    assert "class=\"sortable\"" in html


def test_generate_reports_index_html_issue_number_in_link():
    """The issue link text must include the issue number extracted from the URL."""
    html = generate_reports_index_html([])
    # JS that extracts the issue number to display as '#NNN'
    assert "issueNum" in html
    assert "_issue_num" in html


def test_generate_html_has_conditional_verapdf_columns():
    """Detailed HTML report must only show veraPDF columns when data exists."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert "hasVeraPDF" in html
    assert "verapdf_status" in html
    assert "vPDF Fail" in html


# ---------------------------------------------------------------------------
# Social media metatags
# ---------------------------------------------------------------------------

def test_generate_html_has_og_title():
    """generate_html must include an Open Graph title metatag."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'property="og:title"' in html
    assert 'PDF Accessibility Scan Results' in html


def test_generate_html_has_og_description():
    """generate_html must include an Open Graph description metatag."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'property="og:description"' in html


def test_generate_html_has_og_type():
    """generate_html must include an Open Graph type metatag."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'property="og:type"' in html


def test_generate_html_has_og_site_name():
    """generate_html must include an Open Graph site_name metatag."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'property="og:site_name"' in html
    assert 'PDF Accessibility Crawler' in html


def test_generate_html_has_twitter_card():
    """generate_html must include a Twitter Card metatag (used by many platforms)."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'name="twitter:card"' in html
    assert 'name="twitter:title"' in html
    assert 'name="twitter:description"' in html


def test_generate_html_has_description_meta():
    """generate_html must include a standard description metatag."""
    stats = _summary_stats([])
    html = generate_html([], stats)
    assert 'name="description"' in html


def test_generate_reports_index_html_has_og_title():
    """generate_reports_index_html must include an Open Graph title metatag."""
    html = generate_reports_index_html([])
    assert 'property="og:title"' in html
    assert 'PDF Accessibility Scan Reports' in html


def test_generate_reports_index_html_has_og_description():
    """generate_reports_index_html must include an Open Graph description metatag."""
    html = generate_reports_index_html([])
    assert 'property="og:description"' in html


def test_generate_reports_index_html_has_og_url():
    """generate_reports_index_html must include an Open Graph URL metatag."""
    html = generate_reports_index_html([])
    assert 'property="og:url"' in html
    assert 'mgifford.github.io/pdf-crawler' in html


def test_generate_reports_index_html_has_og_site_name():
    """generate_reports_index_html must include an Open Graph site_name metatag."""
    html = generate_reports_index_html([])
    assert 'property="og:site_name"' in html
    assert 'PDF Accessibility Crawler' in html


def test_generate_reports_index_html_has_twitter_card():
    """generate_reports_index_html must include a Twitter Card metatag (used by many platforms)."""
    html = generate_reports_index_html([])
    assert 'name="twitter:card"' in html
    assert 'name="twitter:title"' in html
    assert 'name="twitter:description"' in html


def test_generate_reports_index_html_has_description_meta():
    """generate_reports_index_html must include a standard description metatag."""
    html = generate_reports_index_html([])
    assert 'name="description"' in html
# ---------------------------------------------------------------------------

def test_generate_csv_has_header():
    entries = [_make_entry("https://example.com/doc.pdf")]
    csv_text = generate_csv(entries)
    first_line = csv_text.splitlines()[0]
    assert "url" in first_line
    assert "filename" in first_line
    assert "site" in first_line
    assert "accessible" in first_line
    assert "pages" in first_line


def test_generate_csv_one_row_per_entry():
    entries = [
        _make_entry("https://a.com/1.pdf"),
        _make_entry("https://a.com/2.pdf"),
        _make_entry("https://b.com/1.pdf"),
    ]
    csv_text = generate_csv(entries)
    lines = [l for l in csv_text.splitlines() if l]
    # header + 3 data rows
    assert len(lines) == 4


def test_generate_csv_empty_manifest():
    csv_text = generate_csv([])
    lines = [l for l in csv_text.splitlines() if l]
    # header only
    assert len(lines) == 1


def test_generate_csv_contains_url():
    entries = [_make_entry("https://example.com/my-doc.pdf")]
    csv_text = generate_csv(entries)
    assert "https://example.com/my-doc.pdf" in csv_text


def test_generate_csv_pending_entry_has_empty_report_fields():
    entry = _make_entry("https://example.com/pending.pdf", status="pending")
    csv_text = generate_csv([entry])
    lines = csv_text.splitlines()
    data_row = lines[1]
    # accessible field should be empty for a pending entry
    assert "pending" in data_row


def test_generate_csv_errors_joined_with_semicolon():
    entry = _make_entry("https://example.com/bad.pdf")
    entry["errors"] = ["error one", "error two"]
    csv_text = generate_csv([entry])
    assert "error one; error two" in csv_text


def test_generate_csv_accessible_values():
    accessible_entry = _make_entry("https://example.com/good.pdf", accessible=True)
    inaccessible_entry = _make_entry("https://example.com/bad.pdf", accessible=False)
    csv_text = generate_csv([accessible_entry, inaccessible_entry])
    assert "True" in csv_text
    assert "False" in csv_text


def test_issue_comment_contains_csv_link():
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/99",
    )
    assert "report.csv" in comment


# ---------------------------------------------------------------------------
# generate_issue_comment – pages_crawled
# ---------------------------------------------------------------------------


def test_issue_comment_shows_pages_crawled_when_provided():
    """Issue comment must include a 'URLs crawled' row when pages_crawled > 0."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://org.github.io/repo",
        run_url="https://github.com/org/repo/actions/runs/1",
        pages_crawled=42,
    )
    assert "URLs crawled" in comment
    assert "42" in comment


def test_issue_comment_omits_pages_crawled_when_zero():
    """Issue comment must NOT include a 'URLs crawled' row when pages_crawled is 0."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://org.github.io/repo",
        run_url="https://github.com/org/repo/actions/runs/1",
        pages_crawled=0,
    )
    assert "URLs crawled" not in comment


def test_issue_comment_includes_crawled_urls_csv_link():
    """Issue comment must always include a link to the crawled_urls.csv."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="https://org.github.io/repo",
        run_url="https://github.com/org/repo/actions/runs/1",
    )
    assert "crawled_urls.csv" in comment


# ---------------------------------------------------------------------------
# generate_issue_comment – zero PDFs found diagnostic
# ---------------------------------------------------------------------------


def test_issue_comment_zero_pdfs_zero_pages_shows_blocked_warning():
    """When 0 PDFs and 0 pages crawled, the comment must warn that the site
    may have blocked the crawler and link to the workflow run."""
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="https://org.github.io/repo",
        run_url="https://github.com/org/repo/actions/runs/99",
        pages_crawled=0,
    )
    assert "No PDFs were found" in comment
    assert "no pages could be visited" in comment.lower()
    assert "actions/runs/99" in comment


def test_issue_comment_zero_pdfs_with_pages_shows_reasons():
    """When 0 PDFs but pages were crawled, the comment must list common reasons
    why PDFs might not have been discovered."""
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="https://org.github.io/repo",
        run_url="https://github.com/org/repo/actions/runs/77",
        pages_crawled=20,
    )
    assert "No PDFs were found" in comment
    assert "20" in comment
    # Should mention JavaScript navigation as a common cause
    assert "JavaScript" in comment
    # Should include a link to the workflow run
    assert "actions/runs/77" in comment


def test_issue_comment_zero_pdfs_singular_page():
    """Plural/singular: '1 page' (not '1 pages') when exactly one page crawled."""
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=1,
    )
    assert "1 page" in comment
    assert "1 pages" not in comment


def test_issue_comment_nonzero_pdfs_no_diagnostic():
    """When PDFs are found the diagnostic block must NOT appear."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=50,
    )
    assert "No PDFs were found" not in comment


# ---------------------------------------------------------------------------
# generate_issue_comment – spot_check diagnostics
# ---------------------------------------------------------------------------

def _make_spot_check(seed_status=200, robots_blocked=False, robots_disallows=None,
                sitemap_pdf_count=0, sitemap_pdf_samples=None, error=""):
    """Return a minimal spot_check dict matching the structure from crawl.py."""
    return {
        "seed_status": seed_status,
        "robots_blocked": robots_blocked,
        "robots_disallows": robots_disallows or [],
        "sitemap_pdf_count": sitemap_pdf_count,
        "sitemap_pdf_samples": sitemap_pdf_samples or [],
        "error": error,
    }


def test_spot_check_seed_unreachable_shown_in_comment():
    """When spot_check shows seed_status=None, the comment mentions it."""
    sc = _make_spot_check(seed_status=None, error="Seed URL probe failed: timeout")
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "could not connect" in comment.lower()


def test_spot_check_seed_4xx_shown_in_comment():
    """When spot_check shows HTTP 403, the comment mentions the status."""
    sc = _make_spot_check(seed_status=403)
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "403" in comment


def test_spot_check_seed_2xx_shown_in_comment():
    """When spot_check shows HTTP 200, the comment reflects reachability."""
    sc = _make_spot_check(seed_status=200)
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "200" in comment


def test_spot_check_robots_blocked_shown_in_comment():
    """When robots.txt blocks crawlers, the comment calls it out."""
    sc = _make_spot_check(robots_blocked=True, robots_disallows=["*"])
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "robots.txt" in comment
    assert "disallowed" in comment.lower()


def test_spot_check_sitemap_pdfs_shown_in_comment():
    """When sitemap.xml lists PDFs, the count and sample URLs appear in the comment."""
    sc = _make_spot_check(
        sitemap_pdf_count=3,
        sitemap_pdf_samples=[
            "https://example.com/a.pdf",
            "https://example.com/b.pdf",
            "https://example.com/c.pdf",
        ],
    )
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "3" in comment
    assert "https://example.com/a.pdf" in comment


def test_spot_check_no_sitemap_pdfs_shown_in_comment():
    """When sitemap.xml has no PDFs, the comment reflects that."""
    sc = _make_spot_check(sitemap_pdf_count=0)
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "sitemap" in comment.lower()


def test_spot_check_not_shown_when_pdfs_found():
    """Spot check diagnostics must NOT appear when PDFs are found."""
    sc = _make_spot_check(seed_status=403, robots_blocked=True)
    entries = [_make_entry("https://example.com/doc.pdf")]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=5,
        spot_check=sc,
    )
    assert "Automated diagnostics" not in comment


def test_spot_check_not_shown_when_pages_but_no_pdfs():
    """Spot check diagnostics are only for zero-pages crawls, not pages-crawled-but-no-PDFs."""
    sc = _make_spot_check(seed_status=403)
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=20,  # pages were visited
        spot_check=sc,
    )
    # The pages-crawled-but-no-PDFs block should appear, not the spot-check block.
    assert "JavaScript" in comment
    assert "Automated diagnostics" not in comment


def test_spot_check_none_does_not_crash():
    """Passing spot_check=None (default) must not raise and must produce the standard message."""
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="https://github.com/org/repo/actions/runs/1",
        pages_crawled=0,
        spot_check=None,
    )
    assert "No PDFs were found" in comment
    assert "Automated diagnostics" not in comment


def test_spot_check_search_pdf_blocked_shown_in_comment():
    """When search_pdf_count > 0, discovered-but-blocked URLs appear in the comment."""
    sc = {
        "seed_status": 403,
        "robots_blocked": False,
        "robots_disallows": [],
        "sitemap_pdf_count": 0,
        "sitemap_pdf_samples": [],
        "search_pdf_count": 5,
        "search_pdf_samples": ["https://example.com/a.pdf", "https://example.com/b.pdf"],
        "error": "",
    }
    comment = generate_issue_comment(
        [],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
        pages_crawled=0,
        spot_check=sc,
    )
    assert "Search engine results" in comment
    assert "5" in comment
    assert "https://example.com/a.pdf" in comment

def _make_manifest(tmp_path, entries=None):
    """Write a minimal YAML manifest and return its path."""
    if entries is None:
        entries = [
            {
                "url": "https://example.com/doc.pdf",
                "filename": "doc.pdf",
                "site": "example.com",
                "status": "analysed",
                "report": {
                    "Accessible": True,
                    "TotallyInaccessible": False,
                    "BrokenFile": False,
                    "Exempt": False,
                    "TaggedTest": "Pass",
                    "EmptyTextTest": "Pass",
                    "ProtectedTest": "Pass",
                    "TitleTest": "Pass",
                    "LanguageTest": "Pass",
                    "BookmarksTest": "Pass",
                    "Pages": 3,
                },
                "errors": [],
            }
        ]
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(yaml.dump(entries), encoding="utf-8")
    return str(manifest_path)


def test_main_stores_issue_url_in_index(tmp_path):
    """main() must store the issue_url in the index.json entry."""
    manifest = _make_manifest(tmp_path)
    archive_dir = tmp_path / "archive"
    html_dir = tmp_path / "html"
    issue_url = "https://github.com/owner/repo/issues/42#issuecomment-99999"

    generate_main(
        manifest_path=manifest,
        report_dir=str(tmp_path / "reports"),
        site_filter="example.com",
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        run_url="https://github.com/owner/repo/actions/runs/1",
        crawl_url="https://example.com",
        issue_url=issue_url,
    )

    index_path = archive_dir / "index.json"
    assert index_path.exists(), "index.json should be created"
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert data[0]["issue_url"] == issue_url


def test_main_stores_empty_issue_url_when_not_provided(tmp_path):
    """main() must store an empty issue_url when none is given."""
    manifest = _make_manifest(tmp_path)
    archive_dir = tmp_path / "archive"
    html_dir = tmp_path / "html"

    generate_main(
        manifest_path=manifest,
        report_dir=str(tmp_path / "reports"),
        site_filter="example.com",
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        run_url="https://github.com/owner/repo/actions/runs/1",
        crawl_url="https://example.com",
    )

    index_path = archive_dir / "index.json"
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert data[0].get("issue_url") == ""



def test_main_index_uses_per_site_stats(tmp_path):
    """index.json must store per-site counts, not cumulative totals across all sites."""
    import yaml

    # Manifest with two sites: 2 entries for site-a.com and 3 for site-b.com.
    # When running with --site site-a.com the index entry must reflect only
    # the 2 site-a.com entries, not the combined total of 5.
    entries = [
        {
            "url": "https://site-a.com/1.pdf",
            "filename": "1.pdf",
            "site": "site-a.com",
            "status": "analysed",
            "report": {
                "Accessible": True,
                "TotallyInaccessible": False,
                "BrokenFile": False,
                "Exempt": False,
                "TaggedTest": "Pass",
                "EmptyTextTest": "Pass",
                "ProtectedTest": "Pass",
                "TitleTest": "Pass",
                "LanguageTest": "Pass",
                "BookmarksTest": "Pass",
                "Pages": 1,
            },
            "errors": [],
        },
        {
            "url": "https://site-a.com/2.pdf",
            "filename": "2.pdf",
            "site": "site-a.com",
            "status": "analysed",
            "report": {
                "Accessible": False,
                "TotallyInaccessible": True,
                "BrokenFile": False,
                "Exempt": False,
                "TaggedTest": "Fail",
                "EmptyTextTest": "Pass",
                "ProtectedTest": "Pass",
                "TitleTest": "Fail",
                "LanguageTest": "Fail",
                "BookmarksTest": "Pass",
                "Pages": 2,
            },
            "errors": [],
        },
        {
            "url": "https://site-b.com/1.pdf",
            "filename": "b1.pdf",
            "site": "site-b.com",
            "status": "analysed",
            "report": {
                "Accessible": True,
                "TotallyInaccessible": False,
                "BrokenFile": False,
                "Exempt": False,
                "TaggedTest": "Pass",
                "EmptyTextTest": "Pass",
                "ProtectedTest": "Pass",
                "TitleTest": "Pass",
                "LanguageTest": "Pass",
                "BookmarksTest": "Pass",
                "Pages": 3,
            },
            "errors": [],
        },
        {
            "url": "https://site-b.com/2.pdf",
            "filename": "b2.pdf",
            "site": "site-b.com",
            "status": "analysed",
            "report": {"Accessible": True, "TotallyInaccessible": False, "BrokenFile": False,
                        "Exempt": False, "TaggedTest": "Pass", "EmptyTextTest": "Pass",
                        "ProtectedTest": "Pass", "TitleTest": "Pass", "LanguageTest": "Pass",
                        "BookmarksTest": "Pass", "Pages": 1},
            "errors": [],
        },
        {
            "url": "https://site-b.com/3.pdf",
            "filename": "b3.pdf",
            "site": "site-b.com",
            "status": "analysed",
            "report": {"Accessible": True, "TotallyInaccessible": False, "BrokenFile": False,
                        "Exempt": False, "TaggedTest": "Pass", "EmptyTextTest": "Pass",
                        "ProtectedTest": "Pass", "TitleTest": "Pass", "LanguageTest": "Pass",
                        "BookmarksTest": "Pass", "Pages": 2},
            "errors": [],
        },
    ]
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(yaml.dump(entries), encoding="utf-8")

    archive_dir = tmp_path / "archive"
    html_dir = tmp_path / "html"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(tmp_path / "reports"),
        site_filter="site-a.com",
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        run_url="https://github.com/owner/repo/actions/runs/1",
        crawl_url="https://site-a.com",
    )

    index_path = archive_dir / "index.json"
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert len(data) == 1
    entry = data[0]

    # Must reflect only site-a.com (2 entries), not all 5 entries
    assert entry["total"] == 2, (
        f"Expected total=2 (site-a.com only), got {entry['total']}"
    )
    assert entry["analysed"] == 2, (
        f"Expected analysed=2, got {entry['analysed']}"
    )
    assert entry["accessible"] == 1, (
        f"Expected accessible=1 (only first PDF is accessible), got {entry['accessible']}"
    )


def test_cli_accepts_issue_url_argument(tmp_path):
    """The --issue-url CLI argument must be accepted without error."""
    import subprocess
    script = Path(__file__).parent.parent / "scripts" / "generate_report.py"
    # Run with --help and verify --issue-url appears in the output
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "--issue-url" in result.stdout


# ---------------------------------------------------------------------------
# Words and Images columns
# ---------------------------------------------------------------------------

def _make_entry_with_words_images(url, words=None, images=None):
    """Return an analysed manifest entry with optional Words and Images fields."""
    entry = _make_entry(url)
    entry["report"]["Words"] = words
    entry["report"]["Images"] = images
    return entry


def test_generate_csv_has_words_and_images_columns():
    """CSV output must include 'words' and 'images' column headers."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=500, images=3)]
    csv_text = generate_csv(entries)
    first_line = csv_text.splitlines()[0]
    assert "words" in first_line
    assert "images" in first_line


def test_generate_csv_words_and_images_values():
    """CSV output must include the correct words and images values per entry."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=1234, images=7)]
    csv_text = generate_csv(entries)
    assert "1234" in csv_text
    assert "7" in csv_text


def test_generate_csv_words_and_images_empty_when_none():
    """CSV must produce empty strings for Words/Images when they are None."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=None, images=None)]
    csv_text = generate_csv(entries)
    lines = csv_text.splitlines()
    data_row = lines[1]
    # Both words and images are empty – verify they're not non-empty values
    assert "1234" not in data_row
    assert "7" not in data_row


def test_generate_markdown_shows_words_and_images_columns():
    """Markdown file table must include 'Words' and 'Images' column headers."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=200, images=4)]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "Words" in md
    assert "Images" in md


def test_generate_markdown_shows_words_and_images_values():
    """Markdown file table must include the word and image count values."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=999, images=2)]
    stats = _summary_stats(entries)
    md = generate_markdown(entries, stats)
    assert "999" in md
    assert "| 2 |" in md


def test_generate_html_shows_words_and_images_columns():
    """HTML report must include Words and Images column headers."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=300, images=5)]
    stats = _summary_stats(entries)
    html = generate_html(entries, stats)
    assert "Words" in html
    assert "Images" in html


def test_generate_html_shows_words_and_images_js_fields():
    """HTML report JavaScript must reference r.Words and r.Images."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf")]
    stats = _summary_stats(entries)
    html = generate_html(entries, stats)
    assert "r.Words" in html
    assert "r.Images" in html


def test_issue_comment_shows_words_and_images_columns():
    """Issue comment PDF table must include Words and Images columns."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=150, images=1)]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "Words" in comment
    assert "Images" in comment


def test_issue_comment_shows_words_and_images_values():
    """Issue comment must include the word and image count values."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=42, images=3)]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "42" in comment
    assert "3" in comment


def test_issue_comment_words_images_none_shows_dash():
    """Issue comment must show '—' when Words/Images are None."""
    entries = [_make_entry_with_words_images("https://example.com/doc.pdf", words=None, images=None)]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "—" in comment


# ---------------------------------------------------------------------------
# Dark / light mode support
# ---------------------------------------------------------------------------

def test_generate_html_has_dark_mode_css_variables():
    """HTML report must declare CSS custom properties for theming."""
    html = generate_html([], _summary_stats([]))
    assert "--color-bg" in html
    assert "--color-fg" in html
    assert "--color-link" in html


def test_generate_html_has_prefers_color_scheme_dark():
    """HTML report must include a dark-mode media query."""
    html = generate_html([], _summary_stats([]))
    assert "prefers-color-scheme: dark" in html


def test_generate_html_has_data_theme_dark_override():
    """HTML report must have a [data-theme=\"dark\"] CSS block for manual override."""
    html = generate_html([], _summary_stats([]))
    assert '[data-theme="dark"]' in html


def test_generate_html_has_theme_toggle_button():
    """HTML report must contain a theme-toggle button with aria-label."""
    html = generate_html([], _summary_stats([]))
    assert 'id="theme-toggle"' in html
    assert 'aria-label' in html


def test_generate_html_has_anti_fouc_script():
    """HTML report must include an inline script in <head> to prevent flash of unstyled content."""
    html = generate_html([], _summary_stats([]))
    head = html.split("</head>")[0]
    assert "localStorage.getItem('theme')" in head


def test_generate_html_has_color_scheme_meta():
    """HTML report must declare color-scheme: light dark on :root."""
    html = generate_html([], _summary_stats([]))
    assert "color-scheme: light dark" in html


def test_generate_reports_index_html_has_dark_mode_css_variables():
    """Reports index must declare CSS custom properties for theming."""
    html = generate_reports_index_html([])
    assert "--color-bg" in html
    assert "--color-fg" in html
    assert "--color-link" in html


def test_generate_reports_index_html_has_prefers_color_scheme_dark():
    """Reports index must include a dark-mode media query."""
    html = generate_reports_index_html([])
    assert "prefers-color-scheme: dark" in html


def test_generate_reports_index_html_has_data_theme_dark_override():
    """Reports index must have a [data-theme=\"dark\"] CSS block for manual override."""
    html = generate_reports_index_html([])
    assert '[data-theme="dark"]' in html


def test_generate_reports_index_html_has_theme_toggle_button():
    """Reports index must contain a theme-toggle button with aria-label."""
    html = generate_reports_index_html([])
    assert 'id="theme-toggle"' in html
    assert 'aria-label' in html


def test_generate_reports_index_html_has_anti_fouc_script():
    """Reports index must include an inline script in <head> to prevent FOUC."""
    html = generate_reports_index_html([])
    head = html.split("</head>")[0]
    assert "localStorage.getItem('theme')" in head


def test_generate_reports_index_html_has_color_scheme_meta():
    """Reports index must declare color-scheme: light dark on :root."""
    html = generate_reports_index_html([])
    assert "color-scheme: light dark" in html


def test_generate_html_has_language_switch_controls():
    """Single report page should expose EN/FR language switch controls."""
    html = generate_html([], _summary_stats([]))
    assert 'id="lang-en-report"' in html
    assert 'id="lang-fr-report"' in html
    assert "detectLang" in html
    assert "localStorage.setItem('lang'" in html


def test_generate_reports_index_html_has_language_switch_controls():
    """Reports index page should expose EN/FR language switch controls."""
    html = generate_reports_index_html([])
    assert 'id="lang-en-index"' in html
    assert 'id="lang-fr-index"' in html
    assert "detectLang" in html
    assert "localStorage.setItem('lang'" in html


# ---------------------------------------------------------------------------
# _fmt helper – None and unknown string branches (lines 44, 51)
# ---------------------------------------------------------------------------

def test_fmt_none_returns_na():
    """_fmt(None) must return the N/A placeholder string."""
    assert _fmt(None) == "—"


def test_fmt_unknown_string_returns_str():
    """_fmt with an unknown string must return str(value) unchanged."""
    assert _fmt("maybe") == "maybe"
    assert _fmt("unknown") == "unknown"
    assert _fmt("42") == "42"


# ---------------------------------------------------------------------------
# generate_markdown – pages_crawled in summary table (line 152)
# ---------------------------------------------------------------------------

def test_generate_markdown_with_pages_crawled():
    """When stats['pages_crawled'] > 0, the markdown summary must include that row."""
    entries = [_make_entry("https://example.com/doc.pdf")]
    stats = _summary_stats(entries)
    stats["pages_crawled"] = 99
    md = generate_markdown(entries, stats)
    assert "URLs crawled" in md
    assert "99" in md


# ---------------------------------------------------------------------------
# generate_issue_comment – pending and errored rows (lines 377, 379)
# ---------------------------------------------------------------------------

def test_issue_comment_shows_pending_row():
    """Issue comment must include a 'Pending analysis' row when pending entries exist."""
    entries = [
        _make_entry("https://example.com/done.pdf", status="analysed"),
        _make_entry("https://example.com/pending.pdf", status="pending"),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "Pending analysis" in comment


def test_issue_comment_shows_errors_row():
    """Issue comment must include a 'Errors' row when errored entries exist."""
    entries = [
        _make_entry("https://example.com/done.pdf", status="analysed"),
        _make_entry("https://example.com/err.pdf", status="error"),
    ]
    comment = generate_issue_comment(
        entries,
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "Errors" in comment


# ---------------------------------------------------------------------------
# generate_main() – no site_filter uses overall stats (line 1388)
# ---------------------------------------------------------------------------

def test_generate_main_no_site_filter(tmp_path):
    """main() without site_filter must produce a report using overall manifest stats."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        site_filter=None,
    )

    assert (report_dir / "report.md").exists()
    assert (report_dir / "report.json").exists()


# ---------------------------------------------------------------------------
# generate_main() – issue_comment_file writing (lines 1522-1532)
# ---------------------------------------------------------------------------

def test_generate_main_writes_issue_comment_file(tmp_path):
    """main() with issue_comment_file must write a Markdown comment to that path."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    comment_path = tmp_path / "comment.md"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        site_filter="example.com",
        issue_comment_file=str(comment_path),
        crawl_url="https://example.com",
        pages_base="https://owner.github.io/repo",
        run_url="https://github.com/owner/repo/actions/runs/1",
    )

    assert comment_path.exists()
    comment = comment_path.read_text(encoding="utf-8")
    assert comment.startswith("📊 **Accessibility analysis complete**")


def test_generate_main_writes_scan_identity_to_report_and_index(tmp_path):
    """The report and its index entry must carry the exact scan ID."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = html_dir / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        site_filter="example.com",
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        engine_filter="original",
        scan_id="issue-42-crawl-1001",
        issue_url="https://github.com/owner/repo/issues/42",
    )

    report = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert report["scan"] == {
        "id": "issue-42-crawl-1001",
        "engine": "original",
        "site": "example.com",
    }
    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    assert index[0]["scan_id"] == "issue-42-crawl-1001"
    assert index[0]["issue_url"].endswith("/issues/42")


def test_generate_main_keeps_one_index_entry_per_logical_scan(tmp_path):
    """Continuation attempts of one scan update one index entry, not many."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)
    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = html_dir / "reports"

    for _ in range(2):
        generate_main(
            manifest_path=str(manifest_path),
            report_dir=str(report_dir),
            site_filter="example.com",
            html_dir=str(html_dir),
            archive_dir=str(archive_dir),
            engine_filter="original",
            scan_id="issue-42-crawl-1001",
        )

    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    same_scan = [entry for entry in index if entry.get("scan_id") == "issue-42-crawl-1001"]
    assert len(same_scan) == 1


# ---------------------------------------------------------------------------
# generate_main() – archive_dir creates per-scan archive (lines 1441-1497)
# ---------------------------------------------------------------------------

def test_generate_main_with_archive_dir(tmp_path):
    """main() with archive_dir must create a per-scan HTML archive and index.json."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="https://github.com/owner/repo/actions/runs/1",
    )

    index_path = archive_dir / "index.json"
    assert index_path.exists()
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert len(index) == 1
    assert index[0]["site"] == "example.com"
    assert index[0]["analysis_engines"] == ["original"]
    assert index[0]["verapdf"] is False
    assert index[0]["vp_checked_files"] == 0
    assert index[0]["vp_pass_files"] == 0
    assert index[0]["vp_fail_files"] == 0
    assert index[0]["vp_error_files"] == 0

    # An HTML archive file must have been created
    html_files = list(archive_dir.glob("*.html"))
    assert len(html_files) == 1


def test_generate_main_adds_state_backed_coverage_metadata(tmp_path):
    """Coverage metadata is attached to JSON, structured JSON and archive index."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)
    state = {
        "scan_id": "issue-42-crawl-1",
        "issue_number": 42,
        "status": "incomplete",
        "revision": 2,
        "attempt": 1,
        "created_at": "2026-12-20T00:00:00+00:00",
        "updated_at": "2026-12-20T00:10:00+00:00",
        "profile": {"engine": "original", "fingerprint": "abc123", "rules_sha256": "r",
                    "run_verapdf": False},
        "discovery": {"pages_crawled": 4, "status": "pages_visited"},
        "request": {
            "crawl_url": "https://example.com", "site": "example.com",
            "crawler_version": "original", "scan_language": "en",
            "max_pages": 25, "max_pdfs": 10, "run_verapdf": False,
        },
        "work": {
            "total": 1,
            "counts": {"total": 1, "completed": 1, "pending": 0, "reused": 0,
                       "retryable_errors": 0, "terminal_errors": 0, "excluded": 0,
                       "missing_from_manifest": 0},
            "items": {
                "a": {
                    "url": "https://example.com/doc.pdf",
                    "state": "completed",
                    "content": {"sha256": "a" * 64},
                }
            },
        },
        "publication": {"status": "pending"},
    }
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = html_dir / "reports"
    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        site_filter="example.com",
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        scan_id="issue-42-crawl-1",
        state_file=str(state_path),
    )
    report = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert report["schema_version"] == 2
    assert report["coverage"]["coverage"]["unique_pdf_urls"] == 1
    assert report["coverage"]["outcomes"]["no_automated_issues_detected"] == 1
    structured = json.loads(
        (report_dir / "report_structured.json").read_text(encoding="utf-8")
    )
    assert structured["scan"]["id"] == "issue-42-crawl-1"
    assert structured["coverage"]["schema_version"] == 1
    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    assert index[0]["schema_version"] == 2
    assert index[0]["coverage"]["completed_evaluations"] == 1
    integrity = json.loads(
        (report_dir / "report_manifest.json").read_text(encoding="utf-8")
    )
    assert integrity["report_id"] == "issue-42-crawl-1"
    assert integrity["schema_version"] == 1
    assert integrity["file_count"] >= 4
    assert any(
        record["path"].endswith("report.json")
        for record in integrity["files"]
    )
    csv_header = (report_dir / "report.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "report_schema_version" in csv_header
    assert "scan_id" in csv_header
    assert "coverage_completed" in csv_header


def test_generate_main_archive_dir_reuses_existing_index(tmp_path):
    """main() must append to an existing index.json without adding duplicates."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"
    archive_dir.mkdir(parents=True)

    # Pre-populate with a different existing entry
    existing_index = [
        {
            "date": "2025-01-01T00:00:00+00:00",
            "site": "other.com",
            "crawl_url": "https://other.com",
            "run_url": "",
            "issue_url": "",
            "archive_file": "2025-01-01_00-00-00-000_other.com.html",
            "total": 1,
            "analysed": 1,
            "accessible": 0,
        }
    ]
    (archive_dir / "index.json").write_text(
        json.dumps(existing_index), encoding="utf-8"
    )

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="",
    )

    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    # The existing entry plus the new one = 2
    assert len(index) == 2


def test_generate_main_archive_manifest_is_site_scoped(tmp_path):
    """Archived manifest.yaml must include only entries for the archived site."""
    from manifest import save_manifest

    entries = [
        _make_entry("https://example.com/doc.pdf", site="example.com"),
        _make_entry("https://other.com/other.pdf", site="other.com"),
    ]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="https://github.com/owner/repo/actions/runs/1",
    )

    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    archive_file = index[0]["archive_file"]
    archive_stem = archive_file[:-5] if archive_file.endswith(".html") else archive_file
    archive_assets = _archive_asset_names(archive_stem)
    archived_manifest_path = archive_dir / archive_stem / archive_assets["manifest"]
    assert archived_manifest_path.exists()

    archived_entries = yaml.safe_load(archived_manifest_path.read_text(encoding="utf-8"))
    assert isinstance(archived_entries, list)
    assert archived_entries
    assert all(e.get("site") == "example.com" for e in archived_entries)


def test_generate_main_archive_writes_contextual_files_and_zip(tmp_path):
    """Per-scan archive bundle should include contextual filenames and a zip."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="https://github.com/owner/repo/actions/runs/1",
    )

    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    archive_file = index[0]["archive_file"]
    archive_stem = archive_file[:-5] if archive_file.endswith(".html") else archive_file
    archive_assets = _archive_asset_names(archive_stem)
    bundle_dir = archive_dir / archive_stem

    assert (bundle_dir / archive_assets["json"]).exists()
    assert (bundle_dir / archive_assets["structured"]).exists()
    assert (bundle_dir / archive_assets["csv"]).exists()
    assert (bundle_dir / archive_assets["manifest"]).exists()
    assert (bundle_dir / archive_assets["crawled_urls"]).exists()
    assert (bundle_dir / archive_assets["zip"]).exists()


def test_generate_markdown_includes_size_column_and_value():
    entry = _make_entry("https://example.com/with-size.pdf")
    entry["file_size_bytes"] = 2048
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "| Exempt | Pages | Size | Words | Images |" in md
    assert "2.0 KB" in md


def test_generate_csv_header_includes_size_columns():
    entries = [_make_entry("https://example.com/doc.pdf")]
    csv_text = generate_csv(entries)
    first_line = csv_text.splitlines()[0]
    assert "file_size_bytes" in first_line
    assert "file_size_human" in first_line


def test_generate_csv_includes_human_size_when_present():
    entry = _make_entry("https://example.com/sized.pdf")
    entry["file_size_bytes"] = 1536
    csv_text = generate_csv([entry])
    assert "1536" in csv_text
    assert "1.5 KB" in csv_text


def test_issue_comment_shows_size_column_and_value():
    entry = _make_entry("https://example.com/sized.pdf")
    entry["file_size_bytes"] = 3 * 1024 * 1024
    comment = generate_issue_comment(
        [entry],
        crawl_url="https://example.com",
        pages_base="",
        run_url="",
    )
    assert "| Pages | Size | Words | Images |" in comment
    assert "3.0 MB" in comment


def test_generate_html_supports_querystring_sort_state():
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert "URLSearchParams(window.location.search)" in html
    assert "params.set('sort', sortCol)" in html
    assert "history.replaceState" in html


def test_generate_html_contains_download_controls():
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert "Download CSV" in html
    assert "Download JSON" in html
    assert "Download Current View CSV" in html
    assert "Download Current View JSON" in html


def test_generate_html_archive_assets_base_links():
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    html = generate_html([entry], stats, report_assets_base=".")
    assert 'href="./report.csv"' in html
    assert 'href="./report.json"' in html


# ---------------------------------------------------------------------------
# generate_main() – crawled_dir reads pages_crawled (lines 1394-1406)
# ---------------------------------------------------------------------------

def test_generate_main_reads_pages_crawled_from_crawled_dir(tmp_path):
    """main() with crawled_dir must read page count from _crawled_pages.json."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    crawled_dir = tmp_path / "crawled_files"
    site_dir = crawled_dir / "example.com"
    site_dir.mkdir(parents=True)

    pages = [f"https://example.com/page{i}" for i in range(7)]
    (site_dir / "_crawled_pages.json").write_text(
        json.dumps(pages), encoding="utf-8"
    )

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        site_filter="example.com",
        crawled_dir=str(crawled_dir),
    )

    report_json = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert report_json["summary"].get("pages_crawled") == 7


# ---------------------------------------------------------------------------
# _icon helper – fallback "—" branch (line 324)
# ---------------------------------------------------------------------------

def test_icon_none_returns_dash():
    """_icon(None) must return the '—' placeholder."""
    assert _icon(None) == "—"


def test_icon_unknown_value_returns_dash():
    """_icon with an unknown value (e.g. 'Unknown') must return '—'."""
    assert _icon("Unknown") == "—"
    assert _icon(42) == "—"


def test_icon_true_returns_check():
    """_icon(True) must return the checkmark emoji."""
    assert _icon(True) == "✅"


def test_icon_false_returns_cross():
    """_icon(False) must return the cross emoji."""
    assert _icon(False) == "❌"


# ---------------------------------------------------------------------------
# generate_main() – corrupt _crawled_pages.json exception path (lines 1401-1402)
# ---------------------------------------------------------------------------

def test_generate_main_corrupt_crawled_pages_json_handled(tmp_path):
    """main() must handle a corrupt _crawled_pages.json gracefully (no crash)."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    crawled_dir = tmp_path / "crawled_files"
    site_dir = crawled_dir / "example.com"
    site_dir.mkdir(parents=True)
    (site_dir / "_crawled_pages.json").write_text("NOT VALID JSON", encoding="utf-8")

    report_dir = tmp_path / "reports"

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(tmp_path / "docs"),
        site_filter="example.com",
        crawled_dir=str(crawled_dir),
    )

    # Report should still be generated
    assert (report_dir / "report.md").exists()


# ---------------------------------------------------------------------------
# generate_main() – crawled_urls.csv copy (lines 1405-1406)
# ---------------------------------------------------------------------------

def test_generate_main_copies_crawled_urls_csv(tmp_path):
    """main() with crawled_dir must copy crawled_urls.csv to report_dir when it exists."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    crawled_dir = tmp_path / "crawled_files"
    site_dir = crawled_dir / "example.com"
    site_dir.mkdir(parents=True)
    (site_dir / "crawled_urls.csv").write_text("url,type\nhttps://example.com,page\n", encoding="utf-8")

    report_dir = tmp_path / "reports"
    report_dir.mkdir(parents=True)

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(tmp_path / "docs"),
        site_filter="example.com",
        crawled_dir=str(crawled_dir),
    )

    assert (report_dir / "crawled_urls.csv").exists()


# ---------------------------------------------------------------------------
# generate_main() – corrupt stats["generated_at"] fallback (lines 1449-1450)
# ---------------------------------------------------------------------------

def test_generate_main_archive_with_invalid_generated_at(tmp_path, monkeypatch):
    """main() must fall back to now() when stats['generated_at'] cannot be parsed."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"

    # Patch _summary_stats to inject a bad generated_at value
    import generate_report as _mod
    original = _mod._summary_stats

    def _patched_stats(entries):
        result = original(entries)
        result["generated_at"] = "NOT A VALID DATETIME"
        return result

    monkeypatch.setattr(_mod, "_summary_stats", _patched_stats)

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="",
    )

    # Archive must still be written
    html_files = list(archive_dir.glob("*.html"))
    assert len(html_files) == 1


# ---------------------------------------------------------------------------
# generate_main() – corrupt index.json fallback (lines 1476-1477)
# ---------------------------------------------------------------------------

def test_generate_main_archive_with_corrupt_index_json(tmp_path):
    """main() must handle a corrupt index.json and start fresh."""
    from manifest import save_manifest

    entries = [_make_entry("https://example.com/doc.pdf", site="example.com")]
    manifest_path = tmp_path / "manifest.yaml"
    save_manifest(entries, manifest_path)

    report_dir = tmp_path / "reports"
    html_dir = tmp_path / "docs"
    archive_dir = tmp_path / "docs" / "reports"
    archive_dir.mkdir(parents=True)

    # Write invalid JSON to the index file
    (archive_dir / "index.json").write_text("THIS IS NOT VALID JSON", encoding="utf-8")

    generate_main(
        manifest_path=str(manifest_path),
        report_dir=str(report_dir),
        html_dir=str(html_dir),
        archive_dir=str(archive_dir),
        site_filter="example.com",
        crawl_url="https://example.com",
        run_url="",
    )

    # Index must be recreated with a single entry
    index = json.loads((archive_dir / "index.json").read_text(encoding="utf-8"))
    assert len(index) == 1


# ---------------------------------------------------------------------------
# Metadata fields: Title, Author, Subject, Keywords, Description
# ---------------------------------------------------------------------------

def _make_entry_with_metadata(url="https://example.com/doc.pdf"):
    """Return an analysed entry that includes the new document metadata fields."""
    entry = _make_entry(url)
    entry["report"].update({
        "Title": "Annual Accessibility Report 2024",
        "Author": "Jane Smith; John Doe",
        "Subject": "Accessibility; Disability Policy",
        "Keywords": "accessibility, WCAG, PDF/UA",
        "Description": "A report on document accessibility across the organisation.",
    })
    return entry


def test_generate_csv_includes_metadata_columns():
    """CSV must include doc_title, author, subject, keywords, description columns."""
    entry = _make_entry_with_metadata()
    csv_text = generate_csv([entry])
    header_cols = csv_text.splitlines()[0].split(",")
    for col in ("doc_title", "author", "subject", "keywords", "description"):
        assert col in header_cols, f"Expected column '{col}' in CSV header"


def test_generate_csv_metadata_values_populated():
    """CSV metadata columns must contain values from the report dict."""
    entry = _make_entry_with_metadata()
    csv_text = generate_csv([entry])
    assert "Annual Accessibility Report 2024" in csv_text
    assert "Jane Smith; John Doe" in csv_text
    assert "Accessibility; Disability Policy" in csv_text
    assert "accessibility, WCAG, PDF/UA" in csv_text
    assert "A report on document accessibility across the organisation." in csv_text


def test_generate_csv_metadata_columns_empty_when_no_metadata():
    """CSV metadata columns must be empty when report lacks metadata fields."""
    entry = _make_entry("https://example.com/doc.pdf")
    csv_text = generate_csv([entry])
    lines = csv_text.splitlines()
    header = lines[0].split(",")
    row = lines[1].split(",")
    for col in ("doc_title", "author", "subject", "keywords", "description"):
        idx = header.index(col)
        assert row[idx] == "", f"Column '{col}' should be empty, got {row[idx]!r}"


def test_generate_markdown_includes_metadata_columns():
    """Markdown file table must include Doc Title, Author, Subject, Keywords columns."""
    entry = _make_entry_with_metadata()
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "Doc Title" in md
    assert "Author" in md
    assert "Subject" in md
    assert "Keywords" in md


def test_generate_markdown_metadata_values_shown():
    """Markdown file table must show metadata values when present."""
    entry = _make_entry_with_metadata()
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    assert "Annual Accessibility Report 2024" in md
    assert "Jane Smith; John Doe" in md


def test_generate_markdown_metadata_na_when_absent():
    """Markdown file table must show '—' for missing metadata fields."""
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    md = generate_markdown([entry], stats)
    # The NA placeholder should appear in the table rows
    assert "—" in md


def test_generate_html_metadata_flags_present():
    """HTML report must include hasDocTitle/hasAuthor/hasSubject/hasKeywords flags."""
    entry = _make_entry_with_metadata()
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert "hasDocTitle" in html
    assert "hasAuthor" in html
    assert "hasSubject" in html
    assert "hasKeywords" in html
    assert "hasDescription" in html


def test_generate_html_metadata_col_defs_pushed_when_present():
    """HTML JS colDefs must include doc_title and author keys when metadata is present."""
    entry = _make_entry_with_metadata()
    stats = _summary_stats([entry])
    html = generate_html([entry], stats)
    assert "key: 'doc_title'" in html
    assert "key: 'author'" in html


def test_generate_html_embeds_optional_request_coverage():
    entry = _make_entry("https://example.com/doc.pdf")
    stats = _summary_stats([entry])
    coverage = {
        "schema_version": 1,
        "coverage": {
            "planned_evaluations": 1,
            "completed_evaluations": 1,
            "reused_evaluations": 0,
            "pending_evaluations": 0,
            "retryable_errors": 0,
            "terminal_errors": 0,
            "excluded_evaluations": 0,
            "unique_content_identities": 1,
            "evaluated": 1,
            "not_evaluated": 0,
            "coverage_ratio": 1.0,
        },
        "outcomes": {
            "no_automated_issues_detected": 1,
            "automated_issues_detected": 0,
        },
    }
    html = generate_html([entry], stats, coverage=coverage)
    assert '"coverage": {' in html
    assert "var coverage = data.coverage" in html
    assert "coverage-heading" in html
    assert "No automated issues detected" in html
    assert "not a WCAG or PDF/UA conformance claim" in html


# ---------------------------------------------------------------------------
# Inline scripts must parse: one unescaped apostrophe blanks the whole page
# ---------------------------------------------------------------------------

_JS_STRING_LINE = re.compile(r"^\s+\w+: '(.*)',?\s*$")


def _inline_scripts(html):
    return re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>(.*?)</script[^>]*>", html, re.S | re.I)


def _unescaped_quote_lines(html):
    bad = []
    for script in _inline_scripts(html):
        for line in script.splitlines():
            m = _JS_STRING_LINE.match(line)
            if m and re.search(r"(?<!\\)'", m.group(1)):
                bad.append(line.strip())
    return bad


def test_generate_html_translation_strings_escape_apostrophes():
    """French "l'archive" written as \\' in Python became a bare ' in the JS,
    a syntax error that left every report since 2026-07-10 empty."""
    html = generate_html([_make_entry("https://example.com/doc.pdf")], _summary_stats([]))
    assert not _unescaped_quote_lines(html)


def test_generate_reports_index_html_translation_strings_escape_apostrophes():
    assert not _unescaped_quote_lines(generate_reports_index_html([]))


def test_generate_reports_index_shows_optional_coverage_only_when_present():
    html = generate_reports_index_html([])
    assert "colCoverage" in html
    assert "r.coverage.coverage_ratio" in html
    assert "hasCoverage" in html


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to parse the inline scripts")
def test_generated_inline_scripts_parse(tmp_path):
    pages = {
        "report": generate_html([_make_entry("https://example.com/doc.pdf")], _summary_stats([])),
        "index": generate_reports_index_html([]),
    }
    for name, html in pages.items():
        for i, script in enumerate(_inline_scripts(html)):
            path = tmp_path / f"{name}-{i}.js"
            path.write_text(script, encoding="utf-8")
            result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, check=False)
            assert result.returncode == 0, f"{name} script {i}: {result.stderr}"


# ---------------------------------------------------------------------------
# PDF metadata is untrusted and must not break out of the embedded data
# ---------------------------------------------------------------------------


def test_pdf_metadata_cannot_end_the_embedded_data_block():
    title = "</script><script>alert(1)</script><!--"
    entry = {
        "url": "https://example.com/a.pdf",
        "filename": "a.pdf",
        "site": "example.com",
        "status": "analysed",
        "report": {"Title": title},
    }
    html = generate_html([entry], {"total_files": 1, "analysed": 1})
    assert title not in html
    start = html.index(">", html.index('id="report-data"')) + 1
    block = html[start:html.index("</script>", start)]
    assert json.loads(block)["files"][0]["report"]["Title"] == title


def test_unreadable_file_is_an_error_not_an_issue(tmp_path):
    from generate_report import _entries_for_reporting

    error = {
        "status": "error", "report": None, "error_kind": "unreadable_file",
        "errors": ["Could not be checked: damaged"],
    }
    raw = {**_make_entry("https://a.com/bad.pdf", status="error"), "analyses": {"original": error}}
    entries = _entries_for_reporting(
        [raw, _make_entry("https://a.com/issue.pdf", accessible=False)]
    )
    stats = _summary_stats(entries)
    assert (stats["analysed"], stats["issues_found"]) == (1, 1)
    assert (stats["errored"], stats["broken"]) == (1, 1)
    assert "Could not be checked: damaged" in generate_markdown(entries, stats)
    rows = [line.split(",") for line in generate_csv(entries).splitlines()]
    column = rows[0].index("broken")
    assert [row[column] for row in rows[1:]] == ["True", "False"]
