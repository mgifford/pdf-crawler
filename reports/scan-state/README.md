# Durable scan state

One JSON file exists for each crawl generation, for example:

```
reports/scan-state/issue-309-crawl-1234567.json
```

This is the **queue of record** for a logical scan.  `reports/manifest.yaml`
remains the global document/result inventory and content-hash cache.  GitHub
Actions artifacts are temporary inputs; the committed state file and its
append-only checkpoint ledger survive a clean runner.

## Schema (version 1)

| Field | Purpose |
| --- | --- |
| `scan_id` | Stable logical identity: issue number + original crawl run |
| `request`, `request_fingerprint` | Validated immutable options for this generation |
| `scope`, `limits`, `profile` | Canonical seed/site, total user scope, batch budget, checker/rules fingerprint |
| `revision` | Monotonic fencing revision for leases and concurrent writers |
| `status` | `queued`, `in_progress`, `retry_scheduled`, `publication_pending`, `complete`, `incomplete`, `failed`, or `cancelled` |
| `attempt` | Automatic worker attempt number |
| `lease` | Worker run ID, attempt, fencing revision, acquisition and expiry time |
| `discovery` | Page coverage, limitations, and whether discovery finished |
| `work.items` | Frozen URL inventory with document ID, SHA-256/MD5, per-document state, attempts, and error kind |
| `work.counts` | Derived counts; never hand-edited |
| `publication` | Publication state and report identity (`scan_id`) |
| `terminal_reason` | Shared Phase 0 lifecycle reason when the scan is terminal |

Per-document states distinguish `pending`, `running`, `completed`,
`retryable_error`, `terminal_error`, `excluded`, and `reused`.  A changed
content hash resets that document to pending and records `previous_content`
and `content_changed_at`; it never silently applies an old result to new bytes.

## Checkpoints, leases, and recovery

- `<scan_id>.json` is written atomically (temporary file + replace).
- `<scan_id>.json.bak` keeps the previous valid revision for recovery.
- `<scan_id>.checkpoints.jsonl` records compact revision/status/count summaries.
  A partial trailing line is ignored; `scan_state.py repair` truncates it.
  A corrupt non-tail line fails closed.
- A worker must hold a matching worker ID, attempt, and revision lease.  An
  expired lease can be taken over; the old worker's revision/worker/attempt
  then fails fencing checks.
- `python scripts/scan_state.py restore-artifacts --crawl-run-id <id>`
  reconstructs the request/work scope from state when the metadata artifact
  is gone.
- `python scripts/scan_state.py list`, `plan --scan-id <id>`, and
  `dispatch-plan` are read-only operator inspection commands.  The dispatcher
  plan excludes complete, leased, and no-work scans.
- `python scripts/refetch_pending.py ...` restores missing pending PDFs from
  the frozen URL list. It is sequential, checks robots.txt, applies timeout,
  request-delay, and 200 MB response caps, rejects HTML error pages, and
  verifies the original SHA-256/MD5. Changed bytes become explicit content
  observations and a fresh crawl is required instead of substituting them.
  With `--manifest`, PDFs that robots.txt does not allow become
  `robots_disallowed` errors, which exclude them from further attempts.
- `python scripts/reuse_cache.py ...` reuses a result across URLs/sites only
  when content hash and the complete checker profile match. New analysis
  records include `profile_fingerprint`; legacy records without one are not
  reused. Legacy MD5-only matching is labelled `md5`.
- The scheduled `6 - Dispatch Actionable Scans` workflow runs every six hours
  as a fallback and can be manually dry-run. It checks actual active analysis
  runs, issue state, cancellation labels, retry timing, and a bounded
  dispatch budget (default one). Normal completion-triggered continuation
  remains the primary path.
- `python scripts/scan_state_experiment.py` runs the offline cancellation
  experiment: partial checkpoint, cancelled lease, early takeover rejection,
  expiry takeover, old-worker fencing, remaining-batch recovery, and complete
  publication.

State and checkpoint records are retained as audit evidence, including after
terminal publication.  Redundant checkpoint segments may be compacted only
after the matching final report has been verified and published; request
provenance, the final state, and the report/scan identity must remain.

The state contains URLs, hashes, and status metadata only.  PDF binaries are
never committed to Git.
