# Coverage-aware scan comparison

`scripts/compare_scan_history.py` compares two saved report JSON files without
crawling, publishing, mutating a manifest, or opening a workflow run.

```bash
uv run python scripts/compare_scan_history.py \
  --before old/report.json --after new/report.json \
  --before-label "#305 snapshot" --after-label "#309 final" \
  --output-json reports/comparison/phase3-305-vs-309.json \
  --output-md reports/comparison/phase3-305-vs-309.md
```

The comparison keeps three questions independent:

- **Discovery:** observed, newly observed, no longer observed, and common URLs.
  Presence or absence is not proof of publication or deletion. `observed again`
  is explicitly not assessable from two snapshots.
- **Content:** for shared canonical URLs, compare SHA-256 when both sides have
  it; fall back to explicitly labelled legacy MD5 only when both sides have
  MD5. Missing identities are `unknown`.
- **Accessibility:** outcome transitions are counted only for shared URLs with
  unchanged content, the same engine, both records analysed, and equal known
  checker profile fingerprints. A completed finding replacing an error is
  `newly verified findings`, not a regression. Otherwise the reason is listed
  (`content_not_same`, `profile_unknown`, `profile_mismatch`,
  `engine_mismatch`).

`reports/comparison/phase3-305-vs-309.{json,md}` is the offline pilot on the
saved #305 and final #309 reports. It observes 35 common URLs, 172 newly
observed URLs, 34 unchanged contents, one changed content, and **zero
comparable accessibility pairs** because both historical report snapshots lack
checker profile fingerprints. The accessibility result is therefore reported
as unavailable, not as an accessibility trend.

`compare_scan_history.py` reads only report JSON. It is a candidate public
schema for the pdf-ledger discussion in #308: adopters can change the key
names with their own adapter, with no storage duplication or runtime service.
No change to #308 is implied or made by this helper.
