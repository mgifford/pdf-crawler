# Lessons learned: making scan recovery and reporting honest

These notes capture what we learned while delivering Phases 0–3 for
[#310](https://github.com/mgifford/pdf-crawler/issues/310),
[#311](https://github.com/mgifford/pdf-crawler/issues/311),
[#312](https://github.com/mgifford/pdf-crawler/issues/312) and
[#313](https://github.com/mgifford/pdf-crawler/issues/313). They are a working
record for future maintainers, not a promise that every edge case is solved.

## Lessons

### 1. A cumulative cache is not a work queue

A site manifest grows across unrelated scans and engine choices. It cannot
prove what one issue requested, what was attempted, or what remains. Add a
request-scoped durable state record for the queue of record, and keep the
manifest as the shared document and result inventory.

### 2. Preserve provenance before filling gaps

Old reports did not have scan IDs, checker profile fingerprints, or a frozen
work list. That missing information is itself evidence. Record it as unknown.
Do not derive a new “original” scope from today's cumulative manifest and
present it as historical fact.

### 3. Hash the bytes, not the hostname

The same host can host unrelated scans, and the same bytes can appear at
several URLs. Treat identical content hashes as the evidence for duplicate
content. Same site or same request settings is a prompt for review, not proof
of duplication. When hashes are missing, compare the content as unknown.

### 4. Give errors a reason and a budget

A missing file, a timeout, an unsupported file and changed bytes need different
responses. Missing inputs can be retried from the frozen inventory; unsupported
or oversized files are terminal exclusions; changed content requires a fresh
crawl. Count these states separately so a failure is never silently reported
as an accessibility result.

### 5. Time is the operating budget

GitHub Actions time limits matter more than hosted CPU cost here. Use wall-clock
limits, process a bounded batch, write progress at safe points, and continue
with the remaining work. During the #309 pilot, one 2,400-second analysis pass
completed 71 of 87 downloaded files. Running the remaining 16 in a second pass
was safe because the checkpointed work list was still intact.

### 6. Avoid consuming retry budget at the wrong moment

Do not sync an intermediate partial result when it would turn waiting items
into exhausted retries. Checkpoint once the batch boundary is real. A lease and
strict revision check also stop an older worker from overwriting a newer
attempt after a timeout or takeover.

### 7. A status comment should update, not pile up

Full PDF tables on every continuation bury the important progress and repeat
the same information. Keep one bot-owned comment per logical scan, identified
by a hidden stable marker. Update it in place. Put coverage, errors, next
actions and exact report links in the comment, and leave the full detail in
the downloadable report.

### 8. Separate coverage from accessibility

A larger crawl is not proof of new PDFs; absence is not proof of deletion. A
completed check that finds a failure after an earlier error is newly verified,
not a regression. Compare accessibility outcomes only when the URL, bytes,
engine, and known checker profile are compatible. If the profile is unknown,
say “not comparable” rather than making a trend claim.

### 9. “Accessible” is a claim; describe the automated result

An automated checker covers only part of WCAG and PDF/UA requirements. Report
“no automated issues detected” and “automated issues detected” where that is
what was measured. Keep legacy machine fields for compatibility, but do not
turn a pass in the checker into a statement of conformance.

### 10. Retention is part of the design

The issue queue is the long-term record of outcomes and execution errors.
Downloaded inputs and archived report copies are temporary. Set explicit
retention, clean up on schedule, and delete local downloads after use. Retention
limits protect people's data; deleting files from the current Git tree does
not erase older Git objects, so a true history purge needs a separate,
deliberate decision.

### 11. Issue automation is a loaded tool

Closing keywords have power even in a sentence saying “do not close.” A
reopened scan issue can also start a new crawl. Both happened while #309 was
being finalised. Restore the issue state, delete unintended artifacts, record
what happened, and avoid using reopen as a retry button. Prefer an explicit
maintenance action with a named scope.

### 12. Verify the exact report before calling it done

A report is not complete just because a file exists. Check its stable scan ID,
work-list coverage, file size and SHA-256 integrity. A complete lifecycle
result also needs successful publication and a report that belongs to that
request. Unknown or mismatched evidence must fail closed.

## Lessons from December 2026

These come from work on scan time ([#337](https://github.com/mgifford/pdf-crawler/issues/337)),
publishing, retries and robots.txt.

### 13. Check that a timeout is real

Some PDFs that “timed out” had finished. The parent process waited for the
child to exit before reading its result, and a result over about 64 KB blocked
the child. Read the result first, then join. Longer limits and more retries
would only have hidden this
([#345](https://github.com/mgifford/pdf-crawler/pull/345)).

### 14. Retry only what can change

Each retry runs a full analysis and publish. In one `princegeorge.ca` scan, the
last four of six runs, about 25 minutes, had only one PDF left, and robots.txt
did not allow it. Give permanent causes their own error kind, and limit the
attempts for the rest
([#349](https://github.com/mgifford/pdf-crawler/pull/349)). Other permanent
download failures, such as a deleted PDF, are still retried.

### 15. “Could not check” is not a result

Files that could not be opened as PDFs had been counted as analysed. They are now
errors, and older entries are corrected when the manifest is loaded
([#348](https://github.com/mgifford/pdf-crawler/pull/348)). In the same way, a
scan that was not allowed to download any PDFs is failed, not a site with none.

### 16. Merge results, not generated files

Every scan rewrites the same report files, so scans that finish together
conflict. Git cannot combine generated files usefully. Merge this scan's results
into the latest manifest and rebuild the reports
([#341](https://github.com/mgifford/pdf-crawler/pull/341)). A retry must restore
only its own scan's state, or it undoes newer results from other scans.

### 17. A rule must cover every way in

The step that downloaded missing PDFs followed robots.txt, but the spider and the
sitemap and search fallbacks did not. Framework defaults were part of the cause:
Scrapy's `ROBOTSTXT_OBEY` is off unless a project sets it. Search for every place
that makes a request, and share one implementation (`scripts/robots.py`).

### 18. Measure the effect before changing scope

Checking the 33,759 PDFs in the manifest against current robots.txt files took
under two minutes. It showed that 1,224, on 17 of 84 sites, are no longer
allowed. Totals from before and after a change like this are not comparable, so
say so in the pull request and the documentation.

### 19. Test with the real tool and real data

A test that ran Scrapy against a small local site found that a disallowed
starting page was not being recorded, which mocked tests had missed. Running
against the real manifest and saved scan state found older entries that new test
data did not include.

## Future checklist

- [ ] Name the scan identity and the request-specific work list.
- [ ] Say which evidence is known, provisional or unknown.
- [ ] Separate discovery, content and accessibility comparisons.
- [ ] Keep an explicit attempt, retry and wall-clock budget.
- [ ] Update one status comment rather than adding another report table.
- [ ] Check retention, privacy and temporary storage before downloading data.
- [ ] Verify the report identity and integrity before closing an issue.
- [ ] Close an issue only for its own verified outcome, and record the reason.
- [ ] Decide whether each new kind of error can succeed on a retry.
- [ ] Apply access rules, such as robots.txt, to every place that downloads.
- [ ] Try the change against the real manifest or a small local site.
- [ ] Avoid automated closing keywords and issue reopen as generic controls.

## Open thread

Phase 2 remains open because
[#307](https://github.com/mgifford/pdf-crawler/issues/307) is still a partial
scan. The Phase 3 reporting tools are merged; optional enhancements such as a
downstream ledger fixture should be separate issues.
