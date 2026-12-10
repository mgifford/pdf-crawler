# Contributing to PDF Crawler

Thank you for your interest in contributing to [PDF Crawler](https://mgifford.github.io/pdf-crawler/).

This project provides a free, open source tool for discovering PDF documents and identifying common accessibility barriers at scale. Our goal is to make document accessibility assessment more accessible, affordable and sustainable.

## Everyone is welcome

We welcome contributors of all backgrounds, abilities and levels of experience. We particularly encourage participation from people with disabilities and recognize lived experience as valuable expertise.

You do not need programming skills or formal accessibility qualifications to contribute.

Contributions can include:

- Reporting accessibility barriers in PDF documents, reports or the scanning interface.
- Testing documents with assistive technologies.
- Identifying false positives, false negatives and limitations in automated checks.
- Providing representative PDF test fixtures.
- Improving documentation, translations and remediation guidance.
- Developing accessibility checks, crawling capabilities and reporting features.
- Improving performance, sustainability and interoperability.
- Identifying opportunities for collaboration with other open source projects.

If you encounter barriers to contributing, contact the maintainers to discuss alternative ways to participate. You do not need to disclose a disability.

## Development environment

PDF Crawler uses Python 3.10 or later, Scrapy, pikepdf, pdfminer.six, YAML, JSON and static web technologies. GitHub Actions provides the automated scanning infrastructure.

Install Git and [uv](https://docs.astral.sh/uv/getting-started/installation/) before starting.

Fork the repository and clone your fork:

```bash
git clone https://github.com/YOUR-USERNAME/pdf-crawler.git
cd pdf-crawler
git switch -c your-improvement
uv sync --frozen --dev
```

Run the Python test suite:

```bash
uv run python -m pytest tests/ -v
```

For browser-based testing, install Node.js and the JavaScript development dependencies:

```bash
npm install
npx playwright install
```

Review the following documents before making substantial changes:

- [README.md](README.md)
- [AGENTS.md](AGENTS.md)
- [ACCESSIBILITY.md](ACCESSIBILITY.md)
- [SUSTAINABILITY.md](SUSTAINABILITY.md)
- [FEATURES.md](FEATURES.md)

Documentation and issue contributions do not require a local development environment.

## Repository structure

| Directory or file | Purpose |
| --- | --- |
| `scripts/` | Crawling, PDF analysis, manifest management and reporting |
| `tests/` | Python regression tests |
| `features/` | Behavior-driven development scenarios |
| `docs/` | GitHub Pages interface and published content |
| `reports/` | Scan manifests and generated reports |
| `.github/workflows/` | Automated crawling, analysis and publication |
| `pyproject.toml` | Python project configuration and dependencies |
| `uv.lock` | Reproducible Python dependency versions |
| `package.json` | Browser-based testing dependencies |
| `FEATURES.md` | User stories, acceptance criteria and traceability |

Modify canonical source files rather than manually patching generated reports.

## Running the tools locally

Use a small, authorized test website or local fixture when developing crawler functionality.

```bash
uv run python scripts/crawl.py --url https://example.com --max-pages 20
uv run python scripts/pdf_analyser.py
uv run python scripts/generate_report.py
```

Validate an individual PDF without crawling a website:

```bash
uv run python scripts/validate_pdf.py path/to/file.pdf
```

Preview the web interface:

```bash
uv run python -m http.server 8000 --directory docs
```

Open `http://localhost:8000/` in your browser.

Avoid unnecessary large-scale crawls during development.

## Coding and documentation standards

- Follow existing repository conventions and the [Google style guides](https://google.github.io/styleguide/).
- Write clear, maintainable Python with descriptive names.
- Use valid Markdown, YAML, JSON and semantic HTML.
- Prefer simple, deterministic solutions over unnecessary complexity.
- Handle malformed, encrypted, oversized and inaccessible documents gracefully.
- Preserve backward compatibility with existing manifests and structured reports.
- Maintain stable interfaces for downstream projects, including `analyse_files.py`.
- Avoid unnecessary dependencies and duplicated functionality.
- Document non-obvious implementation decisions and limitations.

Manage Python dependencies through `pyproject.toml` and `uv.lock`. Keep the compatibility requirements file synchronized:

```bash
uv export --format requirements.txt --no-hashes -o requirements.txt
```

## Accessibility requirements

Follow the project's [ACCESSIBILITY.md](ACCESSIBILITY.md).

For the web interface and published reports:

- Target [WCAG 2.2](https://www.w3.org/TR/WCAG22/) Level AA.
- Pursue applicable AAA improvements where practical.
- Support keyboard navigation, assistive technologies and user preferences.
- Use semantic HTML and accessible form controls.
- Provide accessible alternatives for charts and visualizations.
- Avoid relying exclusively on color to communicate results.
- Present actionable findings before secondary technical information.

For PDF accessibility checks:

- Reference the relevant WCAG success criterion, PDF/UA requirement or other applicable standard.
- Distinguish normative requirements from heuristics and recommended practices.
- Document what each check can and cannot determine.
- Distinguish passed, failed, untested and inconclusive results.
- Provide actionable remediation guidance where possible.
- Avoid unsupported claims of accessibility or standards conformance.

Passing automated checks does not establish that a PDF is accessible. Manual evaluation remains essential.

## Responsible crawling and sustainability

Follow the project's [SUSTAINABILITY.md](SUSTAINABILITY.md).

- Respect website access restrictions, robots.txt and reasonable request rates.
- Do not bypass authentication or access controls.
- Use bounded crawl limits, timeouts and retry mechanisms.
- Preserve deduplication and unchanged-document detection.
- Avoid downloading or processing documents unnecessarily.
- Do not retain downloaded PDFs beyond operational requirements.
- Prefer local fixtures and small test environments over repeated production scans.
- Avoid unnecessary GitHub Actions runs and unconditional CI jobs.
- Keep browser dependencies and published assets lightweight.

Every pull request must include a sustainability impact assessment: `improves`, `neutral` or `regresses`.

## Reporting bugs and requesting features

Use [GitHub Issues](https://github.com/mgifford/pdf-crawler/issues) to report problems, suggest improvements or ask questions.

Search existing issues before creating a new one.

Where possible, include:

- A clear description of the problem or proposed improvement.
- Who is affected and how.
- Expected and observed behavior.
- Steps to reproduce the problem.
- Relevant document URLs, scan reports or workflow logs.
- Browser, PDF reader and assistive technology details where applicable.
- Relevant standards or supporting evidence.

Do not prefix ordinary bug reports or feature requests with `SCAN:` or `PDF-CRAWL:`. These prefixes trigger automated scanning workflows.

Scan requests and results are public. Do not submit confidential documents, private URLs, credentials or personal information.

Incomplete reports are welcome. Technical expertise is not required to identify an accessibility barrier.

Report sensitive security or privacy concerns privately to the maintainers.

## Testing requirements

Run the full Python regression suite before submitting technical changes:

```bash
uv run python -m pytest tests/ -v
```

Run relevant behavior-driven development checks:

```bash
npm run bdd:ui:smoke
npm run bdd:spec:lint
```

For substantial interface changes, run the full browser behavior suite:

```bash
npm run bdd:ui:all
```

Follow the user stories and acceptance criteria in [FEATURES.md](FEATURES.md). Update relevant Gherkin scenarios when intended behavior changes.

### PDF analysis testing

New or modified accessibility checks should include representative test cases covering:

- Documents that pass the check.
- Documents that fail the check.
- Missing or malformed document structures.
- Unsupported or inconclusive conditions.
- False positives and false negatives.
- Relevant standards and expected results.

Use small, synthetic or appropriately licensed PDF fixtures. Never commit confidential documents or unnecessary large binary files.

### Crawler and workflow testing

Where applicable, verify:

- Domain restrictions and crawl limits.
- Duplicate and unchanged-document handling.
- Timeouts, retries and partial scans.
- Failed downloads and malformed responses.
- Manifest integrity and report generation.
- GitHub issue lifecycle and workflow behavior.
- Compatibility with downstream integrations.

Use controlled environments rather than repeatedly triggering production workflows.

### Manual accessibility testing

For changes affecting the user interface or reports, consider:

- Keyboard navigation and visible focus.
- Screen reader interaction.
- Form labels, instructions and error messages.
- Light mode, dark mode and forced colors.
- Browser zoom, reflow and reduced motion.
- Accessible presentation of scan findings.

Document what was tested, what passed and what remains unverified.

Do not delete or weaken existing tests simply to make a change pass.

## Responsible use of AI

AI-assisted contributions are welcome, but contributors remain responsible for their accuracy, originality and quality.

- Disclose AI assistance in pull requests.
- Review and understand generated code and documentation.
- Verify accessibility claims against authoritative sources and observable behavior.
- Never fabricate test results, evidence or references.
- Do not submit confidential documents to unauthorized AI services.
- Update the README's AI Disclosure section when introducing a new AI tool or model.
- Minimize unnecessary model calls and context consumption.

PDF Crawler currently performs deterministic analysis without runtime AI. Introducing runtime AI requires prior discussion, justification and compliance with the project's sustainability and privacy policies.

## Submitting a pull request

1. Discuss substantial changes in a GitHub issue before implementation.
2. Create a branch for your contribution.
3. Keep changes focused and avoid unrelated modifications.
4. Update relevant documentation, tests and behavior specifications.
5. Run appropriate automated and manual tests.
6. Submit a pull request explaining the change, rationale and known limitations.
7. Include accessibility and sustainability impact assessments.
8. Disclose AI assistance where applicable.
9. Link related issues and upstream work.
10. Respond to review feedback.

Small documentation corrections and straightforward fixes do not require a separate issue.

## Code review

Maintainers review contributions for:

- Accessibility and impact on people with disabilities.
- Technical correctness and standards alignment.
- Accuracy and limitations of PDF accessibility checks.
- Quality and reproducibility of testing evidence.
- Security, privacy and responsible crawling.
- Compatibility with existing reports and downstream integrations.
- Maintainability and sustainability.
- Opportunities for upstream collaboration.

All required tests must pass before technical changes are merged.

Reviewers may request clarification, additional evidence or revisions. Feedback should be constructive, specific and respectful.

## Community and communication

GitHub Issues and pull requests are the primary channels for project collaboration.

We expect contributors to:

- Respect different experiences, abilities and perspectives.
- Critique ideas and implementations rather than individuals.
- Use clear, inclusive and accessible communication.
- Respect people's time, privacy and participation needs.
- Welcome questions and acknowledge uncertainty.
- Credit contributors and upstream projects appropriately.
- Avoid harassment, discrimination and exclusion.

No individual should be expected to represent an entire disability community.

We encourage collaboration with related projects, including [simplA11yPDFCrawler](https://github.com/accessibility-luxembourg/simplA11yPDFCrawler), [veraPDF](https://verapdf.org/), [Open Scans](https://github.com/mgifford/open-scans) and other open source accessibility initiatives.

Where possible, contribute improvements upstream rather than duplicating existing functionality.

## Licensing and attribution

Contributions must be compatible with the project's [MIT license](LICENSE).

Respect third-party licenses, copyright and attribution requirements, including those applying to PDF test fixtures, source code and documentation.

## Acknowledgments

These contribution guidelines are inspired by [The Good Docs Project contribution template](https://gitlab.com/tgdp/templates/-/blob/main/CONTRIBUTING.md).

Suggestions for improving these guidelines and making participation more accessible are welcome.
