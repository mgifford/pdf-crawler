"""Behavioral tests for the bounded targeted-refetch recovery path."""

# pylint: disable=redefined-outer-name,unused-argument,unused-variable
# pylint: disable=too-few-public-methods

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import refetch_pending  # noqa: E402
import scan_lifecycle as lifecycle  # noqa: E402
import scan_state  # noqa: E402


SITE = "example.test"
ROBOTS_ALLOW = b"User-agent: *\nAllow: /\n"
ROBOTS_DENY = b"User-agent: *\nDisallow: /\n"


class FakeResponse:
    def __init__(self, url: str, data: bytes, headers: Dict[str, str] | None = None):
        self._stream = io.BytesIO(data)
        self._url = url
        self.headers = headers or {"Content-Type": "application/pdf"}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def geturl(self) -> str:
        return self._url


class FakeWeb:
    """Map URL -> bytes or (bytes, headers); count every attempted request."""

    def __init__(self, pages: Dict[str, Any]):
        self.pages = pages
        self.requested: List[str] = []

    def __call__(self, request, timeout=30):
        url = request.full_url
        self.requested.append(url)
        if url not in self.pages:
            raise HTTPError(url, 404, "Not Found", {}, None)
        value = self.pages[url]
        if isinstance(value, tuple):
            data, headers = value
        else:
            data, headers = value, {"Content-Type": "application/pdf"}
        return FakeResponse(url, data, headers)


