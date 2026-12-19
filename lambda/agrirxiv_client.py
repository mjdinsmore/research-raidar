"""agriRxiv preprint fetching via the Crossref REST API.

CABI has no public agriRxiv API, but every preprint gets a Crossref DOI
under the 10.31220 prefix. Volume is a few papers a week, so the whole
server is fetched and the scorer does the filtering.

Returned dicts match the shape produced by the other source clients.
"""

import html
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Collection
from datetime import date, timedelta

WORKS_URL  = "https://api.crossref.org/works"
DOI_PREFIX = "10.31220"
USER_AGENT = "research-raidar (https://github.com/mjdinsmore/research-raidar)"

_HEADING = re.compile(r"<jats:title>\s*Abstract\s*</jats:title>", re.IGNORECASE)
_TAG     = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    """Strip JATS markup and decode entities."""
    return " ".join(html.unescape(_TAG.sub("", _HEADING.sub("", text))).split())


def _format_authors(authors: list[dict]) -> str:
    names = [a.get("name") or f'{a.get("given", "")} {a.get("family", "")}'.strip() for a in authors]
    return ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")


def _to_paper(item: dict) -> dict:
    doi   = item["DOI"]
    parts = (item.get("posted") or item["created"])["date-parts"][0]
    return {
        "id":         doi,
        "title":      _clean(" ".join(item.get("title") or [])),
        "abstract":   _clean(item.get("abstract", "")),
        "authors":    _format_authors(item.get("author", [])),
        "url":        f"https://doi.org/{doi}",
        "published":  "-".join(f"{n:02d}" for n in parts),
        "categories": ["agrirxiv"],
    }


def fetch_recent_papers(
    max_fetch: int, days_back: int = 1, seen: Collection[str] = ()
) -> list[dict]:
    """Fetch preprints whose DOI was registered in the last `days_back` days.

    Uses the registration date because the posted date is typically a week
    earlier. Papers without an abstract (about a quarter) are kept and
    scored on their title.
    """
    cutoff = date.today() - timedelta(days=days_back)
    params = urllib.parse.urlencode({
        "filter": f"prefix:{DOI_PREFIX},type:posted-content,from-created-date:{cutoff}",
        "sort":   "created",
        "order":  "desc",
        "rows":   max_fetch,
    })
    request = urllib.request.Request(f"{WORKS_URL}?{params}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as resp:
        items = json.loads(resp.read())["message"]["items"]
    return [_to_paper(i) for i in items if i["DOI"].lower() not in seen]
