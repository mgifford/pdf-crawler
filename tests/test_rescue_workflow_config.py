"""Regression checks for Phase 0 rescue-workflow safety defaults."""

from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).parent.parent
RESCUE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "rescue_abandoned_scans.yml"


def _workflow():
    return yaml.safe_load(RESCUE_WORKFLOW.read_text(encoding="utf-8"))


def _trigger_inputs():
    data = _workflow()
    return data.get("on", data.get(True))["workflow_dispatch"]["inputs"]


def _classify_script():
    for step in _workflow()["jobs"]["find"]["steps"]:
        if step.get("name") == "Classify stuck scan issues":
            return step["with"]["script"]
    raise AssertionError("classify step not found")


def test_rescue_workflow_is_dry_run_by_default():
    inputs = _trigger_inputs()
    assert inputs["dry_run"]["default"] == "true"
    assert inputs["dry_run"]["options"][0] == "true"
    env = _workflow()["jobs"]["find"]["steps"][0]["env"]
    assert env["DRY_RUN"] == "${{ inputs.dry_run || 'true' }}"


def test_rescue_workflow_only_examines_recognised_scan_requests():
    script = _classify_script()
    assert "!i.pull_request" in script
    assert "i.title.startsWith('SCAN:')" in script
    assert "i.title.startsWith('PDF-CRAWL:')" in script


def test_rescue_classification_checks_actual_active_workflow_runs():
    script = _classify_script()
    assert "github.rest.actions.listWorkflowRunsForRepo" in script
    assert "activeScanWorkers" in script
    assert "deferring" in script
    assert "Could not read active Actions runs" in script
    assert _workflow()["permissions"]["actions"] == "read"


def test_rescue_includes_partial_publication_and_queued_states():
    data = _workflow()
    outputs = data["jobs"]["find"]["outputs"]
    assert "stranded" in outputs
    assert "stranded_count" in outputs
    script = _classify_script()
    for label in ("scan-partial", "scan-publication-pending", "scan-queued"):
        assert label in script
    assert "report_stranded" in data["jobs"]
    assert "needs.find.outputs.stranded_count != '0'" == data["jobs"]["report_stranded"]["if"]


def test_stranded_reminder_is_non_closing_and_idempotent():
    report_job = _workflow()["jobs"]["report_stranded"]
    script = report_job["steps"][0]["with"]["script"]
    assert "pdf-crawler-rescue" in script
    assert "issues.update" not in script
    assert "createWorkflowDispatch" not in script
    assert "No completion is claimed" in script
