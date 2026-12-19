"""Tests for europepmc_client.fetch_recent_papers."""

import json
import urllib.parse
from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

import europepmc_client

QUERY = 'TITLE_ABS:(genomics AND proteomics)'
urls: list[str] = []


def _result(
    rid: str = "43117878",
    doi: str | None = "10.1109/tcbbio.2026.3758910",
    title: str = "Rpcfold: RNA folding",
    abstract: str | None = "Secondary structure prediction.",
    authors: str = "Sharma N, Mitra P.",
    journal: str | None = "IEEE Trans Comput Biol Bioinform",
    source: str = "MED",
) -> dict:
    r = {
        "id": rid, "source": source, "title": title,
        "authorString": authors, "firstPublicationDate": "2026-12-01",
        "firstIndexDate": "2026-12-02",
    }
    if doi:
        r["doi"] = doi
    if abstract is not None:
        r["abstractText"] = abstract
    if journal:
        r["journalInfo"] = {"journal": {"title": journal}}
    return r


def _page(results: list, next_cursor: str | None = "END") -> bytes:
    body = {"hitCount": len(results), "resultList": {"result": results}}
    if next_cursor is not None:
        body["nextCursorMark"] = next_cursor
    return json.dumps(body).encode()


@contextmanager
def _mock_api(*pages: bytes):
    responses = list(pages)
    urls.clear()

    def fake_urlopen(url, timeout=None):
        urls.append(url)
        resp = MagicMock()
        resp.read.return_value = responses[(len(urls) - 1) % len(responses)]
        resp.__enter__ = lambda s: s
        resp.__exit__  = MagicMock(return_value=False)
        return resp

    with patch("europepmc_client.urllib.request.urlopen", side_effect=fake_urlopen):
        yield


def _params(url: str) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


# ── Field mapping ─────────────────────────────────────────────────────────────

def test_maps_fields_with_doi():
    with _mock_api(_page([_result()], next_cursor="*")):
        papers = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)
    p = papers[0]
    assert p["id"]         == "10.1109/tcbbio.2026.3758910"
    assert p["url"]        == "https://doi.org/10.1109/tcbbio.2026.3758910"
    assert p["published"]  == "2026-12-01"
    assert p["categories"] == ["europepmc", "IEEE Trans Comput Biol Bioinform"]
    assert p["authors"]    == "Sharma N, Mitra P"


def test_falls_back_to_source_id_without_doi():
    with _mock_api(_page([_result(doi=None, source="PMC", rid="PMC123")], next_cursor="*")):
        p = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)[0]
    assert p["id"]  == "PMC:PMC123"
    assert p["url"] == "https://europepmc.org/article/PMC/PMC123"


def test_venue_falls_back_to_source_when_no_journal():
    with _mock_api(_page([_result(journal=None, source="PPR")], next_cursor="*")):
        p = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)[0]
    assert p["categories"] == ["europepmc", "PPR"]


def test_cleans_html_entities_and_tags():
    r = _result(title="Does the predicted &lt;i&gt;Arabidopsis&lt;/i&gt; ORF matter?",
                abstract="<h4>Background</h4>dsRNA &amp; siRNA in <i>planta</i>.")
    with _mock_api(_page([r], next_cursor="*")):
        p = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)[0]
    assert p["title"]    == "Does the predicted Arabidopsis ORF matter?"
    assert p["abstract"] == "Background dsRNA & siRNA in planta ."


def test_truncates_authors_after_three():
    with _mock_api(_page([_result(authors="A X, B Y, C Z, D W.")], next_cursor="*")):
        p = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)[0]
    assert p["authors"] == "A X, B Y, C Z et al."


def test_skips_papers_without_abstract():
    with _mock_api(_page([_result(rid="1", doi="10.1/a", abstract=None),
                          _result(rid="2", doi="10.1/b")], next_cursor="*")):
        papers = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)
    assert [p["id"] for p in papers] == ["10.1/b"]


# ── Request shape ─────────────────────────────────────────────────────────────

def test_query_is_wrapped_and_restricted_to_index_window():
    with _mock_api(_page([], next_cursor=None)):
        europepmc_client.fetch_recent_papers(QUERY, max_fetch=10, days_back=1)
    q = _params(urls[0])["query"]
    cutoff = date.today() - timedelta(days=1)
    assert q == f"({QUERY}) AND FIRST_IDATE:[{cutoff} TO {date.today()}]"
    assert _params(urls[0])["resultType"] == "core"


def test_page_size_capped_by_max_fetch():
    with _mock_api(_page([], next_cursor=None)):
        europepmc_client.fetch_recent_papers(QUERY, max_fetch=7)
    assert _params(urls[0])["pageSize"] == "7"


# ── Pagination ────────────────────────────────────────────────────────────────

def test_follows_cursor_until_it_stops_changing():
    p1 = _page([_result(rid="1", doi="10.1/a")], next_cursor="C2")
    p2 = _page([_result(rid="2", doi="10.1/b")], next_cursor="C2")
    with _mock_api(p1, p2):
        papers = europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)
    assert [p["id"] for p in papers] == ["10.1/a", "10.1/b"]
    assert _params(urls[0])["cursorMark"] == "*"
    assert _params(urls[1])["cursorMark"] == "C2"
    assert len(urls) == 2


def test_stops_at_max_fetch():
    many = [_result(rid=str(i), doi=f"10.1/{i}") for i in range(10)]
    with _mock_api(_page(many, next_cursor="MORE")):
        papers = europepmc_client.fetch_recent_papers(QUERY, max_fetch=3)
    assert len(papers) == 3
    assert len(urls) == 1


# ── Errors ────────────────────────────────────────────────────────────────────

def test_raises_rate_limit_error_on_429():
    err = HTTPError(url="x", code=429, msg="Too Many Requests", hdrs={}, fp=None)
    with patch("europepmc_client.urllib.request.urlopen", side_effect=err):
        with pytest.raises(europepmc_client.RateLimitError):
            europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)


def test_reraises_503():
    err = HTTPError(url="x", code=503, msg="Service Unavailable", hdrs={}, fp=None)
    with patch("europepmc_client.urllib.request.urlopen", side_effect=err):
        with pytest.raises(HTTPError):
            europepmc_client.fetch_recent_papers(QUERY, max_fetch=10)


# ── History ───────────────────────────────────────────────────────────────────

def test_skips_seen_and_keeps_paging_to_fill_quota():
    p1 = _page([_result(rid="1", doi="10.1/A")], next_cursor="C2")
    p2 = _page([_result(rid="2", doi="10.1/b")], next_cursor="C2")
    with _mock_api(p1, p2):
        papers = europepmc_client.fetch_recent_papers(QUERY, max_fetch=1, seen={"10.1/a"})
    assert [p["id"] for p in papers] == ["10.1/b"]
