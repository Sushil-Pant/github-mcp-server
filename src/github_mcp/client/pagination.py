"""Link-header pagination helpers."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="([^"]+)"')


def parse_link_header(value: str | None) -> dict[str, str]:
    """``'<https://..?page=2>; rel="next", <...>; rel="last"'`` -> ``{"next": ..., "last": ...}``."""
    if not value:
        return {}
    return {rel: url for url, rel in _LINK_RE.findall(value)}


def page_number(url: str) -> int | None:
    values = parse_qs(urlparse(url).query).get("page")
    try:
        return int(values[0]) if values else None
    except ValueError:
        return None


def same_origin(url: str, base_url: str) -> bool:
    """Never follow a 'next' link off the GitHub API host (defence against redirected/forged links)."""
    a, b = urlparse(url), urlparse(base_url)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)