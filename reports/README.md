# reports

This directory stores the outputs produced by the crawl and analysis workflows.

The issue queue is the long-term record of outcomes and execution errors.
Downloaded PDF inputs and per-scan archived report copies are temporary:
crawl inputs are retained for one day and analysis recovery artifacts for
seven days.  `scripts/prune_scan_data.py` removes dated archive paths and
their `docs/reports/index.json` entries after the seven-day window.  It leaves
the manifest and current reports untouched and defaults to a dry run.

| File | Description |
|------|-------------|
| `manifest.yaml` | YAML tracking file – one entry per discovered PDF with URL, hashes, crawl timestamp, and engine-specific accessibility results |
| `report.md` | Human-readable Markdown report generated from the manifest |
| `report.json` | Machine-readable JSON report |
| `report_structured.json` | Structured JSON report with rule categories (`Summary`, `Detailed Report`, `PDF Metadata`) for each analysed file |

## manifest.yaml schema

```yaml
- url: https://example.com/document.pdf
  md5: d41d8cd98f00b204e9800998ecf8427e
  file_hash: 8f434346648f6b96df89dda901c5176b10a6d83961db1f4c3d410a8f1f6677f2
  filename: document.pdf
  site: example.com
  crawled_at: "2024-01-15T10:30:00+00:00"
  status: analysed          # pending | analysed | error
```

**Status values:**

| Value | Meaning |
|-------|---------|
| `pending` | Discovered but not yet analysed.  If the downloaded PDF file is no longer available, the entry stays `pending`; it is a missing input, not an analysis failure.  The workflow leaves it pending and reports an incomplete scan.  Crawl artifacts are retained for 24 hours and restored for automatic continuations. |
| `analysed` | Successfully analysed; results are stored in `report`. |
| `error` | Analysis was attempted but failed; details are in `errors`. |

```yaml
  link_text: "Annual Report 2023"   # optional – anchor text of the link that pointed to this PDF
  report:
    Accessible: false
    TotallyInaccessible: true
    BrokenFile: false
    TaggedTest: Fail
    EmptyTextTest: Fail
    ProtectedTest: Pass
    TitleTest: Fail
    LanguageTest: Fail
    BookmarksTest: Pass
    Exempt: false
    Date: "2017-03-01 00:00:00+00:00"
    hasTitle: false
    hasDisplayDocTitle: null
    hasLang: false
    InvalidLang: null
    Form: null
    xfa: null
    hasBookmarks: true
    hasXmp: true
    PDFVersion: "1.4"
    Creator: "Microsoft Word"
    Producer: "Adobe PDF Library"
    Pages: 5
    DocCategory: Report     # optional – inferred document category (see below)
  errors:
    - "title, lang, tagged, "
  analyses:
    original:
      status: analysed
      analysed_at: "2024-01-15T10:40:00+00:00"
      report: { ... }
      errors: []
    bloom:
      status: pending
      analysed_at: null
      report: null
      errors: []
```

### `link_text` field

The `link_text` field records the visible text of the HTML anchor tag (`<a>`) that
linked to the PDF, captured by the spider during crawling.  It is omitted when no
anchor text was found (e.g. an image-only link, or when the PDF was detected via
`Content-Type` rather than a `.pdf` file extension).

This field is used by the analyser when classifying the document category (see
`DocCategory` below), and may be useful for manual audit prioritisation.

### `DocCategory` field

The `DocCategory` field is an optional report key that records a rule-based
document category inferred from the PDF's URL path, filename, and anchor-link
text.  It is omitted when no category can be determined.

