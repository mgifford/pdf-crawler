"""Regression checks for the Phase 0 analyse-workflow lifecycle wiring."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict

import yaml


REPO_ROOT = Path(__file__).parent.parent
ANALYSE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "analyse.yml"


def _workflow() -> Dict[str, Any]:
    return yaml.safe_load(ANALYSE_WORKFLOW.read_text(encoding="utf-8"))


def _workflow_text() -> str:
    return ANALYSE_WORKFLOW.read_text(encoding="utf-8")


def _steps(job: str) -> Dict[str, Dict[str, Any]]:
    return {
        step["name"]: step
        for step in _workflow()["jobs"][job]["steps"]
        if "name" in step
    }


def _dispatch_inputs() -> Dict[str, Any]:
    data = _workflow()
    trigger = data.get("on", data.get(True))
    return trigger["workflow_dispatch"]["inputs"]


def test_workflow_dispatch_inputs_include_original_crawl_and_continuation_fields():
    inputs = _dispatch_inputs()
    assert "crawl_run_id" in inputs
    assert "issue_number" in inputs
    assert "continue_attempt" in inputs
    assert "scan_language" in inputs
    assert "max_pdfs" in inputs
    assert "run_verapdf" in inputs


def test_both_artifact_downloads_use_the_original_crawl_run_id():
    steps = _steps("analyse")
    for name in ("Download crawled PDFs artifact", "Download scan metadata artifact"):
        with_ = steps[name]["with"]
        assert with_["run-id"] == "${{ steps.source.outputs.crawl_run_id }}"
        assert with_["name"].endswith("${{ steps.source.outputs.crawl_run_id }}")
        assert "workflow_run.id" not in with_["run-id"]


def test_source_run_id_is_resolved_for_workflow_run_and_dispatch():
    source = _steps("analyse")["Resolve original crawl run ID"]
    env = source["env"]
    assert env["WORKFLOW_RUN_ID"] == "${{ github.event.workflow_run.id }}"
    assert env["DISPATCH_CRAWL_RUN_ID"] == "${{ github.event.inputs.crawl_run_id }}"
    assert "crawl_run_id=$SOURCE_RUN_ID" in source["run"]


def test_request_metadata_is_validated_against_trigger_identity():
    step = _steps("analyse")["Validate scan request metadata"]
    assert "scripts/scan_lifecycle.py validate-request" in step["run"]
    assert "EXPECTED_CRAWL_RUN_ID" in step["env"]
    assert "EXPECTED_ISSUE_NUMBER" in step["env"]
    assert "scan-meta/request.json" in step["run"]
    assert "must not be closed" in step["run"]


def test_analyse_restores_scope_from_durable_state_before_validation():
    steps = _steps("analyse")
    assert "Restore durable scan scope when the artifact is absent" in steps
    restore = steps["Restore durable scan scope when the artifact is absent"]
    assert "scripts/scan_state.py restore-artifacts" in restore["run"]
    assert "--crawl-run-id" in restore["run"]


def test_frozen_work_list_is_validated_before_analysis():
    steps = _steps("analyse")
    assert "Validate frozen scan work list" in steps
    assert "scripts/scan_lifecycle.py validate-work" in steps["Validate frozen scan work list"]["run"]


def test_analysis_and_closure_use_shared_lifecycle_not_site_totals():
    text = _workflow_text()
    steps = _steps("publish")
    assert "Classify scan lifecycle" in steps
    assert "Apply lifecycle decision to the issue" in steps
    assert "scripts/scan_lifecycle.py classify" in steps["Classify scan lifecycle"]["run"]
    assert "scripts/scan_lifecycle.py apply" in steps["Apply lifecycle decision to the issue"]["run"]
    assert "Auto-continue partial scan" not in steps
    assert "Close issue after scan and report" not in steps
    assert "site_pending" not in text
    assert "workflow_id: 'analyse.yml'" not in text


def test_report_generation_carries_scan_identity_and_issue_link():
    step = _steps("publish")["Generate accessibility reports"]
    assert '--scan-id "$SCAN_ID"' in step["run"]
    assert '--issue-url "$ISSUE_URL"' in step["run"]
    assert step["env"]["SCAN_ID"] == "${{ steps.meta.outputs.scan_id }}"
    assert "steps.comment.outputs.comment_url" not in _workflow_text()


def test_publication_failure_is_reported_to_closure_decision_without_ours_merge():
    step = _steps("publish")["Commit updated manifest and reports"]
    assert "published=$PUBLISHED" in step["run"]
    classify = _steps("publish")["Classify scan lifecycle"]
    assert "steps.publish_reports.outputs.published" in classify["env"]["PUBLICATION_STATUS"]
    assert "merge --no-edit -X ours" not in step["run"]
    assert "git rebase \"origin/$GIT_BRANCH\"" in step["run"]
    assert "Could not stage reports" in step["run"]
    assert 'echo "published=false"' in step["run"]


def test_artifacts_are_uploaded_even_when_publication_or_finalisation_fails():
    step = _steps("publish")["Upload accessibility report as artifact"]
    assert step["if"] == "always()"
    assert "scan-meta/" in step["with"]["path"]


def test_non_scan_display_titles_do_not_enter_analysis_job():
    condition = _workflow()["jobs"]["analyse"]["if"]
    assert "github.event.workflow_run.display_title" in condition
    assert "SCAN:" in condition
    assert "PDF-CRAWL:" in condition
    assert "github.event.workflow_run.event == 'workflow_dispatch'" in condition


def test_cancellation_marks_scan_cancelled_instead_of_claiming_completion():
    text = _workflow_text()
    assert "Handle analysis cancellation" in text
    assert "scan-cancelled" in text
    assert "No completion is claimed" in text
    assert "Close and reopen this issue" not in text


def test_publication_retry_job_reuses_artifact_without_running_analyser():
    data = _workflow()
    retry_steps = {
        step["name"]: step
        for step in data["jobs"]["publish_retry"]["steps"]
        if "name" in step
    }
    assert "Download existing accessibility report artifact" in retry_steps
    download = retry_steps["Download existing accessibility report artifact"]
    assert download["with"]["name"] == "accessibility-report"
    assert download["with"]["run-id"] == "${{ steps.source_run.outputs.run_id }}"
    assert "Validate publication-only retry state" in retry_steps
    assert "publication_pending" in retry_steps["Validate publication-only retry state"]["run"]
    assert "Merge saved results into the current manifest" in retry_steps
    assert "merge-results" in retry_steps["Merge saved results into the current manifest"]["run"]
    assert "Reclassify scan after publication retry" in retry_steps
    assert "Apply lifecycle decision after publication retry" in retry_steps
    assert not any("pdf_analyser.py" in (step.get("run") or "") for step in retry_steps.values())


def test_publication_retry_is_manual_and_separate_from_normal_analysis():
    data = _workflow()
    inputs = _dispatch_inputs()
    assert inputs["publication_retry_run_id"]["default"] == ""
    normal_condition = data["jobs"]["analyse"]["if"]
    assert "publication_retry_run_id == ''" in normal_condition
    retry_condition = data["jobs"]["publish_retry"]["if"]
    assert "publication_retry_run_id != ''" in retry_condition


def test_concurrency_serializes_initial_and_continued_analysis_by_crawl_run():
    data = _workflow()
    group = data["concurrency"]["group"]
    assert "github.event.inputs.crawl_run_id" in group
    assert "github.event.workflow_run.id" in group
    assert "github.event.inputs.site" not in group


def test_analyse_acquires_syncs_and_publishes_durable_scan_state():
    for job in ("analyse", "publish"):
        lease = _steps(job)["Acquire durable scan-state lease"]
        assert "scripts/scan_state.py acquire" in lease["run"]
        assert "steps.meta.outputs.scan_id" in lease["run"]
    steps = _steps("publish")
    sync = steps["Sync durable scan progress"]
    assert "scripts/scan_state.py sync" in sync["run"]
    assert "steps.observe.outputs.revision" in sync["run"]
    prep = steps["Prepare durable lifecycle state for publication"]
    assert "prepublication_decision.json" in prep["run"]
    assert "scripts/scan_state.py apply-decision" in prep["run"]
    assert "Keep publication-pending state with the recovery artifact" in steps
    assert "reports/scan-state/" in steps["Upload accessibility report as artifact"]["with"]["path"]


def test_analyse_refetches_missing_inputs_before_analysis():
    steps = _steps("analyse")
    refetch = steps["Refetch missing pending inputs"]
    assert "scripts/refetch_pending.py" in refetch["run"]
    assert "steps.state_lease.outputs.revision" in refetch["run"]
    assert "--report scan-meta/refetch_report.json" in refetch["run"]
    assert "--limit \"$LIMIT\"" in refetch["run"]
    names = [step.get("name") for step in _workflow()["jobs"]["analyse"]["steps"]]
    assert names.index("Validate frozen scan work list") < names.index("Refetch missing pending inputs")
    assert names.index("Refetch missing pending inputs") < names.index("Analyse PDFs for accessibility issues")


def test_analyse_reuses_profile_compatible_results_before_analysis():
    steps = _steps("analyse")
    reuse = steps["Reuse compatible cached evaluations"]
    assert "scripts/reuse_cache.py" in reuse["run"]
    assert "--report scan-meta/cache_reuse_report.json" in reuse["run"]
    names = [step.get("name") for step in _workflow()["jobs"]["analyse"]["steps"]]
    assert names.index("Refetch missing pending inputs") < names.index("Reuse compatible cached evaluations")
    assert names.index("Reuse compatible cached evaluations") < names.index("Analyse PDFs for accessibility issues")


def test_publication_retry_restores_and_updates_durable_state():
    data = _workflow()
    steps = {step["name"]: step for step in data["jobs"]["publish_retry"]["steps"] if "name" in step}
    assert "Prepare durable state for publication retry" in steps
    assert "reports/scan-state/${SCAN_ID}.json" in steps["Prepare durable state for publication retry"]["run"]
    assert "Keep publication-pending state with the retry artifact" in steps
    assert "reports/scan-state/" in steps["Upload refreshed accessibility report artifact"]["with"]["path"]


def test_publication_retry_restores_only_its_own_scan(tmp_path):
    steps = _steps("publish_retry")
    current = tmp_path / "reports"
    saved = tmp_path / "retry_artifact" / "reports"
    for root, text in ((current, "current"), (saved, "saved")):
        (root / "scan-state").mkdir(parents=True)
        for name in (
            "report.json",
            "crawled_urls.csv",
            "manifest.yaml",
            "scan-state/retried.json",
            "scan-state/retried.checkpoints.jsonl",
            "scan-state/other.json",
        ):
            (root / name).write_text(text, encoding="utf-8")
    saved_meta = tmp_path / "retry_artifact" / "scan-meta"
    saved_meta.mkdir()
    for name in ("request.json", "work_items.json", "lifecycle_decision.json"):
        (saved_meta / name).write_text("{}", encoding="utf-8")

    for name in (
        "Restore report state without reanalysis",
        "Restore only this scan's saved files",
    ):
        subprocess.run(
            ["bash", "-e", "-c", steps[name]["run"]],
            cwd=tmp_path,
            env={**os.environ, "SCAN_ID": "retried"},
            check=True,
        )

    changed = {
        str(path.relative_to(current))
        for path in current.rglob("*")
        if path.is_file() and path.read_text(encoding="utf-8") == "saved"
    }
    assert changed == {
        "crawled_urls.csv",
        "scan-state/retried.json",
        "scan-state/retried.checkpoints.jsonl",
    }


def test_analysis_recovery_artifacts_follow_seven_day_retention():
    steps = _steps("publish")
    assert steps["Upload accessibility report as artifact"]["with"]["retention-days"] == 7
    retry_steps = {
        step["name"]: step
        for step in _workflow()["jobs"]["publish_retry"]["steps"]
        if "name" in step
    }
    assert retry_steps["Upload refreshed accessibility report artifact"]["with"]["retention-days"] == 7


def test_status_comment_uses_durable_state_and_exact_report_links():
    step = _steps("publish")["Apply lifecycle decision to the issue"]
    for option in ("--state-dir", "--manifest", "--report-index", "--pages-base"):
        assert option in step["run"]
    assert "reports/scan-state" in step["run"]
    assert "docs/reports/index.json" in step["run"]
    retry_steps = {
        item["name"]: item
        for item in _workflow()["jobs"]["publish_retry"]["steps"]
        if "name" in item
    }
    for step in (
        retry_steps["Apply lifecycle decision after publication retry"],
    ):
        for option in ("--state-dir", "--manifest", "--report-index", "--pages-base"):
            assert option in step["run"]


def test_report_integrity_manifest_is_verified_before_classification():
    text = _workflow_text()
    assert text.count("--integrity-manifest reports/report_manifest.json") == 4
    uploads = _workflow_text()
    assert uploads.count("reports/report_manifest.json") >= 6


# ---------------------------------------------------------------------------
# The job that opens untrusted PDFs must stay separate from the one that writes
# ---------------------------------------------------------------------------


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in _workflow()["jobs"][job]["steps"])


def _uses(job: str, action: str) -> list:
    return [
        step
        for step in _workflow()["jobs"][job]["steps"]
        if step.get("uses", "").startswith(f"{action}@")
    ]


def test_every_job_declares_its_own_permissions():
    data = _workflow()
    assert data["permissions"] == {}
    for name, job in data["jobs"].items():
        if name != "note_crawl_skipped":
            assert job.get("permissions"), name


def test_job_that_opens_pdfs_is_read_only():
    data = _workflow()
    analysing = [name for name in data["jobs"] if "scripts/pdf_analyser.py" in _runs(name)]
    assert analysing == ["analyse"]
    assert set(data["jobs"]["analyse"]["permissions"].values()) == {"read"}
    for checkout in _uses("analyse", "actions/checkout"):
        assert checkout["with"]["persist-credentials"] is False
    assert "git push" not in _runs("analyse")
    assert "scan_lifecycle.py apply" not in _runs("analyse")


def test_jobs_that_write_never_download_pdfs_or_use_shared_caches():
    for job in ("publish", "publish_retry"):
        assert "scripts/refetch_pending.py" not in _runs(job)
        assert not _uses(job, "actions/cache")
        for step in _uses(job, "actions/download-artifact"):
            assert not step["with"]["name"].startswith("crawled-pdfs")
        for step in _uses(job, "astral-sh/setup-uv"):
            assert step["with"]["enable-cache"] is False


def test_publish_takes_the_request_from_the_crawl_and_checks_the_results():
    job = _workflow()["jobs"]["publish"]
    assert job["needs"] == "analyse"
    assert "if" not in job  # runs only when analysis succeeded
    steps = _steps("publish")
    request = steps["Download scan metadata artifact"]["with"]
    assert request["run-id"] == "${{ steps.source.outputs.crawl_run_id }}"
    names = list(steps)
    order = [
        "Validate scan request metadata",
        "Validate frozen scan work list",
        "Download analysis results",
        "Check analysis results against this scan",
        "Merge analysis results into the current manifest",
        "Sync durable scan progress",
        "Commit updated manifest and reports",
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    assert "needs.analyse.outputs" not in _runs("publish")


def test_cancellation_notice_covers_both_jobs():
    job = _workflow()["jobs"]["note_cancellation"]
    assert job["needs"] == ["analyse", "publish"]
    assert "always()" in job["if"]
    assert "needs.analyse.result == 'cancelled'" in job["if"]
    assert "needs.publish.result == 'cancelled'" in job["if"]
    assert job["permissions"] == {"issues": "write"}


def test_publish_jobs_check_out_only_the_latest_commit():
    for job in ("publish", "publish_retry"):
        assert _steps(job)["Checkout repository"]["with"]["fetch-depth"] == 1


def test_every_lifecycle_decision_reads_the_scans_own_attempt_counts():
    text = _workflow_text()
    assert text.count("scan_lifecycle.py classify") == 4
    assert text.count('--state-file "reports/scan-state/${{ steps.meta.outputs.scan_id }}.json"') == 2
    assert text.count('--state-file "reports/scan-state/${{ steps.retry_meta.outputs.scan_id }}.json"') == 2
