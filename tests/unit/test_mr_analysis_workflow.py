from __future__ import annotations

import json
import sqlite3

import pytest

from ai.models import AIResponse
from mr_analysis import (
    GWASDataset,
    GWASSNPAssociation,
    TraitMatchTarget,
    load_mr_run,
    run_mr_analysis,
)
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

    assert result.status == "trait_datasets_selected"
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
    assert selection_rows[0][:2] == ("exposure", "selected")
    assert selection_rows[0][4] == "ieu-a-2"
    assert selection_rows[1][:2] == ("outcome", "selected")
    assert selection_rows[1][4] == "ieu-b-5137"
    assert json.loads(selection_rows[1][3])["selected_query"] == "urate"


def test_run_mr_analysis_does_not_apply_default_population_to_trait_matching():
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "standing height": [_dataset("ieu-a-89", "Standing height", 300000)],
        }
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(role="outcome", entity_text="standing height"),
        search_client=search_client,
        config={"gwas": {"population": "EUR"}},
    )

    assert result.status == "trait_datasets_selected"
    assert search_client.populations == [None, None]


def test_run_mr_analysis_stops_when_ai_trait_match_is_uncertain():
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
            "urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )
    ai_client = FakeAIClient(
        {
            "match_status": "uncertain",
            "accepted_gwas_ids": ["ieu-a-2"],
            "confidence": 0.52,
            "reasoning_summary": "Candidate is plausible but not reliable enough.",
            "retry_queries": ["body mass"],
        }
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(
            role="outcome",
            entity_text="uric acid dysregulation",
            normalized_name="serum urate",
        ),
        search_client=search_client,
        ai_client=ai_client,
        config=_ai_config(),
        population="EUR",
    )

    assert result.status == "uncertain_trait_match"
    assert result.exposure.selection is not None
    assert result.exposure.selection.match_status == "uncertain"
    assert result.exposure.selection.retry_queries == ["body mass"]
    assert result.exposure.selected_candidate is None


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


def test_run_mr_analysis_can_run_full_mr_estimation_stage():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
            "urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )
    analysis_client = FakeAnalysisClient(
        top_hits=[
            _association("ieu-a-2", "rs1", "A", "G", beta=0.1),
            _association("ieu-a-2", "rs2", "C", "T", beta=0.2),
            _association("ieu-a-2", "rs3", "G", "A", beta=0.3),
        ],
        associations=[
            _association("ieu-b-5137", "rs1", "A", "G", beta=0.2, se=0.05),
            _association("ieu-b-5137", "rs2", "C", "T", beta=0.4, se=0.05),
            _association("ieu-b-5137", "rs3", "G", "A", beta=0.6, se=0.05),
        ],
    )

    result = run_mr_analysis(
        relation_id=11,
        connection=connection,
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(
            role="outcome",
            entity_text="uric acid dysregulation",
            normalized_name="serum urate",
        ),
        search_client=search_client,
        analysis_client=analysis_client,
        config={
            "gwas": {"population": "EUR"},
            "mr": {
                "methods": ["ivw"],
                "instrument_p_value_threshold": 5e-8,
                "min_instruments": 3,
                "clump": {"enabled": True, "r2": 0.001, "kb": 5000},
                "harmonization": {"remove_palindromic": False},
            },
        },
        persist=True,
        run_methods=True,
    )

    run = load_mr_run(connection, result.mr_run_id)
    result_row = connection.execute(
        "SELECT method_name, estimate, snp_count FROM mr_results"
    ).fetchone()
    instrument_count = connection.execute(
        "SELECT COUNT(*) FROM mr_instruments"
    ).fetchone()[0]
    harmonized_count = connection.execute(
        "SELECT COUNT(*) FROM mr_harmonized_snps WHERE harmonization_status = 'retained'"
    ).fetchone()[0]

    assert result.status == "completed"
    assert run is not None
    assert run.status == "completed"
    assert run.instrument_count == 3
    assert run.harmonized_snp_count == 3
    assert instrument_count == 3
    assert harmonized_count == 3
    assert result_row == ("IVW", 2.0, 3)


class FakeTraitSearchClient:
    def __init__(self, results_by_query):
        self.results_by_query = results_by_query
        self.populations = []

    def search_traits(
        self,
        query,
        *,
        max_results=20,
        population=None,
        use_cache=True,
    ):
        self.populations.append(population)
        return self.results_by_query.get(query, [])[:max_results]


class FakeAnalysisClient:
    def __init__(self, *, top_hits, associations):
        self.top_hits = top_hits
        self.associations = associations

    def fetch_top_hits(self, dataset_id, **kwargs):
        return self.top_hits

    def clump_variants(self, variants, p_values, **kwargs):
        return variants

    def fetch_associations(self, variants, dataset_id, **kwargs):
        return self.associations


class FakeAIClient:
    def __init__(self, parsed_json):
        self.parsed_json = parsed_json

    def generate(self, request):
        return AIResponse(
            task_type=request.task_type,
            content="",
            parsed_json=self.parsed_json,
            provider="fake",
            model="fake",
        )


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


def _association(
    provider_dataset_id: str,
    snp: str,
    effect_allele: str,
    other_allele: str,
    *,
    beta: float,
    se: float = 0.02,
    p: float = 1e-8,
) -> GWASSNPAssociation:
    return GWASSNPAssociation(
        provider_dataset_id=provider_dataset_id,
        snp=snp,
        effect_allele=effect_allele,
        other_allele=other_allele,
        beta=beta,
        standard_error=se,
        p_value=p,
    )


def _ai_config():
    return {
        "ai": {
            "tasks": {
                "gwas_trait_matching": {
                    "prompt": {
                        "version": "gwas_trait_matching_v1",
                        "system": "Task instructions.",
                        "user_template": "PAYLOAD_JSON:\n{payload_json}",
                    }
                }
            }
        }
    }
