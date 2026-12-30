# AGENTS.md – Coding Agent Guide for pdf-crawler

> This file contains orientation instructions for AI coding agents (GitHub Copilot,
> Claude, GPT, etc.) working on the **mgifford/pdf-crawler** repository.
> Read this file first before exploring or modifying any code.

---

## What this repository does

**pdf-crawler** is a serverless PDF accessibility auditor that runs entirely on
GitHub Actions + GitHub Pages.  It:

1. **Crawls** a target website with a Scrapy spider (`scripts/pdf_spider.py`) to
   discover PDF (and other document) URLs.
2. **Maintains a YAML manifest** (`reports/manifest.yaml`) with every discovered
   file's URL, MD5 hash, and accumulated accessibility results.  Files whose
   MD5 hash has not changed since the last run are skipped automatically.
3. **Analyses** each pending PDF for WCAG / EN 301 549 accessibility issues
   (`scripts/pdf_analyser.py`).
4. **Generates** Markdown and JSON reports (`scripts/generate_report.py`).
5. **Publishes** results to GitHub Pages (`docs/`).

Users submit scan requests by opening a GitHub issue with the title
`SCAN: https://example.com`.  The crawl workflow fires automatically, then
chains into the analysis workflow.

---

## Repository layout

```
pdf-crawler/
├── .github/
│   ├── copilot-instructions.md   # points here and to policy docs
│   ├── ISSUE_TEMPLATE/scan.md    # issue template for scan requests
│   └── workflows/
│       ├── crawl.yml             # Step 1 – crawl a site for PDFs
│       ├── analyse.yml           # Step 2 – analyse PDFs for accessibility
│       └── pages.yml             # Deploy GitHub Pages
├── docs/
│   └── index.html                # GitHub Pages submission form (static HTML)
├── reports/
│   ├── README.md                 # Manifest schema documentation
│   ├── manifest.yaml             # Committed; grows over time (MD5-deduplicated)
│   ├── report.md                 # Regenerated on each run
│   └── report.json               # Regenerated on each run
├── scripts/
│   ├── robots.py                 # Shared robots.txt rules for every download
│   ├── pdf_spider.py             # Scrapy spider – downloads PDF files
│   ├── crawl.py                  # Crawl wrapper + manifest update
│   ├── manifest.py               # YAML manifest management (MD5 dedup)
│   ├── pdf_analyser.py           # Accessibility checks (pikepdf-based)
│   ├── crawl_handoff.py          # Checks crawl results before they are published
│   ├── analysis_handoff.py       # Passes results from the read-only job to publishing
│   ├── rebuild_publication.py    # Rebuilds a publication when another scan pushed first
│   ├── analyse_files.py          # Same checks on given files, no manifest (used by vital-core)
│   └── generate_report.py        # Markdown + JSON report generator
├── tests/                        # pytest test suite
├── ACCESSIBILITY.md              # Accessibility policy and contributor requirements
├── SUSTAINABILITY.md             # Sustainability policy and AI usage guidelines
├── pyproject.toml                # Python project metadata (uv-managed)
├── uv.lock                       # Locked Python dependencies for reproducible installs
├── requirements.txt              # Python dependencies
└── README.md                     # User-facing documentation
```

---

## How to set up locally

```bash
# Clone
git clone https://github.com/mgifford/pdf-crawler.git
cd pdf-crawler

# Install uv (recommended: standalone installer)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install dependencies
uv sync --frozen --dev

# Run the test suite
uv run python -m pytest tests/ -v
```

---

## Running the tools

```bash
# Crawl a site (up to 2500 pages by default)
python scripts/crawl.py --url https://example.com

# Limit page crawl
python scripts/crawl.py --url https://example.com --max-pages 200

# Analyse downloaded PDFs
python scripts/pdf_analyser.py

# Generate reports
python scripts/generate_report.py

# Analyse files another tool downloaded (no crawl, no manifest)
python scripts/analyse_files.py --input files.json --output results.json
```

