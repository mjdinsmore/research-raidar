"""bioRxiv / medRxiv paper fetching via the CSHL API (api.biorxiv.org).

Both servers share the same API.  Results are paginated (currently 30 per
call); this module pages through using the reported total, up to max_fetch.
Optional subject categories are filtered server-side via ?category=.

Returned dicts match the shape produced by arxiv_client so the rest of
the pipeline (scoring, email) requires no changes.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection
from datetime import date, timedelta

BASE_URL = "https://api.biorxiv.org/details"


class RateLimitError(Exception):
    """Raised when the CSHL API responds with HTTP 429."""


def _get(url: str) -> dict:
    """Fetch a URL and return parsed JSON.  Raises RateLimitError on 429."""
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimitError(f"CSHL API rate limit (429): {url}") from e
        raise


def _format_authors(raw: str) -> str:
    """Format a semicolon-separated author string to match arxiv_client style.

    'Smith, J; Jones, B; Lee, C; Park, D'  →  'Smith, J, Jones, B, Lee, C et al.'
    """
    parts = [a.strip() for a in raw.split(";") if a.strip()]
    if len(parts) <= 3:
        return ", ".join(parts)
    return ", ".join(parts[:3]) + " et al."


def _page_url(server: str, interval: str, cursor: int, category: str | None) -> str:
    url = f"{BASE_URL}/{server}/{interval}/{cursor}"
    if category:
        url += "?" + urllib.parse.urlencode({"category": category.strip().lower().replace(" ", "_")})
    return url


def fetch_recent_papers(
    servers: list[str],
    max_fetch: int,
    categories: list[str] | None = None,
    days_back: int = 1,
    seen: Collection[str] = (),
) -> list[dict]:
    """Fetch papers submitted in the last `days_back` days from each server.

    The budget is split evenly across every (server, category) pair so one
    busy category cannot crowd out the others. Results are deduplicated by DOI.

    Args:
        servers:    List of CSHL server names, e.g. ["biorxiv", "medrxiv"].
        max_fetch:  Total paper budget across all servers and categories.
        categories: Subject areas, e.g. ["plant biology", "genomics"].
                    None or empty fetches all subjects.
        days_back:  How many days back to look (1 = last 24 h).
        seen:       Lowercase DOIs to skip; they don't count against the budget.

    Returns:
        List of paper dicts with keys: id, title, abstract, authors, url,
        published, categories.

    Raises:
        RateLimitError: if the API responds with HTTP 429.
    """
    cutoff   = date.today() - timedelta(days=days_back)
    interval = f"{cutoff}/{date.today()}"
    subjects = categories or [None]
    per_slot = max(1, max_fetch // (len(servers) * len(subjects)))

    seen_ids = set(seen)
    papers   = []

    for server in servers:
        for subject in subjects:
            count  = 0
            cursor = 0

            while count < per_slot:
                data       = _get(_page_url(server, interval, cursor, subject))
                collection = data.get("collection") or []
                if not collection:
                    break

                for item in collection:
                    if count >= per_slot:
                        break
                    paper_date = item.get("date", "")
                    try:
                        if date.fromisoformat(paper_date) < cutoff:
                            continue
                    except ValueError:
                        continue

                    doi = item.get("doi", "").strip()
                    if not doi or doi.lower() in seen_ids:
                        continue
                    seen_ids.add(doi.lower())

                    papers.append({
                        "id":         doi,
                        "title":      item.get("title", "").replace("\n", " ").strip(),
                        "abstract":   item.get("abstract", "").replace("\n", " ").strip(),
                        "authors":    _format_authors(item.get("authors", "")),
                        "url":        f"https://www.biorxiv.org/content/{doi}",
                        "published":  paper_date,
                        "categories": [server, item.get("category", "").strip()],
                    })
                    count += 1

                cursor += len(collection)
                total = int((data.get("messages") or [{}])[0].get("total", 0) or 0)
                if cursor >= total:
                    break

    return papers
