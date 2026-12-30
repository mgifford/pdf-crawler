"""Follow robots.txt the same way everywhere the project downloads from a site.

Rules are matched against the name ``pdf-crawler``.  A site owner can address
this crawler directly, either to keep it out or to let it in:

    User-agent: pdf-crawler
    Allow: /
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

# Scrapy's own robots.txt parser, so every download gets the same answer.
from protego import Protego

ROBOTS_USER_AGENT = "pdf-crawler"
ROBOTS_LIST_NAME = "_robots_blocked.json"
MAX_ROBOTS_BYTES = 512 * 1024


def is_allowed(rules: Protego, url: str) -> bool:
    return bool(rules.can_fetch(url, ROBOTS_USER_AGENT))


def split_by_robots(
    urls: Iterable[str], *, headers: Mapping[str, str], timeout: int = 15
) -> Tuple[List[str], List[str]]:
    """Return the URLs that robots.txt allows, and those it does not.

    A robots.txt that cannot be read allows everything, as it does in Scrapy.
    """
    rules_by_origin: Dict[str, Optional[Protego]] = {}
    allowed: List[str] = []
    blocked: List[str] = []
    for url in urls:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in rules_by_origin:
            try:
                request = Request(f"{origin}/robots.txt", headers=dict(headers))
                with urlopen(request, timeout=timeout) as response:  # noqa: S310
                    raw = response.read(MAX_ROBOTS_BYTES)
                rules_by_origin[origin] = Protego.parse(raw.decode("utf-8", "replace"))
            except (OSError, ValueError):
                rules_by_origin[origin] = None
        rules = rules_by_origin[origin]
        (allowed if rules is None or is_allowed(rules, url) else blocked).append(url)
    return allowed, blocked


def record_blocked(site_dir: str | Path, urls: Iterable[str]) -> None:
    """Add *urls* to the site's list of links that robots.txt does not allow."""
    urls = list(urls)
    if not urls:
        return
    path = Path(site_dir) / ROBOTS_LIST_NAME
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(list(dict.fromkeys(known + urls)), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
