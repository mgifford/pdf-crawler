# pdf-crawler

**A free, zero-infrastructure PDF accessibility scanner.**
Point it at any website, it will begin a process that might take an hour to crawl 
your site, discover most of the PDFs and then flag common accessibility issues. 
It then posts a public report of the discoveries. All through a GitHub issue.  
No servers to deploy, no accounts to configure, no software to install.

**How it works in three steps:**

1. Fill out the [web form](https://mgifford.github.io/pdf-crawler/) — it
   creates a GitHub issue titled `SCAN: https://…` with a single click.
2. GitHub Actions crawls the site for up to one hour, analyses every PDF it
   finds, and posts the full results as a comment on that issue.
3. The issue is **automatically closed** once the complete, verified report is
   published.  The report is **public**.  Reopen the issue any time to request
   a fresh scan.

---

## What it does

1. **Crawls** a website for PDF (and other document) files using
   [Scrapy](https://scrapy.org).
2. **Maintains a YAML manifest** (`reports/manifest.yaml`) with every
   discovered file's URL, MD5 hash, and accessibility results.  Files whose
   MD5 hash has not changed since the last run are **skipped** automatically.
3. **Analyses** each pending PDF for the following accessibility issues
   (based on WCAG 2.x / EN 301 549):

   | Check | WCAG SC | Description |
   |-------|---------|-------------|
   | `TaggedTest` | – | Is the document tagged? |
   | `EmptyTextTest` | 1.4.5 | Does it contain real text (not just images)? |
   | `ProtectedTest` | – | Is it protected against assistive technologies? |
   | `TitleTest` | 2.4.2 | Does it have a title with `DisplayDocTitle` set? |
   | `LanguageTest` | 3.1.1 | Does it have a valid default language? |
   | `BookmarksTest` | 2.4.1 | For documents > 20 pages, does it have bookmarks? |
   | `ImageAltTextTest` | 1.1.1 | Do all Figure structure elements carry alternate text? |

4. **Generates reports** in Markdown and JSON.
5. **Deletes the PDF files** after analysis to keep the repository small;
   only the YAML manifest is committed.

---

## Interpreting results

The automated checks above are a **first step**, not a complete accessibility
audit.

| Level | What it tells you |
|-------|-------------------|
| All checks pass | The document meets a basic set of machine-testable criteria. |
| [veraPDF](https://verapdf.org/) pass | The document also conforms to PDF/A or PDF/UA as verified by the leading open-source conformance checker (run separately). |
| Manual review complete | The document has been tested by a person using assistive technology — the only way to confirm true accessibility. |

Passing every automated check is good.  Passing [veraPDF](https://verapdf.org/)
as well is better.
**Manual testing is still required and will always be required.**  Automated
tools cannot evaluate reading order, meaningful link text, appropriate use of
heading levels, table header associations, or the accessibility of form fields,
among other criteria.

### Further reading

- [PDF Accessibility Checklist – Canada.ca](https://a11y.canada.ca/en/pdf-accessibility-checklist/)
  — a practical, human-centred checklist for evaluating PDF accessibility.
- [Tagged PDF Q&A – PDF Association](https://pdfa.org/resource/tagged-pdf-q-a/)
  — authoritative answers on PDF tagging from the PDF standards body.
- [PDF Accessibility (pdfa11y) – Drupal.org](https://www.drupal.org/project/pdfa11y)
  — a Drupal module that validates PDFs for accessibility before they are published on Drupal sites.
  Its checks (tagging, title, language, alternate text for figures) inform the approach taken by
  this project.  We do not duplicate the module but draw on the same underlying standards
  (WCAG 2.x / PDF/UA) to complement it.
- [asap_pdf – Code for America](https://github.com/codeforamerica/asap_pdf)
  — a Rails + Python application for navigating large-scale PDF accessibility audits.  It uses
  NLP/ML to classify documents by category (agendas, reports, policies, forms, etc.) and
  LLM-powered tools to summarise documents and suggest remediation priorities.  This project
  draws on asap_pdf's document-category taxonomy — the same labels are used by the rule-based
  `DocCategory` classifier added here — but does not require the Rails application, a trained
  ML model, or LLM API keys.  For organisations that need ML-based classification, dashboard
  workflows, and LLM summaries, asap_pdf is the recommended complementary tool.

---

## Frequently asked questions

**How does this tool compare to commercial PDF accessibility checkers such as
Clarity by CommonLook?**

This project is a free, open-source proof-of-concept built on
[simplA11yPDFCrawler](https://github.com/accessibility-luxembourg/simplA11yPDFCrawler)
(MIT) and [veraPDF](https://verapdf.org/).  It is not intended to replace
commercial tools that offer deeper validation, remediation workflows, or
dedicated support.  Commercial tools typically cover a wider range of checks,
integrate with document-authoring workflows, and carry vendor support
agreements.  This tool is best suited for a quick, no-cost, first-pass audit
across many PDFs at once.

**How accurate is the tool at detecting PDF accessibility problems?**

The automated checks cover a specific subset of machine-detectable criteria
(tagging, language, title, bookmarks, image alt text, encryption — see
*What it does* above).  They can surface common structural issues quickly and
at scale, but they cannot replace a manual review.  Automated tools cannot
evaluate reading order, meaningful link text, appropriate heading levels, table
header associations, or the accessibility of form fields, among other criteria.
A passing result means the document meets this basic set of machine-testable
criteria — it does not certify full accessibility.  Running
[veraPDF](https://verapdf.org/) separately provides a more rigorous conformance
check against PDF/A and PDF/UA standards.

**Can the tool scan multiple domains?**

Not in its current form — each scan request targets a single domain.  The
architecture (GitHub Actions + YAML manifest) could be extended to support
multi-domain batching, and submitting multiple separate `SCAN:` issues is the
simplest workaround today.  This project is not set up to replace commercial
providers, but wider-scale scanning is a potential future direction.

**Can WCAG or Section 508 conformance levels be configured?**

Not yet.  The checks are mapped to specific WCAG 2.x success criteria (see the
table in *What it does*), but there is no option to restrict or expand checks
by conformance level.  The tool exposes what the underlying open-source
checkers provide; targeted conformance-level filtering is a potential future
enhancement.

**Does the crawler follow robots.txt?**

Yes.  Pages and PDFs that a site's `robots.txt` does not allow are not opened,
and the scan's comment says how many links were left out.  This applies to every
host the PDFs are on, and to PDFs found through a sitemap or a search engine.
If a `robots.txt` file cannot be read during the crawl, the site is crawled as
usual.  `Crawl-delay` is not read; the crawler waits about one second between
requests.

If you run a site, you can address the crawler by name.  For example, to let it
check files that other crawlers may not open:

```
User-agent: pdf-crawler
Allow: /
```

Early versions of the crawler did not check `robots.txt`, so a new scan may find
fewer PDFs than an older scan of the same site.  Results from older scans stay
in the reports.

**Why are some PDFs on a site not found?**

The site's `robots.txt` may not allow the crawler to open them (see above).

The crawler visits pages only on the target domain and its subdomains.  It
downloads PDFs those pages link to on other domains, but it does not explore the
other domains, so PDFs linked only from there are missed.  A scan can also stop
early at its page or time limit.

---

## Quick start

### 1 – Submit a crawl via the web form

Open the [PDF Crawler form](https://mgifford.github.io/pdf-crawler/#quick-start),
enter a URL, and click **Submit Crawl Request**.  You will be taken to GitHub
with the issue title pre-filled as `SCAN: https://…` — just click
*Submit new issue* to start the crawl.

The `SCAN:` prefix triggers the *Crawl Site for PDFs* workflow automatically.
The workflow will post a comment when the crawl starts and a status comment
with the current report links after each analysis pass.

> **Note:** Issues are processed when **opened** or **reopened**.  Editing the
> issue body will not re-trigger a scan, so there is no risk of accidental
> recurring scans.  The legacy `PDF-CRAWL:` prefix is still accepted for
> backward compatibility.

#### Restarting a failed scan

If a crawl fails (the issue is labelled `scan-failed`), you can restart it by
**closing and then reopening** the issue.  The crawler will pick up the
`reopened` event and start a fresh crawl.

#### Abandoned scans

Occasionally the analysis step does not start after a successful crawl.  This
can happen when many issues are opened at the same time and GitHub's
`workflow_run` event queue becomes saturated.  The scan then appears stuck with
a `scan-in-progress` label indefinitely.

The **4 – Rescue Abandoned Scans** workflow can be triggered manually via
**Actions → 4 – Rescue Abandoned Scans → Run workflow**.  Its scheduled trigger
is currently disabled, and **dry-run is the default**: a normal manual run only
reports what it would change.  Writes require explicitly setting `dry_run` to
`false`.  The workflow only considers open `SCAN:` / `PDF-CRAWL:` issues and
leaves ordinary development issues alone.

The rescue check reads the actual queued and in-progress Actions runs.  If any
scan worker is active, it defers staleness decisions instead of racing it.  It
also considers `scan-partial`, `scan-publication-pending`, and `scan-queued`
requests, not only `scan-in-progress`.  With `dry_run: false` it can mark a
stale in-progress runner as `scan-failed`, and posts one non-closing reminder
for a stranded partial/publication/queued request.  It never launches scans or
closes issues.  Per-scan leases and durable attempt state remain Phase 1 work.

#### Partial scans (`scan-partial`)

After an initial crawl, the analyser processes up to 200 PDFs per run.  The
crawl freezes the pending work list for the requested engine, and every
automatic continuation restores the **original crawl run's** metadata and PDF
artifact.  The original crawl run ID is carried with the continuation, so a
clean runner sees the same inputs.  Up to **5** automatic continuation passes
are dispatched.

The status is calculated from that frozen work list, the selected engine, and
the matching report — not from the cumulative site report totals.  A worker
batch limit is not completion: if PDFs remain pending or have analysis errors,
the issue keeps the `scan-partial` label and stays open.  It becomes
`scan-complete` and is closed only after every work item is analysed and the
matching report has been published successfully.

Non-PDF files, files over the analysis size limit, files that cannot be read
(damaged, password protected or not really PDFs), missing files that robots.txt
does not allow the crawler to download again, and records whose content
changed after the frozen work inventory was captured are recorded as terminal
exclusions with a machine-readable error kind.  They are not presented as
accessibility failures and are not retried automatically; review them manually
or start a fresh request with different limits.

Crawl artifacts are retained for **24 hours**.  They are reused by automatic
continuations, not kept indefinitely.  If the artifact has expired, pending
inputs stay pending: they are not turned into accessibility findings or
analysis errors.  After the automatic continuation budget is used, submit a
fresh scan request (or get a maintainer to recover it) rather than repeatedly
closing and reopening the issue.

#### Publication pending (`scan-publication-pending`)

If a report was generated but its commit or push did not finish, the scan is
labelled `scan-publication-pending` and stays open.  The generated reports are
kept in the analysis run's `accessibility-report` artifact for 7 days.

To retry without reanalysis, open **Actions → 2 – Analyse PDFs for
Accessibility → Run workflow** and enter the failed analysis run's ID in
`publication_retry_run_id`.  That job downloads the saved report artifact,
merges this scan's engine results into the latest manifest without dropping
another worker's entries or resetting another scan's state, regenerates the report pages, and retries
publication.  It refuses artifacts that are not in the
`publication_pending` state.

If the artifact is gone, or the saved state is not publication-pending, start a
fresh scan request.  A failed retry keeps the issue open and publication-pending.

#### Durable scan state

Each crawl generation also writes a compact committed state record under
[`reports/scan-state/`](reports/scan-state/README.md).  It records the stable
scan ID, validated request and profile, frozen PDF inventory, per-document
progress, attempt, lease/fencing revision, publication identity, and checkpoint
ledger.  The global manifest remains the document/result cache; the state file
is the queue of record.

State writes are atomic and retain the previous valid revision.  A trailing
corrupt checkpoint line is ignored and can be repaired with
`python scripts/scan_state.py repair`; a corrupt non-tail line fails closed.
Operators can inspect state with:

```bash
python scripts/scan_state.py list
python scripts/scan_state.py plan --scan-id issue-309-crawl-1234567
```

The request/work scope can be reconstructed from durable state if the original
metadata artifact is unavailable.  PDF bytes still need a bounded worker
input; the state file never commits PDF binaries and missing inputs remain
explicit rather than becoming results.

Before analysis, the worker attempts a targeted refetch of missing pending
URLs from the frozen inventory.  It is sequential, bounded by the batch limit,
checks robots.txt, enforces timeout and 200 MB size limits, rejects HTML error
pages, and verifies the original content hashes.  Changed bytes are recorded as
an explicit content observation and are not substituted into an old result; a
fresh crawl is needed.  A PDF that robots.txt does not allow is recorded as not
checked and is not tried again in that scan.

Compatible results can be reused across URLs/sites when the content hash and
the checker profile match.  The profile fingerprint covers engine (original /
BLOOM), veraPDF, and a hash of the rule source.  SHA-256 is preferred; an
MD5-only legacy item is explicitly labelled.  Legacy analyses without a
profile fingerprint remain readable but are not treated as reusable cache hits.
New analysis records include the profile fingerprint.

The **6 – Dispatch Actionable Scans** workflow runs as a six-hour fallback.
It reads durable state and actual active Actions runs, skips closed, cancelled,
leased, already-active, and no-work requests, and dispatches at most one
eligible attempt per run.  Normal completion-driven continuation remains the
primary path.  Manual dispatch is a dry run by default.

The offline cancellation recovery experiment is reproducible with:

```bash
python scripts/scan_state_experiment.py
```

It simulates a cancelled worker after a durable partial checkpoint, an early
takeover being rejected, lease-expiry takeover by another worker, the old
worker being fenced, the remaining batch being selected, and completion with
no duplicate successful evaluation.

#### Historical reconciliation

`uv run python scripts/reconcile_scans.py --use-gh-auth` builds a read-only
Markdown/JSON inventory of open one-time scan requests from issue comments,
archived reports, workflow runs/artifacts, the manifest snapshot, and durable
state where present. It is dry-run only and has no write/apply mode. See
[`reports/reconciliation/README.md`](reports/reconciliation/README.md).

`uv run python scripts/compare_scan_history.py --before old.json --after new.json ...`
compares two saved reports and keeps discovery, content and comparable
accessibility outcomes separate. See
[`reports/comparison/README.md`](reports/comparison/README.md) for the offline
#305/#309 pilot and its explicit compatibility limits.

#### Retention

The issue queue is the long-term record of scan outcomes. Downloaded PDF
inputs, archived per-scan HTML/JSON copies, and recovery artifacts are
temporary. Crawl inputs expire after one day and the analysis report artifact
expires after seven days. Run the dry-run-first archive pruner to remove
per-scan archive paths older than seven days:

```bash
uv run python scripts/prune_scan_data.py
uv run python scripts/prune_scan_data.py --apply
```

The pruner never modifies the manifest, current reports, issues, workflows,
or Git history. The current report and index remain generated views; only
expired dated archive paths and their index entries are removed. GitHub
Pages artifacts use the action's one-day default retention.

#### Issue lifecycle

Each logical scan keeps one bot-owned status comment with a stable scan-ID
marker.  It is updated in place on retry and summarizes request-scoped
coverage, exclusions, next action, and exact report links; the full PDF table
remains in the downloadable report instead of being appended to every batch.

| Lifecycle outcome | Label | Issue state | Next action |
|-------|-------|-------|-------|
| queued / in progress | `scan-queued`, `scan-in-progress` | open | wait for the active worker |
| retry scheduled | `scan-partial` | open | automatic continuation with the original crawl inputs |
| incomplete | `scan-partial` | open | review the remaining counts; check PDFs that failed twice manually, or submit a fresh request |
| publication pending | `scan-publication-pending` | open | retry publication from the saved report artifact |
| failed | `scan-failed` | open | follow the cause in the status comment (blocked, not allowed by robots.txt, not found, temporary error or no connection); failed scans are not retried automatically |
| cancelled | `scan-cancelled` | open | start a fresh scan when ready |
| complete | `scan-complete` | closed (`state_reason: completed`) | none |

Only `complete` closes automatically, with `state_reason: completed`.  This phase
never uses `not_planned` automatically: incomplete, failed, cancelled, and
publication-pending requests remain open with the next action shown in their
status comment.  Manual closure is preserved and is never reopened by an old
worker.  Automation owns only the `scan-*` state labels above; it preserves
unrelated labels and all human comments.

### 2 – Submit a crawl manually

[Open a new issue](https://github.com/mgifford/pdf-crawler/issues/new)
and set the title to:

```
SCAN: https://example.com
```

### 3 – Trigger manually

Go to **Actions → 1 – Crawl Site for PDFs → Run workflow** and enter the URL
you want to crawl.

Once the crawl finishes, the *2 – Analyse PDFs for Accessibility* workflow
starts automatically.  A manual analysis dispatch must supply the original
`crawl_run_id`; the validated metadata artifact is authoritative for the site,
limits, engine, veraPDF setting, and language.  A manual dispatch without that
artifact fails closed instead of analysing an empty or mismatched scope.

---

## Limiting crawl scope

Large sites or sites that serve large PDFs can cause the crawl job to time out
(the hard limit is **75 minutes**).  Use the options below to keep jobs within
that budget.

### Setting a page cap via the issue body

Add a `Number:` line to the body of your `SCAN:` issue to cap the maximum
number of pages (URLs) the spider will visit:

```
SCAN: https://example.com

Number: 200
```

The default is **2,500 pages**.  For sites that are large or slow, start with
a lower value such as 200–500 and increase it on subsequent scans once you have
a feel for the site's size.

> **Tip:** The web form on the [PDF Crawler page](https://mgifford.github.io/pdf-crawler/#quick-start)
> has a *Max pages* field that inserts the `Number:` line for you.

### Setting a page cap via workflow dispatch

When triggering the workflow manually (**Actions → 1 – Crawl Site for PDFs →
Run workflow**) you can set:

| Input | Default | Description |
|-------|---------|-------------|
| `max_pages` | `2500` | Maximum number of URLs/pages to visit |
| `timeout` | `3600` | Maximum crawl time in seconds (1 hour) |

### What happens when a crawl times out

If the job is cancelled because it exceeded the 75-minute limit:

1. The workflow automatically **halves the page cap** (minimum: 100 pages) and
   writes the new `Number:` value back into the issue body.
2. A comment is posted on the issue explaining what happened and showing the
   new cap.
3. **Close and reopen** the issue to retry the crawl with the smaller batch.

Repeat this process until the crawl completes within the time limit.

### Tips for large or slow sites

* **Start small** – use `Number: 100` for an initial probe, then increase.
* **Check the workflow logs** – the *Run PDF crawler* step shows how many pages
  were visited and how many PDFs were found before the timeout.
* **Large PDFs slow analysis** – even a crawl of 50 pages can time out during
  the *Analyse PDFs* step if the individual files are very large.  The
  `scan-failed` label signals an analysis failure; reopen the issue to retry.
* **Missing inputs** – If the workflow logs show `File not found`, those
  pending records were not in the restored artifact.  They remain pending, do
  not count against the 200-PDF-per-pass limit, and are not recorded as
  analysis errors.  Crawl artifacts are retained for 24 hours.  After that,
  start a fresh scan request rather than retrying an expired artifact.
* **Several sites** – open scan issues one at a time, and wait for each scan to
  finish before starting the next.

---

## Workflows

| Workflow | File | Trigger |
|----------|------|---------|
| Crawl Site for PDFs | `.github/workflows/crawl.yml` | Manual dispatch or issue opened/reopened with `SCAN:` title (legacy: `PDF-CRAWL:`) |
| Analyse PDFs for Accessibility | `.github/workflows/analyse.yml` | After a recognised scan crawl succeeds, or manual dispatch with the original `crawl_run_id` |
| Rescue Abandoned Scans | `.github/workflows/rescue_abandoned_scans.yml` | Manual dispatch (dry-run by default; scheduled trigger currently disabled) |
| Dispatch Actionable Scans | `.github/workflows/dispatch_actionable_scans.yml` | Every 6 hours, or manual dispatch (dry-run by default) |

---

### Keeping untrusted content away from write access

Pages and PDFs come from arbitrary websites, so a harmful one could try to
exploit the software that reads it.  The crawl and analysis workflows use
separate jobs to limit the damage.

In `crawl.yml`:

- **`crawl`** visits the site and downloads the files.  It can read the
  repository but cannot change the code, issues or workflows.
- **`publish`** never crawls the site.  It checks the downloaded files, then
  updates the manifest and the issue.

In `analyse.yml`:

- **`analyse`** opens the PDFs.  It can read the repository but cannot change
  the code, issues or workflows.
- **`publish`** never opens a PDF.  It checks the results against the original
  scan request and frozen work list, then updates the reports and the issue.

`scripts/crawl_handoff.py` and `scripts/analysis_handoff.py` check the results
passed between the jobs.

---

## Output files

| File | Description |
|------|-------------|
| `reports/manifest.yaml` | YAML tracking file – one entry per PDF |
| `reports/report.md` | Human-readable Markdown report |
| `reports/report.json` | Machine-readable JSON report |
| `reports/report_structured.json` | Structured JSON report with per-rule categories and compatibility mode |

See [`reports/README.md`](reports/README.md) for the full manifest schema.

---

## Local development

```bash
# Clone the repo
git clone https://github.com/mgifford/pdf-crawler.git
cd pdf-crawler

# Install uv (recommended: standalone installer)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Create/update virtual environment from lockfile
uv sync --frozen --dev

# Install dependencies
# (Legacy fallback)
# pip install -r requirements.txt

# Crawl a site (runs for up to 1 hour by default)
uv run python scripts/crawl.py --url https://example.com

# Analyse the downloaded PDFs
uv run python scripts/pdf_analyser.py

# Generate reports
uv run python scripts/generate_report.py

# Validate a single PDF (structured JSON output by default)
uv run python scripts/validate_pdf.py path/to/file.pdf

# Validate a single PDF (raw analyser output)
uv run python scripts/validate_pdf.py path/to/file.pdf --mode raw

# Analyse PDFs you downloaded yourself, without a crawl or manifest
# (files.json: [{"path": "a.pdf", "url": "https://example.com/a.pdf"}])
uv run python scripts/analyse_files.py --input files.json --output results.json
```

---

## Behavior-driven development (BDD)

Behavior expectations are documented in:

- `FEATURES.md` (user stories, acceptance criteria, governance, traceability)
- `features/` (canonical Gherkin scenarios)

### BDD command set

```bash
# Install BDD dependencies
npm install

# Run UI smoke behavior checks (for PR-level confidence)
npm run bdd:ui:smoke

# Run full UI behavior checks
npm run bdd:ui:all

# Ensure non-UI Gherkin specs remain parseable
npm run bdd:spec:lint

# Run full domain regression suite
uv run python -m pytest tests/ -v
```

Sustainability alignment:
- PR checks run smoke-tagged UI scenarios only (`@ui @smoke`).
- Full matrix runs on schedule/manual and relevant-path main-branch updates.
- Existing pytest coverage remains the source of executable domain behavior.

---

## Architecture

```
pdf-crawler/
├── .github/
│   └── workflows/
│       ├── crawl.yml          # Step 1: crawl a site for PDFs
│       └── analyse.yml        # Step 2: analyse PDFs for accessibility
├── docs/
│   └── index.html             # GitHub Pages submission form
├── scripts/
│   ├── pdf_spider.py          # Scrapy spider (downloads PDF files)
│   ├── crawl.py               # Crawl wrapper + manifest update
│   ├── manifest.py            # YAML manifest management (MD5 dedup)
│   ├── pdf_analyser.py        # Accessibility checks (pikepdf-based)
│   ├── generate_report.py     # Markdown + JSON report generator
│   ├── validate_pdf.py        # Single-PDF validator (raw/structured JSON)
│   └── analyse_files.py       # Analyse given files, no crawl or manifest (JSON)
├── reports/
│   ├── README.md              # Manifest schema docs
│   ├── manifest.yaml          # ← committed; grows over time
│   ├── report.md              # ← committed; regenerated each run
│   ├── report.json            # ← committed; regenerated each run
│   └── report_structured.json # ← committed; regenerated each run
├── pyproject.toml             # Python project metadata and dependency groups
├── uv.lock                    # Locked Python dependencies for reproducible installs
├── requirements.txt           # Compatibility export of Python dependencies
└── README.md
```

---

## Lessons learned

See [docs/lessons.md](docs/lessons.md) for practical lessons from the scan
lifecycle, durable-state, reconciliation and reporting work.

---

## AI Disclosure

This section documents all AI tools used in this project.  Transparency about
AI involvement is a core commitment — see [SUSTAINABILITY.md](./SUSTAINABILITY.md)
for the full AI usage policy.

### Building the project

The following LLMs were used during development and are the only AI tools known
to have been applied to this repository:

| LLM / tool | Provider | Used for |
|------------|----------|----------|
| GitHub Copilot (GPT-4-class) | GitHub / OpenAI | Code suggestions, CI workflow improvements, PR support |
| GPT-4-class models via Copilot Chat | GitHub / OpenAI | Content drafting, structural editing, documentation |
| Claude (Anthropic) | Anthropic via GitHub Copilot Coding Agent | Automated issue resolution and code changes via the GitHub Copilot coding agent |
| Claude Code | Anthropic | Diagnosing and fixing report bugs, and separating crawling and PDF analysis from publishing in the workflows, keeping publication retries from undoing other scans, reducing the time each scan needs, removing the unused scan queue workflow, letting scans that finish together all publish, adding home page metadata and icons, fixing false timeouts and repeated retries, replacing the monthly accessibility scan with a pull request check, reporting unreadable files as not checked, not retrying files blocked by robots.txt, making the crawler follow robots.txt, and recording lessons learned, with tests, reviewed in pull requests |
| DeepSeek Harness (deepseek-flash) | DeepSeek | Phase 0–3 lifecycle, recovery, reporting, tests and documentation |
| OpenAI Codex (GPT-6 and GPT-6.1 Sol) | OpenAI | Investigating, fixing and testing dispatch after a worker lease expires |

Each use involved human review and editing before the output was merged.

### Runtime AI usage

**No AI runs automatically at runtime.**  When a crawl or analysis job executes,
all processing is performed by deterministic Python scripts
(`pdf_spider.py`, `pdf_analyser.py`, `generate_report.py`).  No LLM is called
during a scan.

### Browser-based AI

**No browser-based AI is enabled.**  The `docs/index.html` submission form is
a static HTML page with no runtime AI features.  Browser built-in AI APIs (if
supported by the visitor's browser) are not activated by this page.  Any future
use of browser AI would require explicit user opt-in per the AI usage policy in
[SUSTAINABILITY.md](./SUSTAINABILITY.md).

---

## Credits

- Accessibility checks are based on
  [simplA11yPDFCrawler](https://github.com/accessibility-luxembourg/simplA11yPDFCrawler)
  by [SIP Luxembourg](https://sip.gouvernement.lu/en.html) (MIT licence).
- Architecture inspired by [mgifford/open-scans](https://github.com/mgifford/open-scans).

---

## Licence

Building on simplA11yPDFCrawler, this is released under the MIT.
