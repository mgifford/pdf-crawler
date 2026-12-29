"""Jobs that publish scan results must take turns, or their commits conflict."""

from __future__ import annotations

from pathlib import Path

import yaml


WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
SCAN_WORKFLOWS = ("crawl.yml", "analyse.yml")


def _pushing_jobs() -> dict:
    jobs = {}
    for filename in SCAN_WORKFLOWS:
        data = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
        for name, job in data["jobs"].items():
            if any("git push" in (step.get("run") or "") for step in job["steps"]):
                jobs[f"{filename}:{name}"] = job
    return jobs


def test_every_job_that_pushes_results_waits_in_the_same_line():
    jobs = _pushing_jobs()
    assert set(jobs) == {
        "crawl.yml:publish",
        "analyse.yml:publish",
        "analyse.yml:publish_retry",
    }
    for name, job in jobs.items():
        assert job["concurrency"] == {
            "group": "publish-scan-results",
            "queue": "max",
            "cancel-in-progress": False,
        }, name


def test_publishing_starts_from_the_latest_commit():
    for name, job in _pushing_jobs().items():
        checkouts = [
            step for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        assert len(checkouts) == 1, name
        assert checkouts[0]["with"]["ref"] == "${{ github.ref_name }}", name


def test_crawling_and_analysis_do_not_wait_for_publishing():
    for filename, name in (("crawl.yml", "crawl"), ("analyse.yml", "analyse")):
        data = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
        assert "concurrency" not in data["jobs"][name]
