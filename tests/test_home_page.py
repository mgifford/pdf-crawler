"""Checks for the home page's canonical URL, icons and structured data."""

import json
import re
from pathlib import Path

DOCS = Path(__file__).parent.parent / "docs"
HTML = (DOCS / "index.html").read_text(encoding="utf-8")
HOME = "https://mgifford.github.io/pdf-crawler/"


def test_canonical_url_matches_the_shared_url():
    assert re.findall(r'<link rel="canonical" href="([^"]+)"', HTML) == [HOME]
    assert f'<meta property="og:url" content="{HOME}"' in HTML


def test_linked_icons_are_local_files():
    icons = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', HTML)
    assert icons == ["favicon.ico", "favicon.svg", "apple-touch-icon.png"]
    for icon in icons:
        assert (DOCS / icon).stat().st_size < 10_000


def test_structured_data_matches_the_page():
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', HTML, re.DOTALL
    )
    assert len(blocks) == 1
    data = json.loads(blocks[0])
    assert data["@type"] == "WebApplication"
    assert data["url"] == HOME
    assert f"<title>{data['name']}</title>" in HTML
