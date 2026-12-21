# Phase 2 reconciliation dry-run inventory

Generated: `2026-12-21T11:24:23.189762+00:00`

> Read-only plan. It does not change issues, labels, reports, manifests, state, or launch workflows.

## Summary

- Open recognised one-time scan requests: **9**
- Classification: `{"stranded_partial": 9}`
- Requests with an archived structured inventory available: **8**
- Latest-reported pending count sum (not deduplicated): **7142**
- Current-manifest pending-bytes estimate sum (not deduplicated): **11738586386**
- Wall-clock budget: analysis job 60 min / soft analyser 2400 s; crawl job 75 min. Hosted CPU cost is not a budget input.

## Proposed dispositions

| Issue | Class | Reported total | Manifest view | Inventory snapshot | Planned action |
|---:|---|---:|---|---|---|
| #33 | stranded_partial | 1972 | 266 analysed, 525 pending, 1181 errors | available | review_inventory_then_targeted_recovery |
| #113 | stranded_partial | 736 | 272 analysed, 335 pending, 129 errors | not verified | collect_inventory_evidence_before_recovery |
| #261 | stranded_partial | 4655 | 143 analysed, 4398 pending, 114 errors | available | review_inventory_then_targeted_recovery |
| #268 | stranded_partial | 562 | 89 analysed, 325 pending, 148 errors | available | review_inventory_then_targeted_recovery |
| #282 | stranded_partial | 301 | 91 analysed, 95 pending, 115 errors | available | review_inventory_then_targeted_recovery |
| #286 | stranded_partial | 976 | 102 analysed, 858 pending, 113 errors | available | review_inventory_then_targeted_recovery |
| #297 | stranded_partial | 1073 | 102 analysed, 858 pending, 113 errors | available | review_inventory_then_targeted_recovery |
| #307 | stranded_partial | 845 | 189 analysed, 544 pending, 112 errors | available | review_inventory_then_targeted_recovery |
| #309 | stranded_partial | 207 | 108 analysed, 6 pending, 93 errors | available | pilot_recovery_after_approval |

## Evidence notes