The classifier uses the same category labels as Code for America's
[asap_pdf](https://github.com/codeforamerica/asap_pdf) project, with two
additions that are common in government document audits:

| Category | Description |
|----------|-------------|
| `Agenda` | Meeting agenda |
| `Minutes` | Meeting minutes *(additional)* |
| `Budget` | Budget or financial document *(additional)* |
| `Policy` | Policy, procedure, guideline, ordinance, resolution, or by-law |
| `Procurement` | RFP, RFI, RFQ, bid, tender, contract, or vendor proposal |
| `Form` | Application form, registration, or enrolment document |
| `Job` | Job posting, vacancy, or recruitment document |
| `Notice` | Public notice, notification, advisory, or bulletin |
| `Press` | Press release or media release |
| `Slides` | Presentation or slide deck |
| `Brochure` | Brochure, pamphlet, leaflet, or fact sheet |
| `Report` | Report, assessment, audit, review, study, or analysis |

The category is determined by keyword matching and is a best-effort
classification — it should be treated as a hint rather than a definitive label.
For ML-powered classification, see
[asap_pdf](https://github.com/codeforamerica/asap_pdf).

### Hashes and engine-specific analyses

- `md5` is retained for backward compatibility and lightweight change detection.
- `file_hash` stores a SHA-256 digest to uniquely identify file content across runs.
- `analyses` stores per-engine state (`original`, `bloom`, etc.).

This allows the same unchanged PDF to be skipped for an engine that has already
analysed it, while still allowing analysis by another engine for comparison.

Legacy entries without an `analyses` map keep their top-level result for the
`original` engine.  A missing engine result is reported as pending and never
borrows another engine's report.  Entries that have an `analyses` map are read
only from the requested engine's entry.

### Scan identity in JSON and archive metadata

Reports generated for a GitHub issue use a stable scan ID such as
`issue-309-crawl-123456`.  The ID combines the issue number with the original
crawl run and is reused by every automatic continuation of that crawl.

When `generate_report.py` receives `--scan-id`, `report.json` and each archived
JSON report include:

```json
"scan": {
  "id": "issue-309-crawl-123456",
  "engine": "bloom",
  "site": "example.com"
}
```

The same `scan_id` is added to the matching `docs/reports/index.json` entry.
These fields are additive: existing report consumers and legacy direct links
remain unchanged.  Older reports without these fields have unknown scan
provenance and are not migrated automatically.

### Coverage metadata (schema version 2)

When `generate_report.py` is given `--state-file`, the JSON reports and the
archive index add `schema_version: 2` and a request-scoped `coverage` object
derived from durable scan state.  Existing keys are retained, and legacy
reports without `schema_version` or `coverage` are treated as unknown rather
than given fabricated counts.

The `coverage.coverage` block separates:

- `unique_pdf_urls`, `unique_content_identities`, and
  `content_identity_unknown`;
- `planned_evaluations`, `completed_evaluations`, `reused_evaluations`,
  `pending_evaluations`, `retryable_errors`, `terminal_errors`, and
  `excluded_evaluations`;
- `evaluated`, `not_evaluated`, and `coverage_ratio`.

`outcomes` reports `no_automated_issues_detected`,
`automated_issues_detected`, and `evaluated_without_readable_report`.
`errors_by_kind`, the engine/profile fingerprint, discovery page count, and
publication state are included separately.  These are automated-check
counts, not WCAG or PDF/UA conformance claims.

The issue status comment uses the same model and the stable
`<!-- pdf-crawler-scan-status: <scan_id> -->` marker.  It is updated in
place across retries rather than appending another full PDF table.  Full
detail remains in the downloadable reports.

When coverage metadata is present, the report HTML embeds it and renders a
captioned “Request-scoped coverage” table in English or French.  It labels
automated results as “no automated issues detected” rather than as a
conformance claim.  Legacy reports without coverage simply omit this section.
The reports history table likewise adds a sortable Coverage column only when
at least one indexed report carries the new coverage metadata.

When generated with `--state-file`, `report.csv` appends the optional
`report_schema_version`, `scan_id`, `engine`, `coverage_completed`, and
`coverage_planned` columns; existing columns keep their order.  The canonical
manifest schema is unchanged.  `report_manifest.json` is a publication
integrity sidecar with the report ID and the path, size, and SHA-256 of every
reported file.  The lifecycle classification verifies that manifest before
treating a report as valid.
