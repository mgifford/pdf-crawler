"""Behavioral tests for content+profile compatible cross-scan cache reuse."""

# pylint: disable=redefined-outer-name,unused-argument,unused-variable
# pylint: disable=unsubscriptable-object

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import reuse_cache  # noqa: E402
import scan_lifecycle as lifecycle  # noqa: E402
import scan_state  # noqa: E402


SITE = "example.test"
FILE_HASH = "a" * 64
MD5 = "b" * 32


def _request(**overrides: Any) -> Dict[str, Any]:
    raw = {
        "schema_version": 1,
        "crawl_run_id": "1001",
        "issue_number": 42,
        "crawl_url": "https://example.test/budget-2026.pdf",
        "site": SITE,
        "max_pages": 500,
        "max_pdfs": 200,
        "run_verapdf": False,
        "crawler_version": "original",
        "scan_language": "en",
        "notes": "",
    }
    raw.update(overrides)
    return lifecycle.validate_request(raw)


def _state(
    tmp_path: Path,
    request: Dict[str, Any],
    *,
    file_hash: str = FILE_HASH,
    md5: str = MD5,
) -> Dict[str, Any]:
    snapshot = {
        "schema_version": 1,
        "scan_id": lifecycle.scan_id_for_request(request),
        "request_fingerprint": lifecycle.request_fingerprint(request),
        "engine": request["crawler_version"],
        "site": request["site"],
        "generated_at": "2026-12-21T00:00:00+00:00",
        "discovery": {"pages_crawled": 2, "status": "pages_visited"},
        "items": [
            {
                "url": request["crawl_url"],
                "filename": request["crawl_url"].rsplit("/", 1)[-1],
                "file_hash": file_hash,
                "md5": md5,
                "crawled_at": "2026-12-21T00:00:00+00:00",
            }
        ],
    }
    return scan_state.create_scan_state(request, snapshot)


def _donor(request: Dict[str, Any], **overrides: Any) -> Dict[str, Any]:
    profile = scan_state.profile_for_request(request)
    analysis = {
        "status": "analysed",
        "report": {
            "Accessible": True,
            "TaggedTest": "Pass",
            "DocCategory": "Report",
            "Pages": 5,
        },
        "errors": [],
        "analysed_at": "2026-12-20T00:00:00+00:00",
        "profile_fingerprint": profile["fingerprint"],
    }
    analysis.update(overrides.pop("analysis", {}))
    entry = {
        "url": "https://donor.test/shared-report.pdf",
        "site": "donor.test",
        "filename": "shared-report.pdf",
        "file_hash": FILE_HASH,
        "md5": MD5,
        "status": "analysed",
        "report": copy.deepcopy(analysis["report"]),
        "errors": [],
        "analyses": {request["crawler_version"]: analysis},
    }
    entry.update(overrides)
    return entry


def _target(request: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "url": request["crawl_url"],
        "site": request["site"],
        "filename": request["crawl_url"].rsplit("/", 1)[-1],
        "file_hash": FILE_HASH,
        "md5": MD5,
        "status": "pending",
        "report": None,
        "errors": [],
        "analyses": {request["crawler_version"]: {"status": "pending", "report": None, "errors": []}},
    }


def test_reuse_copies_matching_hash_and_profile_and_preserves_donor(tmp_path):
    request = _request()
    state = _state(tmp_path, request)
    donor = _donor(request)
    target = _target(request)
    entries = [copy.deepcopy(donor), target]

    report = reuse_cache.apply_cached_results(entries, state, request)
    assert report["reused"] == 1
    assert report["examined"] == 1
    record = target["analyses"]["original"]
    assert record["reused_from"]["url"] == donor["url"]
    assert record["reused_from"]["hash_kind"] == "sha256"
    assert record["profile_fingerprint"] == scan_state.profile_for_request(request)["fingerprint"]
    assert target["analyses"]["original"]["status"] == "analysed"
    # The donor is untouched and URL-derived metadata is recalculated for the target.
    assert entries[0]["analyses"]["original"].get("reused_from") is None
    assert target["report"]["DocCategory"] == "Budget"
    assert donor["report"]["DocCategory"] == "Report"


def test_missing_profile_or_hash_match_is_not_treated_as_compatible(tmp_path):
    request = _request()
    state = _state(tmp_path, request)
    target = _target(request)
    donor_without_profile = _donor(
        request, analysis={"profile_fingerprint": None}
    )
    result = reuse_cache.apply_cached_results(
        [copy.deepcopy(donor_without_profile), copy.deepcopy(target)], state, request
    )
    assert result["reused"] == 0
    assert not result["results"]

    donor_other_profile = _donor(request, analysis={"profile_fingerprint": "other-profile"})
    result = reuse_cache.apply_cached_results(
        [copy.deepcopy(donor_other_profile), copy.deepcopy(target)], state, request
    )
    assert result["reused"] == 0

    different_hash = _donor(request, file_hash="c" * 64)
    result = reuse_cache.apply_cached_results(
        [copy.deepcopy(different_hash), copy.deepcopy(target)], state, request
    )
    assert result["reused"] == 0


def test_engine_and_verapdf_profiles_do_not_cross_reuse(tmp_path):
    request = _request()
    state = _state(tmp_path, request)
    donor = _donor(request)
    target = _target(request)
    # A bloom-only donor cannot be used for an original scan request.
    donor_bloom = _donor(
        request,
        analyses={
            "bloom": copy.deepcopy(donor["analyses"]["original"]),
        },
    )
    result = reuse_cache.apply_cached_results([donor_bloom, target], state, request)
    assert result["reused"] == 0

    verapdf_request = _request(run_verapdf=True)
    verapdf_state = _state(tmp_path, verapdf_request)
    verapdf_target = _target(verapdf_request)
    result = reuse_cache.apply_cached_results(
        [copy.deepcopy(donor), verapdf_target], verapdf_state, verapdf_request
    )
    assert result["reused"] == 0


def test_md5_only_legacy_hash_is_explicitly_labelled(tmp_path):
    request = _request()
    state = _state(tmp_path, request, file_hash="", md5=MD5)
    target = _target(request)
    target["file_hash"] = ""
    donor = _donor(request, file_hash="")
    result = reuse_cache.apply_cached_results([donor, target], state, request)
    assert result["reused"] == 1
    assert result["results"][0]["hash_kind"] == "md5"
    assert target["analyses"]["original"]["reused_from"]["hash_kind"] == "md5"


def test_target_without_any_hash_is_not_reused(tmp_path):
    request = _request()
    state = _state(tmp_path, request, file_hash="", md5="")
    target = _target(request)
    target["file_hash"] = ""
    target["md5"] = ""
    result = reuse_cache.apply_cached_results(
        [_donor(request), target], state, request
    )
    assert result["reused"] == 0


def test_cached_reuse_is_recorded_as_reused_work_state(tmp_path):
    request = _request()
    state = _state(tmp_path, request)
    target = _target(request)
    entries = [_donor(request), target]
    reuse_cache.apply_cached_results(entries, state, request)
    leased = scan_state.acquire_lease(state, "worker-1", 0)
    synced = scan_state.sync_progress(
        leased,
        entries,
        worker_run_id="worker-1",
        attempt=0,
        expected_revision=leased["revision"],
    )
    assert synced["work"]["counts"]["reused"] == 1
    assert synced["work"]["counts"]["completed"] == 0
    item = next(iter(synced["work"]["items"].values()))
    assert item["state"] == "reused"
    assert item["result"]["reused_from"]["url"] == "https://donor.test/shared-report.pdf"
    assert item["result"]["cache_key"].startswith("sha256:")
