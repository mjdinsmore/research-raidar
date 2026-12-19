"""Europe PMC paper fetching via the REST search API.

Covers journals that the preprint servers don't. Uses the first-index date so papers surface when Europe PMC
picks them up, not months later by publication date.

Returned dicts match the shape produced by arxiv_client and biorxiv_client.
"""

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection
from datetime import date, timedelta

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
PAGE_SIZE  = 100
TIMEOUT_S  = 90   # field-restricted queries routinely take 30s+

_TAG = re.compile(r"<[^>]+>")


class RateLimitError(Exception):
    """Raised when Europe PMC responds with HTTP 429."""


def _get(params: dict) -> dict:
    url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimitError(f"Europe PMC rate limit (429): {url}") from e
        raise


def _clean(text: str | None) -> str:
    """Decode entities, then strip markup like <i>Arabidopsis</i> and <h4>."""
    return " ".join(_TAG.sub(" ", html.unescape(text or "")).split())


def _format_authors(raw: str | None) -> str:
    """'Sharma N, Mitra P, Lee C, Park D.'  →  'Sharma N, Mitra P, Lee C et al.'"""
    parts = [a.strip() for a in (raw or "").rstrip(".").split(",") if a.strip()]
    if len(parts) <= 3:
        return ", ".join(parts)
    return ", ".join(parts[:3]) + " et al."


def _to_paper(r: dict) -> dict:
    doi   = (r.get("doi") or "").strip()
    src   = r.get("source", "")
    rid   = r.get("id", "")
    venue = (
        (r.get("journalInfo") or {}).get("journal", {}).get("title")
        or (r.get("bookOrReportDetails") or {}).get("publisher")
        or src
    )
    return {
        "id":         doi or f"{src}:{rid}",
        "title":      _clean(r.get("title")),
        "abstract":   _clean(r.get("abstractText")),
        "authors":    _format_authors(r.get("authorString")),
        "url":        f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{src}/{rid}",
        "published":  r.get("firstPublicationDate") or r.get("firstIndexDate", ""),
        "categories": ["europepmc", venue],
    }


def fetch_recent_papers(
    query: str, max_fetch: int, days_back: int = 1, seen: Collection[str] = ()
) -> list[dict]:
    """Fetch papers matching `query` that Europe PMC indexed in the last `days_back` days.

    Papers without an abstract are skipped, since there is nothing to score.
    IDs in `seen` (lowercase) are skipped and don't count towards max_fetch.

    Raises:
        RateLimitError: if the API responds with HTTP 429.
    """
    cutoff = date.today() - timedelta(days=days_back)
    params = {
        "query":      f"({query}) AND FIRST_IDATE:[{cutoff} TO {date.today()}]",
        "format":     "json",
        "resultType": "core",
        "pageSize":   min(PAGE_SIZE, max_fetch),
        "cursorMark": "*",
    }

    papers: list[dict] = []
    while len(papers) < max_fetch:
        data    = _get(params)
        results = (data.get("resultList") or {}).get("result") or []
        for r in results:
            if len(papers) >= max_fetch:
                break
            paper = _to_paper(r)
            if paper["abstract"] and paper["id"].lower() not in seen:
                papers.append(paper)

        next_cursor = data.get("nextCursorMark")
        if not results or not next_cursor or next_cursor == params["cursorMark"]:
            break
        params["cursorMark"] = next_cursor

    return papers
