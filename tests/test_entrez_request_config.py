from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import Mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lit_mining import entrez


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

    assert entrez._get_text("https://example.test/efetch.fcgi", params, config) == "<root />"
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
