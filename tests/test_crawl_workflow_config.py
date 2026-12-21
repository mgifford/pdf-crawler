"""Regression checks for crawl workflow parameter parsing and metadata export.

These tests intentionally validate critical shell snippets in
`.github/workflows/crawl.yml` so accidental edits do not silently break:
- issue-body `Number:` / `PDFs:` parsing
- default crawl limits for issue-triggered scans
- crawler version propagation into scan metadata
"""

from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).parent.parent
CRAWL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "crawl.yml"


def _workflow_text() -> str:
    return CRAWL_WORKFLOW.read_text(encoding="utf-8")


def _steps() -> dict:
    data = yaml.safe_load(_workflow_text())
    return {step["name"]: step for step in data["jobs"]["crawl"]["steps"]}


def test_issue_body_parses_number_limit():
    """Issue-body `Number:` lines must be parsed into MAX_PAGES."""
    content = _workflow_text()
    assert "grep -Ei '^Number:[[:space:]]*[0-9]+'" in content
    assert "MAX_PAGES=\"2500\"" in content


def test_issue_body_parses_pdfs_limit():
    """Issue-body `PDFs:` lines must be parsed into MAX_PDFS."""
    content = _workflow_text()
    assert "grep -Ei '^PDFs:[[:space:]]*[0-9]+'" in content
    assert "MAX_PDFS=\"200\"" in content


def test_crawler_version_written_to_scan_metadata():
    """Crawler version output must be persisted for the analysis workflow."""
    content = _workflow_text()
    assert "CRAWLER_VERSION: ${{ steps.params.outputs.crawler_version }}" in content
    assert 'echo "$CRAWLER_VERSION" > scan-meta/crawler_version.txt' in content


def test_scan_language_written_to_scan_metadata():
    """Scan language output must be persisted for the analysis workflow."""
    content = _workflow_text()
    assert "scan_language=" in content
    assert "CRAWL_LANGUAGE:  ${{ steps.params.outputs.scan_language }}" in content
    assert 'echo "$CRAWL_LANGUAGE"  > scan-meta/language.txt' in content


def test_crawl_writes_validated_request_and_freezes_work_list():
    steps = _steps()
    metadata = steps["Save scan metadata for the analysis workflow"]
    assert "scripts/scan_lifecycle.py write-request" in metadata["run"]
    assert '--crawl-run-id "$GITHUB_RUN_ID"' in metadata["run"]
    assert "--output scan-meta/request.json" in metadata["run"]

    frozen = steps["Freeze the scan work list for every continuation"]
    assert "scripts/scan_lifecycle.py build-work" in frozen["run"]
    assert "--manifest reports/manifest.yaml" in frozen["run"]
    assert "--output scan-meta/work_items.json" in frozen["run"]


def test_acknowledgement_comment_marks_the_immutable_scan_generation():
    step = _steps()["Acknowledge scan request on issue"]
    assert step["env"]["GENERATION_ID"] == "${{ github.run_id }}"
    assert "pdf-crawler-scan-generation" in step["with"]["script"]


def test_crawl_fails_if_manifest_publication_is_not_durable():
    step = _steps()["Commit updated manifest"]
    assert "Analysis must not start from an unpublished manifest" in step["run"]
    assert "exit 1" in step["run"]
    assert "manifest saved as workflow artifact" not in step["run"]


def test_manifest_merge_replay_preserves_selected_engine():
    step = _steps()["Commit updated manifest"]
    assert step["env"]["CRAWLER_VERSION"] == "${{ steps.params.outputs.crawler_version }}"
    assert '--crawler-version "$CRAWLER_VERSION"' in step["run"]


def test_crawl_artifacts_are_retained_for_a_bounded_window():
    steps = _steps()
    for name in ("Upload crawled files as artifact", "Upload scan metadata as artifact"):
        assert steps[name]["with"]["retention-days"] == 1
        assert steps[name].get("if") == "always()"


def test_crawl_creates_and_publishes_durable_scan_state():
    steps = _steps()
    create = steps["Create durable scan state"]
    assert "scripts/scan_state.py create" in create["run"]
    assert "--state-dir reports/scan-state" in create["run"]
    commit = steps["Commit durable scan state"]
    assert "git add reports/scan-state/" in commit["run"]
    assert "git commit" in commit["run"]
    assert "git push" in commit["run"]
    assert "Could not publish the durable scan state" in commit["run"]
