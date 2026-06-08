from __future__ import annotations

import pytest

from mr_analysis.opengwas import (
    OpenGWASCache,
    OpenGWASClient,
    OpenGWASError,
    gwas_dataset_from_metadata,
    normalize_gwasinfo_payload,
)


def test_normalize_gwasinfo_payload_accepts_mapping_payloads():
    rows = normalize_gwasinfo_payload(
        {
            "ieu-a-2": {
                "trait": "Body mass index",
                "sample_size": 1000,
            }
        }
    )

    assert rows == [
        {
            "id": "ieu-a-2",
            "trait": "Body mass index",
            "sample_size": 1000,
        }
    ]


def test_gwas_dataset_from_metadata_maps_opengwas_fields():
    dataset = gwas_dataset_from_metadata(
        {
            "id": "ieu-a-2",
            "trait": "Body mass index",
            "population": "European",
            "sample_size": "1000",
            "ncase": "100",
            "ncontrol": "900",
            "build": "HG19/GRCh37",
        }
    )

    assert dataset.provider == "opengwas"
    assert dataset.provider_dataset_id == "ieu-a-2"
    assert dataset.trait_name == "Body mass index"
    assert dataset.population == "European"
    assert dataset.sample_size == 1000
    assert dataset.case_count == 100
    assert dataset.control_count == 900
    assert dataset.genome_build == "HG19/GRCh37"


def test_open_gwas_client_fetches_and_caches_gwasinfo(tmp_path):
    session = FakeSession(
        [
            {
                "ieu-a-2": {
                    "trait": "Body mass index",
                    "population": "European",
                    "sample_size": 1000,
                }
            }
        ]
    )
    cache = OpenGWASCache(tmp_path)
    client = OpenGWASClient(
        jwt="test-token",
        cache=cache,
        session=session,
    )

    first = client.gwasinfo()
    second = client.gwasinfo()

    assert first == second
    assert len(session.calls) == 1
    assert session.calls[0]["url"] == "https://api.opengwas.io/api/gwasinfo"
    assert session.calls[0]["headers"] == {"Authorization": "Bearer test-token"}


def test_open_gwas_client_searches_cached_trait_metadata(tmp_path):
    cache = OpenGWASCache(tmp_path)
    cache.write_json(
        "gwasinfo",
        {"scope": "all"},
        [
            {
                "id": "ieu-a-1",
                "trait": "Body mass index",
                "population": "European",
                "sample_size": 1000,
            },
            {
                "id": "ieu-a-2",
                "trait": "Serum urate levels",
                "population": "European",
                "sample_size": 2000,
            },
            {
                "id": "ieu-a-3",
                "trait": "Uric acid",
                "population": "East Asian",
                "sample_size": 3000,
            },
        ],
    )
    client = OpenGWASClient(cache=cache, session=FakeSession([]))

    results = client.search_traits("serum urate", population="EUR")

    assert [result.provider_dataset_id for result in results] == ["ieu-a-2"]
    assert results[0].trait_name == "Serum urate levels"


def test_open_gwas_client_reports_missing_jwt_for_unauthorized_response():
    client = OpenGWASClient(session=FakeSession([None], status_code=401))

    with pytest.raises(OpenGWASError, match="OPENGWAS_JWT"):
        client.gwasinfo(use_cache=False)


class FakeResponse:
    def __init__(self, payload, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"status {self.status_code}")


class FakeSession:
    def __init__(self, payloads, status_code: int = 200):
        self.payloads = list(payloads)
        self.status_code = status_code
        self.calls = []

    def get(self, url, *, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "timeout": timeout,
            }
        )
        payload = self.payloads.pop(0)
        return FakeResponse(payload, self.status_code)
