# Read-only scan reconciliation

`scripts/reconcile_scans.py` produces a local, read-only inventory of open
one-time `SCAN:` / `PDF-CRAWL:` requests. It is intended for Phase 2 planning:
it does not change issues, labels, comments, reports, manifests, or durable
state, dispatch workflows, or download documents.

## Local use

The helper reads local manifest/archive/state files and read-only GitHub issue,
comment, workflow-run, and artifact metadata.

```bash
# Uses GITHUB_TOKEN / GH_TOKEN, or fall back to an existing gh login
uv run python scripts/reconcile_scans.py --use-gh-auth

# Or pass an explicit token
GITHUB_TOKEN="$(gh auth token)" uv run python scripts/reconcile_scans.py
```

Default outputs:

- `reports/reconciliation/phase2-plan.json`
- `reports/reconciliation/phase2-plan.md`

Useful options: `--archive-root docs/reports`, `--archive-index
docs/reports/index.json`, `--state-dir reports/scan-state`, `--manifest
reports/manifest.yaml`, `--output-json`, `--output-md`, `--now`, `--print-json`.

## Evidence model

For each recognised open issue the plan records:

- original title/body scope: canonical seed URL, site, crawler, veraPDF,
  language, and issue-body vs default limits;
- latest bot status comment and latest full report-count comment;
- exact issue/comment-linked archived report, its summary, whether structured
  URL inventory exists, and whether its content-hash set matches another case;
- current manifest view for the requested engine, with error classes
  (`missing_input`, `unsupported_file_type`, `oversized_file`, `timeout`, others);
- latest referenced workflow run, conclusion, and artifact availability;
- durable state if one exists (historical records may legitimately have none);
- classification, risk flags, proposed disposition, and next step.

Absence of a report, archive, URL inventory, or durable state is recorded as
unknown — never as zero pending or success. A missing engine record is counted
as pending for that engine, not borrowed from another engine.

## Classification and duplicate rule

The helper classifies `stranded_partial`, `active_worker`,
`completed_but_open`, `publication_pending`, `failed`, `stale_in_progress`,
and other states conservatively. Its proposed actions are advisory only.

Two cases are flagged as **identical-content duplicates** only when their
archived content-hash sets are equal. Same host or identical request
parameters are review prompts, not proof of duplication. #309 referencing
#305 is preserved as an intentional comparison reference, not a duplicate.

The operating budget is wall-clock timeout, not paid hosted CPU: the analysis
job is capped at 60 minutes with a 2,400-second soft analyser timeout, the
crawl at 75 minutes, and the manual queue at 90 minutes. The plan does not
invent per-request runtime estimates without observed timings.

## Approval gate

There is no live remediation entry point in this repository or helper. The
helper has no `--apply` mode. Any future issue/label/comment change, workflow
dispatch, or recovery run requires explicit maintainer approval for a named
scope (currently the approved pilot is #309).