### #33 — SCAN: nsf.gov
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 220, "analysed": 266, "errors": 1181, "issues_found": 46, "pending": 525, "total": 1972}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/33#issuecomment-5148280405))
- Archive: `2026-07-31_19-42-47-847_nsf.gov.html`; archive total 1972, matches latest reported total: `True`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (original) view: `{"analysed": 266, "errors": 1181, "pending": 525, "total": 1972}`; error classes: `{"missing_input": 1180, "unsupported_file_type": 1}`
- Risk flags: `archive_progress_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #113 — SCAN: https://www.pa.gov/
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 54, "analysed": 272, "errors": 129, "issues_found": 218, "pending": 335, "total": 736}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/113#issuecomment-4984420623))
- Archive: `2026-03-16_17-12-25-251_pa.gov.html`; archive total 212, matches latest reported total: `False`; progress matches: `None`; structured URL snapshot: `False`
- Current manifest (original) view: `{"analysed": 272, "errors": 129, "pending": 335, "total": 736}`; error classes: `{"missing_input": 129}`
- Risk flags: `archive_total_differs_from_latest_report, missing_input_errors_present, original_inventory_not_verified`
- Next step: Do not invent an inventory from the cumulative manifest; collect or approve a historical snapshot first.

### #261 — SCAN: https://www.energy.gov BLOOM
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 197, "analysed": 729, "errors": 241, "issues_found": 532, "pending": 3685, "total": 4655}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/261#issuecomment-5061181634))
- Archive: `2026-07-15_16-10-58-474_energy.gov.html`; archive total 4642, matches latest reported total: `False`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (bloom) view: `{"analysed": 143, "errors": 114, "pending": 4398, "total": 4655}`; error classes: `{"missing_input": 114}`
- Risk flags: `archive_progress_differs_from_latest_report, archive_total_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #268 — SCAN: https://www.cc-coeurdegaronne.fr BLOOM
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 0, "analysed": 89, "errors": 148, "issues_found": 89, "pending": 325, "total": 562}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/268#issuecomment-5061307975))
- Archive: `2026-07-23_13-38-15-014_cc-coeurdegaronne.fr.html`; archive total 562, matches latest reported total: `True`; progress matches: `True`; structured URL snapshot: `True`
- Current manifest (bloom) view: `{"analysed": 89, "errors": 148, "pending": 325, "total": 562}`; error classes: `{"missing_input": 148}`
- Risk flags: `missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #282 — SCAN: https://www.rijksoverheid.nl
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 14, "analysed": 91, "errors": 115, "issues_found": 77, "pending": 95, "total": 301}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/282#issuecomment-5841761196))
- Archive: `2026-09-25_21-20-32-057_rijksoverheid.nl.html`; archive total 301, matches latest reported total: `True`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (original) view: `{"analysed": 91, "errors": 115, "pending": 95, "total": 301}`; error classes: `{"missing_input": 115}`
- Risk flags: `archive_progress_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #286 — SCAN: https://www.luton.gov.uk/
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 67, "analysed": 97, "errors": 110, "issues_found": 30, "pending": 769, "total": 976}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/286#issuecomment-5934329781))
- Archive: `2026-10-01_11-30-57-766_luton.gov.uk.html`; archive total 568, matches latest reported total: `False`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (original) view: `{"analysed": 102, "errors": 113, "pending": 858, "total": 1073}`; error classes: `{"missing_input": 113}`
- Risk flags: `archive_progress_differs_from_latest_report, archive_total_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #297 — SCAN: https://www.luton.gov.uk
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 72, "analysed": 102, "errors": 113, "issues_found": 30, "pending": 858, "total": 1073}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/297#issuecomment-6526338937))
- Archive: `2026-10-30_11-40-34-722_luton.gov.uk.html`; archive total 1073, matches latest reported total: `True`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (original) view: `{"analysed": 102, "errors": 113, "pending": 858, "total": 1073}`; error classes: `{"missing_input": 113}`
- Risk flags: `archive_progress_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #307 — SCAN: https://www.torcnm.gov BLOOM
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 5, "analysed": 189, "errors": 112, "issues_found": 184, "pending": 544, "total": 845}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/307#issuecomment-7053780618))
- Archive: `2026-11-20_20-24-11-094_torcnm.gov.html`; archive total 845, matches latest reported total: `True`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (bloom) view: `{"analysed": 189, "errors": 112, "pending": 544, "total": 845}`; error classes: `{"missing_input": 112}`
- Risk flags: `archive_progress_differs_from_latest_report, missing_input_errors_present`
- Next step: Review the matching archived inventory before targeted recovery.

### #309 — SCAN: https://lib.hoover.mcdaniel.edu BLOOM
- Labels: `scan-partial`
- Latest reported counts: `{"accessible": 2, "analysed": 108, "errors": 93, "issues_found": 106, "pending": 6, "total": 207}`
- Latest status kind: `paused` ([comment](https://github.com/mgifford/pdf-crawler/issues/309#issuecomment-7446537319))
- Archive: `2026-12-05_18-31-31-297_lib.hoover.mcdaniel.edu.html`; archive total 207, matches latest reported total: `True`; progress matches: `False`; structured URL snapshot: `True`
- Current manifest (bloom) view: `{"analysed": 108, "errors": 93, "pending": 6, "total": 207}`; error classes: `{"missing_input": 93}`
- References other issues: #305
- Risk flags: `archive_progress_differs_from_latest_report, missing_input_errors_present`
- Next step: Approved pilot scope; collect exact inventory evidence and recover only bounded missing inputs.

## Overlap review (not automatic duplicates)

- `same_request_parameters`: #286, #297 — Same request parameters, but identical archived content has not been established.

## Approval gate

Read-only plan. There is no live remediation entry point in this helper or a workflow. Any future issue/label/report change needs separate maintainer approval.

This helper has no write mode: no issue labels/comments, workflow dispatch, report changes, state writes, or downloads occur.
