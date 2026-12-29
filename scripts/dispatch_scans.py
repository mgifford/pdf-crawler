#!/usr/bin/env python3
"""Scheduled dispatcher for durable, actionable scan state.

The normal path is completion-driven: the analysis workflow dispatches its own
next attempt.  This scheduler is the fallback for stranded queued/retryable
state (for example after a failed dispatch or restarted worker).  It is
read-only by default, checks the originating issue and actual active Actions
runs, and dispatches only a bounded number of attempts.
"""

# The skip-reason decision is intentionally an explicit early-return chain.
# pylint: disable=too-many-return-statements

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from scan_lifecycle import (
        GitHubAPIError,
        GitHubClient,
        MAX_CONTINUE_ATTEMPTS,
        continuation_inputs,
    )
    from scan_state import StateError, actionable_states, load_state
except ImportError:  # pragma: no cover - package imports
    from scripts.scan_lifecycle import (
        GitHubAPIError,
        GitHubClient,
        MAX_CONTINUE_ATTEMPTS,
        continuation_inputs,
    )
    from scripts.scan_state import StateError, actionable_states, load_state


SCHEMA_VERSION = 1
ACTIVE_RUN_RE = re.compile(r"\bcrawl\s+([1-9][0-9]*)\b", re.IGNORECASE)
SKIP_LABELS = {"scan-cancelled", "scan-complete", "scan-failed", "scan-publication-pending"}
SCAN_TITLE_PREFIXES = ("SCAN:", "PDF-CRAWL:")


def _parse_now(now: Optional[datetime | str] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(now))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def active_analysis_crawl_ids(
    client: Any, repository: str
) -> Tuple[set[str], bool]:
    """Return crawl IDs from active analyse runs and whether unknown runs exist."""
    active_ids: set[str] = set()
    unknown = False
    # "pending" and "waiting" cover runs held back until another job finishes.
    for status in ("queued", "in_progress", "pending", "waiting"):
        data = client.request(
            "GET",
            f"/repos/{repository}/actions/workflows/analyse.yml/runs"
            f"?status={status}&per_page=100",
        )
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        if isinstance(runs, list) and len(runs) >= 100:
            # A full page may hide the run for one of our candidates.
            unknown = True
        for run in runs or []:
            title = str(run.get("display_title") or "")
            match = ACTIVE_RUN_RE.search(title)
            if match:
                active_ids.add(match.group(1))
            else:
                unknown = True
    return active_ids, unknown


def _issue_labels(issue: Dict[str, Any]) -> set[str]:
    return {
        label.get("name") if isinstance(label, dict) else str(label)
        for label in (issue.get("labels") or [])
    }


def _skip_reason(
    state: Dict[str, Any],
    issue: Dict[str, Any],
    *,
    now: datetime,
    active_ids: set[str],
    unknown_active: bool,
) -> Optional[str]:
    if unknown_active:
        return "unknown_active_analysis_run"
    if issue.get("state") != "open":
        return "issue_not_open"
    title = str(issue.get("title") or "")
    if not title.startswith(SCAN_TITLE_PREFIXES):
        return "issue_not_a_scan_request"
    labels = _issue_labels(issue)
    if labels & SKIP_LABELS:
        return "issue_has_terminal_or_publication_label"
    if str(state.get("crawl_run_id")) in active_ids:
        return "analysis_already_active"
    if state.get("lease"):
        return "state_has_lease"
    next_retry = _parse_timestamp(state.get("next_retry_at"))
    if next_retry is not None and next_retry > now:
        return "retry_not_due"
    next_attempt = _next_attempt(state)
    if next_attempt > MAX_CONTINUE_ATTEMPTS:
        return "attempt_budget_exhausted"
    return None


def _next_attempt(state: Dict[str, Any]) -> int:
    attempt = int(state.get("attempt", 0))
    if state.get("status") == "queued":
        return attempt
    return attempt + 1


