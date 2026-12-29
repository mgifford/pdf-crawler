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


def _jobs() -> dict:
    return yaml.safe_load(_workflow_text())["jobs"]


def _steps(job: str = "publish") -> dict:
    return {step["name"]: step for step in _jobs()[job]["steps"]}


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
    assert "CRAWLER_VERSION: ${{ needs.prepare.outputs.crawler_version }}" in content
    assert 'echo "$CRAWLER_VERSION" > scan-meta/crawler_version.txt' in content


def test_scan_language_written_to_scan_metadata():
    """Scan language output must be persisted for the analysis workflow."""
    content = _workflow_text()
    assert "scan_language=" in content
    assert "CRAWL_LANGUAGE:  ${{ needs.prepare.outputs.scan_language }}" in content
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
    step = _steps("prepare")["Acknowledge scan request on issue"]
    assert step["env"]["GENERATION_ID"] == "${{ github.run_id }}"
    assert "pdf-crawler-scan-generation" in step["with"]["script"]


def test_crawl_fails_if_manifest_publication_is_not_durable():
    step = _steps()["Commit updated manifest"]
    assert "Analysis must not start from an unpublished manifest" in step["run"]
    assert "exit 1" in step["run"]
    assert "manifest saved as workflow artifact" not in step["run"]


def test_manifest_merge_replay_preserves_selected_engine():
    step = _steps()["Commit updated manifest"]
    assert step["env"]["CRAWLER_VERSION"] == "${{ needs.prepare.outputs.crawler_version }}"
    assert '--crawler-version "$CRAWLER_VERSION"' in step["run"]


def test_crawl_artifacts_are_retained_for_a_bounded_window():
    steps = {**_steps("crawl"), **_steps("publish")}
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


# ---------------------------------------------------------------------------
# The job that visits websites must stay separate from the ones that write
# ---------------------------------------------------------------------------


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in _jobs()[job]["steps"])


def test_job_that_visits_websites_is_read_only():
    assert yaml.safe_load(_workflow_text())["permissions"] == {}
    crawl = _jobs()["crawl"]
    assert crawl["permissions"] == {"contents": "read"}
    checkout = _steps("crawl")["Checkout repository"]
    assert checkout["with"]["persist-credentials"] is False
    assert "scripts/crawl.py" in _runs("crawl")
    assert "git push" not in _runs("crawl")


def test_publishing_never_crawls_and_uses_no_shared_cache():
    runs = _runs("publish")
    call = "python scripts/crawl.py \\\n"
    assert runs.count(call) == runs.count("--skip-crawl \\\n") == 2
    assert _steps()["Set up uv"]["with"]["enable-cache"] is False


def test_publishing_stops_unless_the_crawl_succeeded_and_its_files_are_checked():
    job = _jobs()["publish"]
    assert job["needs"] == ["prepare", "crawl"]
    assert "needs.prepare.result == 'success'" in job["if"]
    stop = _steps()["Stop if the crawl did not succeed"]
    assert stop["env"]["CRAWL_RESULT"] == "${{ needs.crawl.result }}"
    assert "exit 1" in stop["run"]
    names = list(_steps())
    order = [
        "Save scan metadata for the analysis workflow",
        "Stop if the crawl did not succeed",
        "Download crawled files",
        "Check the crawled files",
        "Update the manifest from the crawled files",
        "Commit updated manifest",
        "Freeze the scan work list for every continuation",
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)


def test_artifact_names_match_what_the_analysis_workflow_downloads():
    crawled = _steps("crawl")["Upload crawled files as artifact"]["with"]["name"]
    assert crawled == "crawled-pdfs-${{ github.run_id }}"
    assert _steps()["Download crawled files"]["with"]["name"] == crawled
    metadata = _steps()["Upload scan metadata as artifact"]["with"]["name"]
    assert metadata == "scan-meta-${{ github.run_id }}"


def test_cancellation_notice_covers_every_job():
    job = _jobs()["note_cancellation"]
    assert job["permissions"] == {"issues": "write"}
    assert "always()" in job["if"]
    for name in ("prepare", "crawl", "publish"):
        assert name in job["needs"]
        assert f"needs.{name}.result == 'cancelled'" in job["if"]


def test_publish_checks_out_only_the_latest_commit():
    assert _steps("publish")["Checkout repository"]["with"]["fetch-depth"] == 1


def test_crawl_stats_use_the_shared_manifest_reader():
    run = _steps("publish")["Collect crawl completion stats"]["run"]
    assert "from manifest import load_manifest" in run
    assert "yaml.safe_load" not in run
