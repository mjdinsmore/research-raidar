"""Tests for agrirxiv_client.fetch_recent_papers."""

import json
import urllib.parse
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import agrirxiv_client


def _item(**overrides) -> dict:
    return {
        "DOI":      "10.31220/agrirxiv.2026.00527",
        "title":    ["Silencing in <i>Solanum</i> &amp; maize."],
        "abstract": "<jats:title>Abstract</jats:title>\n <jats:p>An <jats:italic>in silico</jats:italic>\n workflow.</jats:p>",
        "author":   [{"given": "Ana", "family": "Silva"}, {"name": "CABI Consortium"}],
        "created":  {"date-parts": [[2026, 11, 24]]},
        "posted":   {"date-parts": [[2026, 11, 6]]},
        **overrides,
    }


def _fetch(*items: dict, **kwargs) -> tuple[list[dict], MagicMock]:
    resp = MagicMock()
    resp.__enter__.return_value.read.return_value = json.dumps({"message": {"items": items}}).encode()
    with patch("agrirxiv_client.urllib.request.urlopen", return_value=resp) as urlopen:
        return agrirxiv_client.fetch_recent_papers(max_fetch=20, **kwargs), urlopen


def test_maps_fields_and_strips_markup():
    papers, _ = _fetch(_item())
    assert papers == [{
        "id":         "10.31220/agrirxiv.2026.00527",
        "title":      "Silencing in Solanum & maize.",
        "abstract":   "An in silico workflow.",
        "authors":    "Ana Silva, CABI Consortium",
        "url":        "https://doi.org/10.31220/agrirxiv.2026.00527",
        "published":  "2026-11-06",
        "categories": ["agrirxiv"],
    }]


def test_keeps_papers_without_abstract():
    item = _item()
    del item["abstract"]
    papers, _ = _fetch(item)
    assert papers[0]["abstract"] == ""


def test_appends_et_al_after_three_authors():
    papers, _ = _fetch(_item(author=[{"given": g, "family": "X"} for g in "ABCD"]))
    assert papers[0]["authors"] == "A X, B X, C X et al."


def test_falls_back_to_created_date():
    item = _item()
    del item["posted"]
    papers, _ = _fetch(item)
    assert papers[0]["published"] == "2026-11-24"


def test_returns_empty_when_nothing_new():
    papers, _ = _fetch()
    assert papers == []


def test_request_filters_by_prefix_and_created_date():
    _, urlopen = _fetch(days_back=3)
    url    = urlopen.call_args[0][0].full_url
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    cutoff = date.today() - timedelta(days=3)
    assert params["filter"] == f"prefix:10.31220,type:posted-content,from-created-date:{cutoff}"
    assert params["rows"]   == "20"


def test_skips_seen():
    papers, _ = _fetch(_item(DOI="10.31220/AgriRxiv.1"), _item(DOI="10.31220/agrirxiv.2"), seen={"10.31220/agrirxiv.1"})
    assert [p["id"] for p in papers] == ["10.31220/agrirxiv.2"]