def run_dispatch_plan(
    state_dir: str | Path,
    client: Any,
    *,
    repository: str,
    ref: str = "main",
    max_dispatches: int = 1,
    now: Optional[datetime | str] = None,
    dry_run: bool = True,
) -> Dict[str, Any]:
    """Build and optionally execute a bounded dispatcher plan."""
    now_dt = _parse_now(now)
    max_dispatches = max(1, min(5, int(max_dispatches)))
    summaries = actionable_states(state_dir, now=now_dt)
    active_ids, unknown_active = active_analysis_crawl_ids(client, repository)
    entries: List[Dict[str, Any]] = []
    dispatchable: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []

    for summary in summaries:
        state = load_state(state_dir, summary["scan_id"])
        issue_number = state.get("issue_number")
        record: Dict[str, Any] = {
            "scan_id": state["scan_id"],
            "issue_number": issue_number,
            "status": state["status"],
            "attempt": state.get("attempt", 0),
            "action": "skip",
        }
        if not issue_number:
            record["reason"] = "no_originating_issue"
            entries.append(record)
            continue
        try:
            issue = client.get_issue(int(issue_number))
        except GitHubAPIError as exc:
            record["reason"] = "issue_lookup_failed"
            record["message"] = str(exc)
            entries.append(record)
            continue
        reason = _skip_reason(
            state,
            issue,
            now=now_dt,
            active_ids=active_ids,
            unknown_active=unknown_active,
        )
        if reason:
            record["reason"] = reason
            entries.append(record)
            continue
        attempt = _next_attempt(state)
        record["action"] = "would_dispatch" if dry_run else "dispatch"
        record["next_attempt"] = attempt
        entries.append(record)
        dispatchable.append((record, state))

    selected = dispatchable[:max_dispatches]
    for record, _ in dispatchable[max_dispatches:]:
        record["action"] = "skip"
        record["reason"] = "dispatcher_budget"

    dispatched = 0
    for record, state in selected:
        if dry_run:
            continue
        inputs = continuation_inputs(state["request"], int(record["next_attempt"]))
        try:
            client.dispatch_workflow("analyse.yml", ref, inputs)
            record["action"] = "dispatched"
            dispatched += 1
        except GitHubAPIError as exc:
            record["action"] = "dispatch_failed"
            record["message"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            record["action"] = "dispatch_failed"
            record["message"] = str(exc)

    plan = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_dt.isoformat(),
        "repository": repository,
        "ref": ref,
        "dry_run": bool(dry_run),
        "max_dispatches": max_dispatches,
        "active_analysis_crawl_ids": sorted(active_ids),
        "unknown_active_analysis_runs": unknown_active,
        "candidate_count": len(dispatchable),
        "dispatched": dispatched,
        "entries": entries,
    }
    return plan


def _write_json(path: Optional[str], payload: Dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _github_outputs(path: Optional[str], values: Dict[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            if isinstance(value, bool):
                value = "true" if value else "false"
            if value is not None and "\n" not in str(value) and "\r" not in str(value):
                handle.write(f"{key}={value}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default="reports/scan-state")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN", ""))
    parser.add_argument("--api-url", default=os.environ.get("GITHUB_API_URL", ""))
    parser.add_argument("--ref", default="main")
    parser.add_argument("--max-dispatches", type=int, default=1)
    parser.add_argument("--now", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default=None)
    parser.add_argument("--github-output", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.repository or not args.token:
        print("::error::repository and GitHub token are required", file=sys.stderr)
        return 2
    client = GitHubClient(
        args.token,
        args.repository,
        api_url=args.api_url or "https://api.github.com",
    )
    try:
        plan = run_dispatch_plan(
            args.state_dir,
            client,
            repository=args.repository,
            ref=args.ref,
            max_dispatches=args.max_dispatches,
            now=args.now or None,
            dry_run=args.dry_run,
        )
    except (StateError, ValueError) as exc:
        print(f"::error::Dispatcher failed: {exc}", file=sys.stderr)
        return 2
    _write_json(args.report, plan)
    _github_outputs(
        args.github_output,
        {
            "dry_run": plan["dry_run"],
            "candidate_count": plan["candidate_count"],
            "dispatched": plan["dispatched"],
        },
    )
    print(json.dumps(plan, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
