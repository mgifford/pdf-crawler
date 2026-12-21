"""Configuration checks for the scheduled actionable-scan dispatcher."""

from pathlib import Path

import yaml


ROOT = Path(__file__).parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "dispatch_actionable_scans.yml"
ANALYSE = ROOT / ".github" / "workflows" / "analyse.yml"


def _data():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _trigger(data):
    return data.get("on", data.get(True))


def _steps(data):
    return {step["name"]: step for step in data["jobs"]["dispatch"]["steps"] if "name" in step}


def test_dispatcher_has_schedule_and_manual_dry_run_default():
    data = _data()
    trigger = _trigger(data)
    assert trigger["schedule"][0]["cron"] == "17 */6 * * *"
    manual = trigger["workflow_dispatch"]["inputs"]
    assert manual["dry_run"]["default"] == "true"
    assert manual["max_dispatches"]["default"] == "1"


def test_scheduled_run_is_automatic_but_manual_dispatch_is_dry_run_by_default():
    steps = _steps(_data())
    env = steps["Plan or dispatch actionable scans"]["env"]
    assert "github.event_name == 'workflow_dispatch'" in env["DRY_RUN"]
    assert "github.event.inputs.dry_run" in env["DRY_RUN"]
    assert env["MAX_DISPATCHES"] == "${{ github.event.inputs.max_dispatches || '1' }}"
    assert "scripts/dispatch_scans.py" in steps["Plan or dispatch actionable scans"]["run"]


def test_dispatcher_has_least_privilege_and_serialized_execution():
    data = _data()
    assert data["permissions"] == {
        "contents": "read",
        "issues": "read",
        "actions": "write",
    }
    assert data["concurrency"]["group"] == "dispatch-actionable-scans"
    assert data["concurrency"]["cancel-in-progress"] is False
    assert data["jobs"]["dispatch"]["timeout-minutes"] == 10


def test_analysis_run_name_exposes_crawl_identity_for_active_run_matching():
    data = yaml.safe_load(ANALYSE.read_text(encoding="utf-8"))
    run_name = data["run-name"]
    assert "github.event.inputs.crawl_run_id" in run_name
    assert "github.event.workflow_run.id" in run_name
    assert run_name.startswith("Analyse crawl ")
