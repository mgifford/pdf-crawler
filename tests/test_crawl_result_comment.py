"""Checks that a crawl which reached nothing is not announced as complete.

The comment scripts in the workflows are run with a stub GitHub client.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
SITE = "example.test"
BLOCKED = "No pages could be visited"
COMPLETE = "Crawl complete"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _script(workflow: str, job: str, step_name: str) -> str:
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    steps = {step.get("name"): step for step in data["jobs"][job]["steps"]}
    return steps[step_name]["with"]["script"].replace("${{ matrix.issue_number }}", "1")


def _posted_comments(script: str, env: dict, cwd: Path) -> list:
    runner = f"""
    const posted = [];
    const github = {{rest: {{issues: {{createComment: async c => posted.push(c.body)}}}}}};
    const context = {{repo: {{owner: 'o', repo: 'r'}}, issue: {{number: 1}}}};
    const core = {{warning: () => {{}}}};
    async function run() {{
    {script}
    }}
    run().then(() => console.log(JSON.stringify(posted)));
    """
    result = subprocess.run(
        ["node", "-e", runner],
        env={**os.environ, **env},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


@needs_node
@pytest.mark.parametrize(
    ("pages", "pdfs", "downloaded", "expected"),
    [
        (0, 0, 0, BLOCKED),
        (0, 7, 0, BLOCKED),  # PDFs known only from an earlier scan
        (0, 2, 2, COMPLETE),  # PDFs found through the sitemap
        (5, 0, 0, COMPLETE),
    ],
)
def test_crawl_workflow_comment(tmp_path, pages, pdfs, downloaded, expected):
    script = _script("crawl.yml", "publish", "Comment crawl complete on issue")
    env = {
        "CRAWL_URL": f"https://{SITE}/",
        "PAGES_CRAWLED": str(pages),
        "PDF_COUNT": str(pdfs),
        "DOWNLOADED": str(downloaded),
    }
    comments = _posted_comments(script, env, tmp_path)
    assert len(comments) == 1
    assert expected in comments[0]


@needs_node
@pytest.mark.parametrize(
    ("pages", "files", "expected"),
    [
        ([], [], BLOCKED),
        (None, [], BLOCKED),
        ([], ["a.PDF"], COMPLETE),
        (["https://example.test/"], [], COMPLETE),
    ],
)
def test_queue_workflow_comment(tmp_path, pages, files, expected):
    site_dir = tmp_path / "crawled_files" / SITE
    site_dir.mkdir(parents=True)
    if pages is not None:
        (site_dir / "_crawled_pages.json").write_text(json.dumps(pages), encoding="utf-8")
    for name in files:
        (site_dir / name).write_bytes(b"%PDF-1.4 fixture")
    script = _script(
        "process_scan_queue.yml", "process", "Comment – crawl complete, analysis starting"
    )
    env = {"CRAWL_URL": f"https://{SITE}/", "CRAWL_SITE": SITE}
    comments = _posted_comments(script, env, tmp_path)
    assert len(comments) == 1
    assert expected in comments[0]