`analyse_files.py` is the entry point other tools rely on, such as
[vital-core](https://github.com/mgifford/vital-core), which checks the PDFs
each site links to. Keep its input and output shapes stable.

---

## Testing

All tests live in `tests/` and use **pytest**.

```bash
python -m pytest tests/ -v
```

All tests must pass before any PR is merged.  Do not delete or weaken
existing tests.  New behaviour must be covered by a new test that follows the
patterns in `tests/`.

---

## GitHub Actions workflows

| Workflow | File | Trigger |
|----------|------|---------|
| Crawl Site for PDFs | `crawl.yml` | Issue opened/reopened with `SCAN:` title, or manual dispatch |
| Analyse PDFs for Accessibility | `analyse.yml` | After a recognised scan crawl succeeds, or manual dispatch with the original `crawl_run_id` |
| Deploy GitHub Pages | `pages.yml` | After analysis, or manual dispatch |
| Rescue Abandoned Scans | `rescue_abandoned_scans.yml` | Manual dispatch (dry-run by default; scheduled trigger currently disabled) |
| Site check | `site-check.yml` | Pull requests and pushes to `main` that change the home page, or manual dispatch |
| Dispatch Actionable Scans | `dispatch_actionable_scans.yml` | Every 6 hours, or manual dispatch (dry-run by default) |

### Key workflow details

- **Crawl limits:** default `max_pages=2500` (URLs visited), default
  `max_pdfs=200` (PDFs analysed).  Both are saved to `scan-meta/` for the
  analysis workflow to read.
- **robots.txt:** the spider, the sitemap and search fallbacks and the refetch
  step all follow robots.txt, matched against the name `pdf-crawler`
  (`scripts/robots.py`).  Links left out are listed in `_robots_blocked.json`
  and counted in the scan's discovery record.  A scan that found only PDFs it
  may not download is failed, not a zero-PDF result.
- **Job separation:** the `crawl` job in `crawl.yml` visits untrusted websites
  and the `analyse` job in `analyse.yml` opens untrusted PDFs.  Both must stay
  read-only.  The `publish` job in each workflow can write, so it must never
  crawl a site, open a PDF or use a shared cache.  `scripts/crawl_handoff.py`
  and `scripts/analysis_handoff.py` pass results between the jobs and treat
  them as untrusted data.
- **Timeout handling:** `pdf_analyser.py` uses `multiprocessing.Process` with a
  fork context for per-file analysis timeouts.  `SIGALRM` was removed because
  it cannot interrupt C-extension calls in pdfminer/pikepdf.  The parent must
  read the child's result before joining it, or results over about 64 KB block
  and look like timeouts.
- **Failed PDFs:** a PDF that times out or fails is tried once more, with three
  times the time limit, then left as an analysis error
  (`MAX_DOCUMENT_ATTEMPTS`).  It does not restart the scan again, and the scan
  stays open as incomplete.  A new scan starts the count again.
- **Unreadable files:** a file that cannot be read as a PDF is an
  `unreadable_file` error, never an accessibility result.  `load_manifest`
  corrects older entries that were saved as analysed.  `check_file` and
  `analyse_files.py` still return `BrokenFile: true`.
- **Deduplication:** `manifest.py` computes an MD5 hash for each discovered
  file.  Unchanged files are skipped on subsequent runs, keeping CI compute low.
- **Auto-continue (`scan-partial`):** The crawl writes validated
  `scan-meta/request.json` and a frozen `scan-meta/work_items.json` work list.
  Every continuation carries the original crawl run ID and restores that run's
  metadata and PDF artifact.  Up to five automatic continuations are
  dispatched through the shared `scripts/scan_lifecycle.py` decision.
- **Completion:** A scan is complete only when every item in its frozen work
  list is analysed by the requested engine and a matching report has been
  committed and pushed successfully.  Pending inputs, analysis errors, missing
  artifacts, mismatched reports, failed publication, and unreachable discovery
  are not completion.  See the issue lifecycle table in `README.md`.
- **Publishing at the same time:** Every scan rewrites the same shared report
  files.  If another scan pushes first and Git cannot combine the two, the
  publishing jobs run `scripts/rebuild_publication.py`.  It merges this scan's
  results into the latest manifest, rebuilds the reports and pushes again, up to
  five attempts.  If that fails, the scan is left publication-pending.
- **Publication retry:** When an analysis run leaves
  `scan-publication-pending`, manually dispatch `analyse.yml` with
  `publication_retry_run_id` set to that run's ID.  The retry restores the
  uploaded `accessibility-report` artifact, merges this scan's engine results
  into the latest manifest, and republishes without reanalysis.  It restores
  only this scan's own state, so newer results from other scans are kept.
- **Durable scan state:** Crawl commits a versioned state record under
  `reports/scan-state/` for the logical scan (issue + original crawl run).
  Analysis acquires a revision/attempt lease, syncs per-document progress from
  the manifest, and records the shared lifecycle outcome in the same commit as
  the reports.  See `reports/scan-state/README.md`; the manifest stays the
  global result/cache inventory, not the queue of record.
- **Recovery paths:** Missing pending PDFs are refetched only from the frozen
  work list with robots.txt, timeout/size/delay controls, and content-hash
  verification. A PDF that robots.txt does not allow becomes a
  `robots_disallowed` error and is not retried in that scan. Compatible results are reused across URLs/sites only when
  hash and engine/veraPDF/rules profile fingerprints match. The scheduled
  `6 - Dispatch Actionable Scans` workflow is a manual-dry-run-by-default
  fallback to completion-triggered continuation.
- **Historical reconciliation:** `scripts/reconcile_scans.py` is a local,
  read-only dry-run helper that inventories open one-time scans from issue,
  archive, manifest, workflow-run, and state evidence. It has no write/apply
  mode; any live remediation needs explicit maintainer approval for a named
  scope. See `reports/reconciliation/README.md`.
- **Retention:** the issue queue is the long-term outcome record. Crawl inputs
  are retained for one day and analysis recovery artifacts for seven days.
  `scripts/prune_scan_data.py` is a dry-run-first archive sweep for dated
  per-scan report paths older than seven days; it never edits manifest,
  current reports, issues, or Git history.
- **Debugging a stuck scan:** Inspect the lifecycle step output and
  `scan-meta/lifecycle_decision.json` (also in the accessibility-report
  artifact).  Check `scan-meta/request.json` for the original `crawl_run_id`,
  the attempt number in the workflow dispatch, and whether the original crawl
  artifact still exists (retention is 24 hours).

---

## Accessibility policy

See **[ACCESSIBILITY.md](./ACCESSIBILITY.md)** for the full policy.  Key rules
for agents:

- All changes to `docs/index.html` must pass the Form Accessibility checklist
  in ACCESSIBILITY.md §6.
- New or modified PDF checks in `scripts/pdf_analyser.py` must reference the
  relevant WCAG success criterion or PDF/UA requirement.
- Use person-centred, inclusive language throughout.

---

## Sustainability policy

See **[SUSTAINABILITY.md](./SUSTAINABILITY.md)** for the full policy.  Key rules
for agents:

- Before proposing any change, ask: is this change genuinely needed?  Choose
  the simplest, lowest-compute approach.
- All PRs must include a sustainability impact note:
  `improves / neutral / regresses`.
- Do not add always-on CI steps that fire unconditionally on every push.
- Gate new CI steps on relevant path filters where practical.
- No new unjustified third-party `<script>` tags or CDN dependencies in
  `docs/index.html`.
- Disclose AI assistance used in the PR description.

---

## Pull request checklist

Before opening a PR, confirm:

- [ ] `python -m pytest tests/ -v` passes (all tests green)
- [ ] No existing tests deleted or weakened
- [ ] Accessibility impact noted (see ACCESSIBILITY.md)
- [ ] Sustainability impact noted: `improves / neutral / regresses`
- [ ] No new unjustified third-party dependencies
- [ ] AI assistance disclosed if used
- [ ] If AI assistance was used, the **`README.md` § AI Disclosure** table has
      been updated to reflect any new LLM or tool involved (model name,
      provider, and purpose)

---

## Coding conventions

- **Language:** Python 3.11+
- **Style:** follow the existing code style in `scripts/`.  No formatter is
  enforced, but keep changes consistent with the surrounding code.
- **Dependencies:** declared in `pyproject.toml` (with `uv.lock`); keep
  `requirements.txt` aligned for compatibility by exporting from the lockfile:
  `uv export --format requirements.txt --no-hashes -o requirements.txt`.
  Add new packages only when strictly necessary.
- **Comments:** match the style of existing comments; do not add verbose or
  redundant comments.
- **Errors:** document any errors encountered and the workaround applied (in the
  PR description or inline if the workaround is non-obvious).

---

## Known limitations

- Automated PDF checks cover a subset of WCAG / PDF UA requirements; a "pass"
  does not guarantee full accessibility.
- PDF forms (`Form: true` in the manifest) require manual accessibility review.
- The GitHub Pages form requires JavaScript for URL validation and form
  submission.
- GitHub Actions hosted-runner region and energy mix are not user-selectable.

---

*Last updated: 2026-03-17*
