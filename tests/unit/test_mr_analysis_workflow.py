from __future__ import annotations

import json
import sqlite3

import pytest

from mr_analysis import GWASDataset, TraitMatchTarget, run_mr_analysis
from mr_analysis.database import initialize_mr_schema


def test_run_mr_analysis_returns_trait_candidates_without_persistence():
    search_client = FakeTraitSearchClient(
        {
            "gut microbiota": [_dataset("ieu-a-1", "Gut microbiome", 100000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
            "urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="gut microbiota"),
        outcome=TraitMatchTarget(
            role="outcome",
            entity_text="uric acid dysregulation",
            normalized_name="serum urate",
        ),
        search_client=search_client,
        max_candidates=5,
        population="EUR",
    )

    assert result.status == "trait_candidates_found"
    assert result.mr_run_id is None
    assert result.exposure.queries == ["gut microbiota"]
    assert result.outcome.queries == [
        "serum urate",
        "uric acid dysregulation",
        "urate",
        "uric acid",
    ]
    assert result.outcome.selected_candidate is not None
    assert result.outcome.selected_candidate.dataset.provider_dataset_id == "ieu-b-5137"


def test_run_mr_analysis_can_persist_current_top_trait_matches():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
            "urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )

    result = run_mr_analysis(
        relation_id=7,
        connection=connection,
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(
            role="outcome",
            entity_text="uric acid dysregulation",
            normalized_name="serum urate",
        ),
        search_client=search_client,
        config={"gwas": {"population": "EUR"}},
        persist=True,
    )

    run_row = connection.execute(
        "SELECT id, relation_id, status, config_json FROM mr_runs"
    ).fetchone()
    selection_rows = connection.execute("""
        SELECT
            role,
            match_status,
            confidence,
            query_json,
            gwas_datasets.provider_dataset_id
        FROM mr_gwas_dataset_selections
        JOIN gwas_datasets
            ON gwas_datasets.id = mr_gwas_dataset_selections.gwas_dataset_id
        ORDER BY role
        """).fetchall()

    assert result.mr_run_id == run_row[0]
    assert run_row[1:3] == (7, "created")
    assert json.loads(run_row[3])["mr_analysis_stage"] == "trait_matching"
    assert selection_rows[0][:2] == ("exposure", "candidate")
    assert selection_rows[0][4] == "ieu-a-2"
    assert selection_rows[1][:2] == ("outcome", "candidate")
    assert selection_rows[1][4] == "ieu-b-5137"
    assert json.loads(selection_rows[1][3])["selected_query"] == "urate"


def test_run_mr_analysis_requires_connection_and_relation_id_when_persisting():
    target = TraitMatchTarget(role="exposure", entity_text="body mass index")
    search_client = FakeTraitSearchClient({})

    with pytest.raises(ValueError, match="connection is required"):
        run_mr_analysis(
            exposure=target,
            outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
            search_client=search_client,
            relation_id=1,
            persist=True,
        )

    with pytest.raises(ValueError, match="relation_id is required"):
        run_mr_analysis(
            exposure=target,
            outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
            search_client=search_client,
            connection=sqlite3.connect(":memory:"),
            persist=True,
        )


class FakeTraitSearchClient:
    def __init__(self, results_by_query):
        self.results_by_query = results_by_query

    def search_traits(
        self,
        query,
        *,
        max_results=20,
        population=None,
        use_cache=True,
    ):
        return self.results_by_query.get(query, [])[:max_results]


def _dataset(
    provider_dataset_id: str,
    trait_name: str,
    sample_size: int,
    population: str = "European",
) -> GWASDataset:
    return GWASDataset(
        provider="opengwas",
        provider_dataset_id=provider_dataset_id,
        trait_name=trait_name,
        population=population,
        sample_size=sample_size,
    )
