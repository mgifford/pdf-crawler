"""Tests for following robots.txt, including a real crawl of a local site."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from protego import Protego

SCRIPTS = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import robots  # noqa: E402

PAGES = {
    "/": (
        "text/html",
        b"<html><body><a href='/open.pdf'>Open</a> <a href='/files/shut.pdf'>Shut</a>"
        b" <a href='/files/page'>Page</a> <a href='/missing'>Missing</a></body></html>",
    ),
    "/open.pdf": ("application/pdf", b"%PDF-1.4 open"),
    "/files/shut.pdf": ("application/pdf", b"%PDF-1.4 shut"),
    "/files/page": ("text/html", b"<html><body></body></html>"),
}


@pytest.fixture(name="site")
def _site():
    """Serve PAGES, and report every path that was requested."""
    requested = []
    rules = {"text": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # pylint: disable=invalid-name
            requested.append(self.path)
            if self.path == "/robots.txt":
                status, (kind, body) = 200, ("text/plain", rules["text"].encode())
            elif self.path in PAGES:
                status, (kind, body) = 200, PAGES[self.path]
            else:
                status, (kind, body) = 404, ("text/html", b"")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # pylint: disable=arguments-differ
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", rules, requested
    server.shutdown()
    server.server_close()


def _crawl(url, tmp_path):
    subprocess.run(
        [
            sys.executable, "-m", "scrapy", "runspider", str(SCRIPTS / "pdf_spider.py"),
            "-a", f"url={url}/", "-a", f"output_dir={tmp_path}",
            "-s", "DOWNLOAD_DELAY=0", "--logfile", str(tmp_path / "scrapy.log"),
        ],
        check=True,
        timeout=60,
        env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
        cwd=tmp_path,
    )
    site_dir = next(path for path in tmp_path.iterdir() if path.is_dir())
    blocked = site_dir / robots.ROBOTS_LIST_NAME
    return site_dir, json.loads(blocked.read_text()) if blocked.exists() else None


def test_crawl_does_not_request_disallowed_links(site, tmp_path):
    url, rules, requested = site
    rules["text"] = "User-agent: *\nDisallow: /files\n"
    site_dir, blocked = _crawl(url, tmp_path)
    assert (site_dir / "open.pdf").exists()
    assert not [path for path in requested if path.startswith("/files")]
    # The missing page is an ordinary error, not a robots.txt restriction.
    assert "/missing" in requested
    assert sorted(blocked) == [f"{url}/files/page", f"{url}/files/shut.pdf"]


def test_site_owner_can_let_this_crawler_in(site, tmp_path):
    url, rules, _ = site
    rules["text"] = "User-agent: *\nDisallow: /\n\nUser-agent: pdf-crawler\nAllow: /\n"
    site_dir, blocked = _crawl(url, tmp_path)
    assert (site_dir / "shut.pdf").exists()
    assert blocked is None


def test_disallowed_starting_page_is_recorded(site, tmp_path):
    url, rules, requested = site
    rules["text"] = "User-agent: *\nDisallow: /\n"
    site_dir, blocked = _crawl(url, tmp_path)
    assert set(requested) == {"/robots.txt"}
    assert blocked == [f"{url}/"]
    assert json.loads((site_dir / "_crawled_pages.json").read_text()) == []


def test_unreadable_robots_txt_allows_everything():
    urls = ["http://127.0.0.1:9/a.pdf"]
    assert robots.split_by_robots(urls, headers={}, timeout=1) == (urls, [])


def test_blocked_links_are_added_without_repeats(tmp_path):
    robots.record_blocked(tmp_path, [])
    assert not list(tmp_path.iterdir())
    robots.record_blocked(tmp_path, ["https://a.test/1", "https://a.test/2"])
    robots.record_blocked(tmp_path, ["https://a.test/2", "https://a.test/3"])
    listed = json.loads((tmp_path / robots.ROBOTS_LIST_NAME).read_text())
    assert listed == ["https://a.test/1", "https://a.test/2", "https://a.test/3"]


def test_wildcard_rules_are_understood():
    rules = Protego.parse("User-agent: *\nDisallow: /*.pdf$\nAllow: /public/*.pdf$\n")
    assert not robots.is_allowed(rules, "https://a.test/x.pdf")
    assert robots.is_allowed(rules, "https://a.test/public/x.pdf")