def _request(**overrides: Any) -> Dict[str, Any]:
    raw = {
        "schema_version": 1,
        "crawl_run_id": "1001",
        "issue_number": 42,
        "crawl_url": "https://example.test/docs",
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


def _state(tmp_path: Path, contents: Dict[str, bytes] | None = None) -> Dict[str, Any]:
    contents = contents or {
        "https://example.test/a.pdf": b"%PDF-1.4 first fixture",
        "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
    }
    request = _request()
    items = []
    for url, data in contents.items():
        items.append(
            {
                "url": url,
                "filename": url.rsplit("/", 1)[-1],
                "file_hash": hashlib.sha256(data).hexdigest(),
                "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
                "crawled_at": "2026-12-21T00:00:00+00:00",
            }
        )
    snapshot = {
        "schema_version": 1,
        "scan_id": lifecycle.scan_id_for_request(request),
        "request_fingerprint": lifecycle.request_fingerprint(request),
        "engine": "original",
        "site": SITE,
        "generated_at": "2026-12-21T00:00:00+00:00",
        "discovery": {"pages_crawled": 2, "status": "pages_visited"},
        "items": items,
    }
    return scan_state.create_scan_state(request, snapshot)


def _robots_map() -> Dict[str, Any]:
    return {"https://example.test/robots.txt": ROBOTS_ALLOW}


def test_targeted_refetch_restores_missing_verified_file(tmp_path):
    state = _state(tmp_path)
    crawled = tmp_path / "crawled"
    crawled.mkdir()
    (crawled / SITE).mkdir()
    web = FakeWeb(
        {
            **_robots_map(),
            "https://example.test/a.pdf": b"%PDF-1.4 first fixture",
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
        }
    )
    summary = refetch_pending.refetch_missing_inputs(
        state,
        crawled,
        timeout=5,
        delay_seconds=0,
        opener=web,
    )
    assert summary["missing_before"] == 2
    assert summary["downloaded"] == 2
    assert summary["failed"] == 0
    assert summary["missing_after"] == 0
    assert summary["inputs_available"] is True
    assert (crawled / SITE / "a.pdf").read_bytes() == b"%PDF-1.4 first fixture"
    assert (crawled / SITE / "b.pdf").read_bytes() == b"%PDF-1.4 second fixture"
    assert web.requested.count("https://example.test/robots.txt") == 1
    assert web.requested.count("https://example.test/a.pdf") == 1


def test_refetch_skips_files_that_are_already_present(tmp_path):
    state = _state(tmp_path, {"https://example.test/a.pdf": b"%PDF-1.4 first fixture"})
    crawled = tmp_path / "crawled"
    (crawled / SITE).mkdir(parents=True)
    (crawled / SITE / "a.pdf").write_bytes(b"%PDF-1.4 first fixture")
    web = FakeWeb({})
    summary = refetch_pending.refetch_missing_inputs(
        state, crawled, delay_seconds=0, opener=web
    )
    assert summary["downloaded"] == 0
    assert summary["missing_before"] == 0
    assert summary["missing_after"] == 0
    assert not web.requested


def test_refetch_respects_robots_and_never_requests_disallowed_pdf(tmp_path):
    state = _state(tmp_path)
    crawled = tmp_path / "crawled"
    web = FakeWeb(
        {
            "https://example.test/robots.txt": ROBOTS_DENY,
            "https://example.test/a.pdf": b"%PDF-1.4 first fixture",
        }
    )
    summary = refetch_pending.refetch_missing_inputs(
        state, crawled, delay_seconds=0, opener=web
    )
    assert summary["downloaded"] == 0
    assert summary["failed"] == 2
    assert summary["missing_after"] == 2
    assert summary["results"][0]["reason"] == "robots_disallowed"
    assert "https://example.test/a.pdf" not in web.requested
    assert not (crawled / SITE / "a.pdf").exists()


def test_refetch_records_changed_bytes_and_does_not_write_them(tmp_path):
    state = _state(tmp_path)
    crawled = tmp_path / "crawled"
    web = FakeWeb(
        {
            **_robots_map(),
            "https://example.test/a.pdf": b"%PDF-1.4 DIFFERENT BYTES",
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
        }
    )
    summary = refetch_pending.refetch_missing_inputs(
        state, crawled, delay_seconds=0, opener=web
    )
    assert summary["downloaded"] == 1
    assert summary["failed"] == 1
    assert summary["missing_after"] == 1
    assert summary["inputs_available"] is False
    assert len(summary["observations"]) == 1
    assert summary["observations"][0]["url"] == "https://example.test/a.pdf"
    assert not (crawled / SITE / "a.pdf").exists()
    assert any(result["reason"] == "content_changed" for result in summary["results"])


def test_refetch_rejects_oversized_and_html_responses(tmp_path):
    state = _state(tmp_path)
    crawled = tmp_path / "crawled"
    web = FakeWeb(
        {
            **_robots_map(),
            "https://example.test/a.pdf": (
                b"%PDF-1.4 first fixture",
                {"Content-Type": "text/html", "Content-Length": "1000000"},
            ),
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
        }
    )
    summary = refetch_pending.refetch_missing_inputs(
        state,
        crawled,
        delay_seconds=0,
        max_bytes=10,
        opener=web,
    )
    assert summary["downloaded"] == 0
    assert summary["missing_after"] == 2
    assert all(result["status"] == "failed" for result in summary["results"])
    assert any(result["reason"] == "too_large" for result in summary["results"])
    assert any(result["reason"] == "not_a_pdf_response" for result in summary["results"])
    assert not (crawled / SITE / "a.pdf").exists()


def test_refetch_honours_limit_and_reports_remaining_missing(tmp_path):
    state = _state(
        tmp_path,
        {
            "https://example.test/a.pdf": b"%PDF-1.4 first fixture",
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
            "https://example.test/c.pdf": b"%PDF-1.4 third fixture",
        },
    )
    crawled = tmp_path / "crawled"
    web = FakeWeb(
        {
            **_robots_map(),
            "https://example.test/a.pdf": b"%PDF-1.4 first fixture",
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
            "https://example.test/c.pdf": b"%PDF-1.4 third fixture",
        }
    )
    summary = refetch_pending.refetch_missing_inputs(
        state, crawled, limit=2, delay_seconds=0, opener=web
    )
    assert summary["selected"] == 2
    assert summary["downloaded"] == 2
    assert summary["missing_after"] == 1
    assert summary["inputs_available"] is False


def test_refetch_refuses_streams_without_content_hashes(tmp_path):
    state = _state(tmp_path, {"https://example.test/a.pdf": b"%PDF-1.4 first fixture"})
    state["work"]["items"][next(iter(state["work"]["items"]))]["content"] = {
        "sha256": None,
        "md5": None,
    }
    crawled = tmp_path / "crawled"
    summary = refetch_pending.refetch_missing_inputs(
        state,
        crawled,
        delay_seconds=0,
        opener=FakeWeb({}),
    )
    assert summary["failed"] == 1
    assert summary["results"][0]["reason"] == "missing_content_hash"
    assert summary["downloaded"] == 0


def test_refetch_cli_records_explicit_content_observation_and_revision(tmp_path):
    state = _state(tmp_path)
    state_dir = tmp_path / "state"
    leased = scan_state.acquire_lease(state, "worker-1", 0)
    scan_state.save_state(leased, state_dir)
    crawled = tmp_path / "crawled"
    report_path = tmp_path / "refetch.json"
    github_output = tmp_path / "github-output.txt"
    web = FakeWeb(
        {
            **_robots_map(),
            "https://example.test/a.pdf": b"%PDF-1.4 DIFFERENT BYTES",
            "https://example.test/b.pdf": b"%PDF-1.4 second fixture",
        }
    )
    old = refetch_pending.urlopen
    refetch_pending.urlopen = web
    try:
        rc = refetch_pending.main(
            [
                "--state-dir",
                str(state_dir),
                "--scan-id",
                state["scan_id"],
                "--crawled-dir",
                str(crawled),
                "--worker-run-id",
                "worker-1",
                "--attempt",
                "0",
                "--expected-revision",
                str(leased["revision"]),
                "--delay-seconds",
                "0",
                "--report",
                str(report_path),
                "--github-output",
                str(github_output),
            ]
        )
    finally:
        refetch_pending.urlopen = old
    assert rc == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["downloaded"] == 1
    assert len(report["observations"]) == 1
    updated = scan_state.load_state(state_dir, state["scan_id"])
    assert updated["revision"] == leased["revision"] + 1
    item = next(
        item
        for item in updated["work"]["items"].values()
        if item["url"] == "https://example.test/a.pdf"
    )
    assert item["content_observations"][0]["sha256"] == hashlib.sha256(
        b"%PDF-1.4 DIFFERENT BYTES"
    ).hexdigest()
    assert "revision=" in github_output.read_text(encoding="utf-8")
    assert updated["revision"] == report["state_revision"]
