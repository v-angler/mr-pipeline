from __future__ import annotations

import pytest

from mr_analysis import opengwas
from mr_analysis.opengwas import (
    OpenGWASCache,
    OpenGWASClient,
    OpenGWASError,
    clumped_rsids_from_payload,
    gwas_dataset_from_metadata,
    gwas_snp_association_from_metadata,
    normalize_gwasinfo_payload,
    normalize_opengwas_record_payload,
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


def test_open_gwas_client_does_not_rank_short_substring_matches(tmp_path):
    cache = OpenGWASCache(tmp_path)
    cache.write_json(
        "gwasinfo",
        {"scope": "all"},
        [
            {
                "id": "prot-c-3043_49_2",
                "trait": "ON",
                "population": "European",
                "sample_size": 100000,
            },
            {
                "id": "ebi-a-1",
                "trait": "Serum uric acid levels",
                "population": "European",
                "sample_size": 200000,
            },
        ],
    )
    client = OpenGWASClient(cache=cache, session=FakeSession([]))

    results = client.search_traits("uric acid production", population="EUR")

    assert [result.provider_dataset_id for result in results] == ["ebi-a-1"]


def test_open_gwas_client_from_config_can_disable_api_response_cache(tmp_path):
    cache_dir = tmp_path / "opengwas-cache"
    client = OpenGWASClient.from_config(
        {
            "gwas": {
                "cache_api_responses": False,
                "cache_dir": str(cache_dir),
                "opengwas_jwt": "test-token",
            }
        },
        session=FakeSession(
            [
                {
                    "ieu-a-2": {
                        "trait": "Body mass index",
                        "sample_size": 1000,
                    }
                }
            ]
        ),
    )

    rows = client.gwasinfo()

    assert rows[0]["id"] == "ieu-a-2"
    assert client.cache is None
    assert not cache_dir.exists()


def test_open_gwas_client_reports_missing_jwt_for_unauthorized_response():
    client = OpenGWASClient(session=FakeSession([None], status_code=401))

    with pytest.raises(OpenGWASError, match="OPENGWAS_JWT"):
        client.gwasinfo(use_cache=False)


def test_open_gwas_client_reports_allowance_exhaustion():
    client = OpenGWASClient(
        jwt="test-token",
        session=FakeSession(
            [None],
            status_code=429,
            headers={
                "Retry-After": "60",
                "X-Allowance-Remaining": "0",
            },
        ),
    )

    with pytest.raises(OpenGWASError, match="Retry after 60 seconds"):
        client.gwasinfo(use_cache=False)

    assert client.last_allowance_headers == {
        "retry-after": "60",
        "x-allowance-remaining": "0",
    }


def test_open_gwas_client_blocks_requests_after_allowance_exhaustion():
    session = FakeSession(
        [None, {"ieu-a-2": {"trait": "Body mass index"}}],
        status_code=429,
        headers={"Retry-After": "60"},
    )
    client = OpenGWASClient(jwt="test-token", session=session)

    with pytest.raises(OpenGWASError, match="429 Too Many Requests"):
        client.gwasinfo(use_cache=False)
    with pytest.raises(OpenGWASError, match="blocking another request"):
        client.gwasinfo(use_cache=False)

    assert len(session.calls) == 1


def test_open_gwas_client_retries_transient_provider_errors(monkeypatch):
    session = SequencedSession(
        [
            FakeResponse(None, status_code=503),
            FakeResponse({"ieu-a-2": {"trait": "Body mass index"}}),
        ]
    )
    sleeps = []
    monkeypatch.setattr(opengwas.time, "sleep", sleeps.append)
    client = OpenGWASClient(
        session=session,
        retries=2,
        retry_backoff_seconds=0.25,
    )

    rows = client.gwasinfo(use_cache=False)

    assert rows[0]["id"] == "ieu-a-2"
    assert len(session.calls) == 2
    assert sleeps == [0.25]


def test_open_gwas_client_reads_reliability_settings_from_config():
    client = OpenGWASClient.from_config(
        {
            "gwas": {
                "cache_api_responses": False,
                "retries": 5,
                "retry_backoff_seconds": 0.4,
                "min_request_interval_seconds": 0.2,
            }
        },
        session=FakeSession([]),
    )

    assert client.retries == 5
    assert client.retry_backoff_seconds == 0.4
    assert client.min_request_interval_seconds == 0.2


def test_gwas_snp_association_from_metadata_maps_opengwas_fields():
    association = gwas_snp_association_from_metadata(
        {
            "id": "ieu-a-2",
            "rsid": "rs1",
            "ea": "a",
            "nea": "g",
            "beta": "0.1",
            "se": "0.02",
            "p": "1e-8",
            "eaf": "0.45",
            "chr": "1",
            "position": "12345",
        }
    )

    assert association.provider_dataset_id == "ieu-a-2"
    assert association.snp == "rs1"
    assert association.effect_allele == "A"
    assert association.other_allele == "G"
    assert association.beta == 0.1
    assert association.standard_error == 0.02
    assert association.p_value == 1e-8
    assert association.effect_allele_frequency == 0.45
    assert association.chromosome == "1"
    assert association.position == 12345


def test_open_gwas_client_fetches_top_hits_associations_and_clumping():
    session = FakeSession(
        [
            [
                {
                    "id": "ieu-a-2",
                    "rsid": "rs1",
                    "ea": "A",
                    "nea": "G",
                    "beta": 0.1,
                    "se": 0.02,
                    "p": 1e-8,
                }
            ],
            {
                "data": [
                    {
                        "id": "ieu-b-1",
                        "rsid": "rs1",
                        "ea": "G",
                        "nea": "A",
                        "beta": -0.2,
                        "se": 0.05,
                        "pval": 0.001,
                    }
                ]
            },
            [{"rsid": "rs1"}],
        ]
    )
    client = OpenGWASClient(jwt="test-token", session=session)

    top_hits = client.fetch_top_hits("ieu-a-2", use_cache=False)
    associations = client.fetch_associations(["rs1"], "ieu-b-1", use_cache=False)
    clumped = client.clump_variants(["rs1", "rs2"], [1e-8, 1e-6], use_cache=False)

    assert top_hits[0].snp == "rs1"
    assert associations[0].provider_dataset_id == "ieu-b-1"
    assert associations[0].beta == -0.2
    assert clumped == ["rs1"]
    assert [call["method"] for call in session.calls] == ["post", "post", "post"]
    assert session.calls[0]["url"] == "https://api.opengwas.io/api/tophits"
    assert session.calls[1]["url"] == "https://api.opengwas.io/api/associations"
    assert session.calls[2]["url"] == "https://api.opengwas.io/api/ld/clump"
    assert session.calls[1]["params"] is None
    assert session.calls[1]["json"]["variant"] == ["rs1"]


def test_open_gwas_client_batches_association_requests():
    session = FakeSession(
        [
            {
                "data": [
                    {
                        "id": "ieu-b-1",
                        "rsid": "rs1",
                        "ea": "A",
                        "nea": "G",
                        "beta": 0.1,
                        "se": 0.02,
                        "p": 0.001,
                    },
                    {
                        "id": "ieu-b-1",
                        "rsid": "rs2",
                        "ea": "C",
                        "nea": "T",
                        "beta": 0.2,
                        "se": 0.03,
                        "p": 0.002,
                    },
                ]
            },
            {
                "data": [
                    {
                        "id": "ieu-b-1",
                        "rsid": "rs3",
                        "ea": "G",
                        "nea": "A",
                        "beta": 0.3,
                        "se": 0.04,
                        "p": 0.003,
                    }
                ]
            },
        ]
    )
    client = OpenGWASClient(
        jwt="test-token",
        association_batch_size=2,
        session=session,
    )

    associations = client.fetch_associations(
        ["rs1", "rs2", "rs3", "rs2", ""],
        "ieu-b-1",
        use_cache=False,
    )

    assert [association.snp for association in associations] == ["rs1", "rs2", "rs3"]
    assert [call["method"] for call in session.calls] == ["post", "post"]
    assert session.calls[0]["params"] is None
    assert session.calls[0]["json"]["variant"] == ["rs1", "rs2"]
    assert session.calls[1]["json"]["variant"] == ["rs3"]


def test_normalize_record_payload_and_clumped_rsids_accept_mapping_payloads():
    payload = {"data": [{"rsid": "rs1"}, {"rsid": "rs2"}]}

    assert normalize_opengwas_record_payload(payload) == [
        {"rsid": "rs1"},
        {"rsid": "rs2"},
    ]
    assert clumped_rsids_from_payload(payload) == ["rs1", "rs2"]


class FakeResponse:
    def __init__(
        self,
        payload,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ):
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"status {self.status_code}")


class FakeSession:
    def __init__(
        self,
        payloads,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ):
        self.payloads = list(payloads)
        self.status_code = status_code
        self.headers = headers or {}
        self.calls = []

    def get(self, url, *, headers=None, timeout=None):
        self.calls.append(
            {
                "method": "get",
                "url": url,
                "headers": headers,
                "params": None,
                "timeout": timeout,
            }
        )
        payload = self.payloads.pop(0)
        return FakeResponse(payload, self.status_code, self.headers)

    def post(self, url, *, headers=None, params=None, json=None, timeout=None):
        self.calls.append(
            {
                "method": "post",
                "url": url,
                "headers": headers,
                "params": params,
                "json": json,
                "timeout": timeout,
            }
        )
        payload = self.payloads.pop(0)
        return FakeResponse(payload, self.status_code, self.headers)


class SequencedSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, *, headers=None, timeout=None):
        self.calls.append({"method": "get", "url": url})
        return self.responses.pop(0)

    def post(self, url, *, headers=None, params=None, json=None, timeout=None):
        self.calls.append({"method": "post", "url": url})
        return self.responses.pop(0)
