from __future__ import annotations

import xml.etree.ElementTree as ET
from unittest.mock import Mock

import requests

from lit_mining import entrez


def test_parse_pubmed_records_preserves_publication_types_as_terms():
    root = ET.fromstring("""
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <PMID>123</PMID>
              <Article>
                <ArticleTitle>Trial article</ArticleTitle>
                <PublicationTypeList>
                  <PublicationType>Randomized Controlled Trial</PublicationType>
                </PublicationTypeList>
              </Article>
            </MedlineCitation>
          </PubmedArticle>
        </PubmedArticleSet>
        """)

    record = entrez.parse_pubmed_records(root)[0]

    assert [(term.term_type, term.term) for term in record.terms] == [
        ("publication_type", "Randomized Controlled Trial")
    ]


def test_get_text_reads_from_cache_without_request(tmp_path, monkeypatch):
    config = {
        "cache_api_responses": True,
        "cache_dir": str(tmp_path),
        "retries": 0,
        "timeout_seconds": 1,
    }
    params = {"db": "pubmed", "id": "1", "retmode": "xml"}
    cache_path = entrez._cache_path("https://example.test/efetch.fcgi", params, config)
    assert cache_path is not None
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text("<root />", encoding="utf-8")

    get_mock = Mock()
    monkeypatch.setattr(entrez.requests, "get", get_mock)

    assert (
        entrez._get_text("https://example.test/efetch.fcgi", params, config)
        == "<root />"
    )
    get_mock.assert_not_called()


def test_request_text_uses_configured_retries(monkeypatch):
    config = {"cache_api_responses": False, "retries": 2, "timeout_seconds": 1}
    response = Mock(text="ok")
    response.raise_for_status.side_effect = [
        requests.HTTPError("first"),
        requests.HTTPError("second"),
        None,
    ]

    get_mock = Mock(return_value=response)
    monkeypatch.setattr(entrez.requests, "get", get_mock)
    monkeypatch.setattr(entrez.time, "sleep", Mock())

    assert entrez._request_text("https://example.test/esearch.fcgi", {}, config) == "ok"
    assert get_mock.call_count == 3


def test_request_text_retries_http_200_invalid_xml(monkeypatch):
    config = {"cache_api_responses": False, "retries": 1, "timeout_seconds": 1}
    invalid = Mock(text='<PubmedArticleSet>{"description":"a&b"}</PubmedArticleSet>')
    invalid.raise_for_status.return_value = None
    valid = Mock(text="<PubmedArticleSet />")
    valid.raise_for_status.return_value = None
    get_mock = Mock(side_effect=[invalid, valid])
    monkeypatch.setattr(entrez.requests, "get", get_mock)
    monkeypatch.setattr(entrez.time, "sleep", Mock())

    text = entrez._request_text(
        "https://example.test/efetch.fcgi",
        {"retmode": "xml"},
        config,
    )

    assert text == "<PubmedArticleSet />"
    assert get_mock.call_count == 2


def test_request_text_honors_retry_after_header(monkeypatch):
    config = {"cache_api_responses": False, "retries": 1, "timeout_seconds": 1}
    throttled = Mock(text="", headers={"Retry-After": "4"})
    throttled.raise_for_status.side_effect = requests.HTTPError("throttled")
    success = Mock(text="ok", headers={})
    success.raise_for_status.return_value = None
    monkeypatch.setattr(
        entrez.requests,
        "get",
        Mock(side_effect=[throttled, success]),
    )
    sleep_mock = Mock()
    monkeypatch.setattr(entrez.time, "sleep", sleep_mock)

    assert entrez._request_text("https://example.test/esearch.fcgi", {}, config) == "ok"
    sleep_mock.assert_called_once_with(4.0)


def test_get_text_discards_invalid_xml_cache_before_refetch(tmp_path, monkeypatch):
    config = {
        "cache_api_responses": True,
        "cache_dir": str(tmp_path),
        "retries": 0,
        "timeout_seconds": 1,
    }
    params = {"db": "pubmed", "id": "1", "retmode": "xml"}
    cache_path = entrez._cache_path("https://example.test/efetch.fcgi", params, config)
    assert cache_path is not None
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        '<PubmedArticleSet>{"description":"a&b"}</PubmedArticleSet>',
        encoding="utf-8",
    )
    response = Mock(text="<PubmedArticleSet />")
    response.raise_for_status.return_value = None
    monkeypatch.setattr(entrez.requests, "get", Mock(return_value=response))

    text = entrez._get_text("https://example.test/efetch.fcgi", params, config)

    assert text == "<PubmedArticleSet />"
    assert cache_path.read_text(encoding="utf-8") == "<PubmedArticleSet />"
