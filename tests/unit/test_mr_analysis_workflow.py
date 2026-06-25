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
    assert [search.query for search in result.outcome.query_searches] == [
        "serum urate",
        "uric acid dysregulation",
        "urate",
        "uric acid",
    ]
    assert result.outcome.query_searches[0].stage == "initial"
    assert result.outcome.query_searches[0].candidates[0].dataset.provider_dataset_id == (
        "ieu-b-5137"
    )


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


def test_run_mr_analysis_can_persist_manual_trait_matches():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )

    result = run_mr_analysis(
        connection=connection,
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
        search_client=search_client,
        persist=True,
    )

    run_row = connection.execute(
        "SELECT id, relation_id, config_json FROM mr_runs"
    ).fetchone()

    assert result.mr_run_id == run_row[0]
    assert run_row[1] is None
    config = json.loads(run_row[2])
    assert config["input"]["source_type"] == "manual"
    assert config["input"]["exposure"]["entity_text"] == "body mass index"
    assert config["input"]["outcome"]["entity_text"] == "serum urate"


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


def test_run_mr_analysis_uses_ai_generated_trait_queries():
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum uric acid": [_dataset("ieu-b-5137", "Serum uric acid", 440466)],
        }
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "queries": ["body mass index"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.95,
                "reasoning_summary": "BMI is the standard GWAS trait label.",
            },
            {
                "queries": ["serum uric acid"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.9,
                "reasoning_summary": "Serum uric acid is a measurable GWAS trait.",
            },
        ]
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(
            role="outcome",
            entity_text="uric acid dysregulation",
        ),
        search_client=search_client,
        ai_client=ai_client,
        config=_ai_query_config(max_refinement_rounds=0),
    )

    assert result.status == "trait_datasets_selected"
    assert result.outcome.queries[:2] == [
        "serum uric acid",
        "uric acid dysregulation",
    ]
    assert result.outcome.query_generation is not None
    assert result.outcome.query_generation.generation_method == "ai"
    assert [search.query for search in result.outcome.query_searches] == [
        "serum uric acid",
        "uric acid dysregulation",
    ]
    assert result.outcome.selected_candidate is not None
    assert result.outcome.selected_candidate.dataset.provider_dataset_id == "ieu-b-5137"
    assert [request.task_type for request in ai_client.requests] == [
        "gwas_query_generation",
        "gwas_query_generation",
    ]


def test_run_mr_analysis_limits_generated_queries():
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "queries": [
                    "body mass index",
                    "BMI",
                    "adiposity",
                    "obesity",
                    "body weight",
                    "body size",
                ],
                "broad_queries": ["anthropometry"],
                "excluded_queries": [],
                "confidence": 0.9,
                "reasoning_summary": "Many possible phenotype labels.",
            },
            {
                "queries": ["serum urate"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.9,
                "reasoning_summary": "Standard phenotype label.",
            },
        ]
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
        search_client=search_client,
        ai_client=ai_client,
        config=_ai_query_config(max_refinement_rounds=0, max_generated_queries=5),
    )

    assert result.status == "trait_datasets_selected"
    assert result.exposure.queries == [
        "body mass index",
        "BMI",
        "adiposity",
        "obesity",
        "body weight",
    ]
    assert "body size" not in result.exposure.queries
    assert "anthropometry" not in result.exposure.queries
    assert search_client.queries[:5] == result.exposure.queries


def test_run_mr_analysis_refines_queries_after_missing_candidates():
    search_client = FakeTraitSearchClient(
        {
            "gut microbiota abundance": [
                _dataset("ebi-a-1", "Gut microbiota abundance", 14306)
            ],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "queries": ["gastrointestinal microbiome"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.7,
                "reasoning_summary": "Use the normalized ontology label first.",
            },
            {
                "retry_status": "retry",
                "queries": ["gut microbiota abundance"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.85,
                "reasoning_summary": "OpenGWAS microbiome traits are often abundance traits.",
            },
            {
                "queries": ["serum urate"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.95,
                "reasoning_summary": "Serum urate is the standard GWAS label.",
            },
        ]
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(
            role="exposure",
            entity_text="gut microbiota",
            normalized_name="Gastrointestinal Microbiome",
        ),
        outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
        search_client=search_client,
        ai_client=ai_client,
        config=_ai_query_config(max_refinement_rounds=1),
    )

    assert result.status == "trait_datasets_selected"
    assert result.exposure.queries == [
        "gastrointestinal microbiome",
        "gut microbiota",
        "gut microbiota abundance",
    ]
    assert len(result.exposure.query_refinements) == 1
    assert result.exposure.query_refinements[0].generation_method == "ai_refinement"
    assert [
        (search.stage, search.refinement_round, search.query, len(search.candidates))
        for search in result.exposure.query_searches
    ] == [
        ("initial", None, "gastrointestinal microbiome", 0),
        ("initial", None, "gut microbiota", 0),
        ("refinement", 1, "gut microbiota abundance", 1),
    ]
    assert [
        selection.match_status for selection in result.exposure.selection_attempts
    ] == ["no_match", "selected"]
    assert result.exposure.selected_candidate is not None
    assert result.exposure.selected_candidate.dataset.provider_dataset_id == "ebi-a-1"
    assert [request.task_type for request in ai_client.requests] == [
        "gwas_query_generation",
        "gwas_query_refinement",
        "gwas_query_generation",
    ]


def test_run_mr_analysis_does_not_select_ai_accepted_weak_candidates():
    search_client = FakeTraitSearchClient(
        {
            "结婚": [],
            "marital status": [
                _dataset(
                    "ukb-b-14624",
                    "Illness, injury, bereavement, stress in last 2 years: "
                    "Marital separation/divorce",
                    459742,
                )
            ],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "queries": ["结婚"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.7,
                "reasoning_summary": "Use the source term first.",
            },
            {
                "retry_status": "retry",
                "queries": ["marital status"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.6,
                "reasoning_summary": "Retry with English translation.",
            },
            {
                "match_status": "selected",
                "accepted_gwas_ids": ["ukb-b-14624"],
                "preferred_gwas_id": "ukb-b-14624",
                "confidence": 1.0,
                "reasoning_summary": "Candidate relates to marital status.",
            },
            {
                "queries": ["serum urate"],
                "broad_queries": [],
                "excluded_queries": [],
                "confidence": 0.9,
                "reasoning_summary": "Standard phenotype label.",
            },
            {
                "match_status": "selected",
                "accepted_gwas_ids": ["ieu-b-5137"],
                "preferred_gwas_id": "ieu-b-5137",
                "confidence": 0.95,
                "reasoning_summary": "Urate matches serum urate.",
            },
        ]
    )

    result = run_mr_analysis(
        exposure=TraitMatchTarget(role="exposure", entity_text="结婚"),
        outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
        search_client=search_client,
        ai_client=ai_client,
        config=_ai_query_config(
            max_refinement_rounds=1,
            include_trait_matching=True,
        ),
    )

    assert result.status == "no_trait_match"
    assert result.exposure.selected_candidate is None
    assert result.exposure.selection is not None
    assert result.exposure.selection.match_status == "no_match"
    assert result.exposure.selection.rejected_candidate_ids == ["ukb-b-14624"]
    assert "below the local candidate threshold" in (
        result.exposure.selection.reasoning_summary
    )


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


def test_run_mr_analysis_requires_connection_when_persisting():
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


def test_run_mr_analysis_marks_unexpected_estimation_errors_failed():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)
    search_client = FakeTraitSearchClient(
        {
            "body mass index": [_dataset("ieu-a-2", "Body mass index", 200000)],
            "serum urate": [_dataset("ieu-b-5137", "Urate", 440466)],
        }
    )

    class FailingAnalysisClient(FakeAnalysisClient):
        def fetch_top_hits(self, dataset_id, **kwargs):
            raise RuntimeError("OpenGWAS returned 401 Unauthorized")

    result = run_mr_analysis(
        relation_id=11,
        connection=connection,
        exposure=TraitMatchTarget(role="exposure", entity_text="body mass index"),
        outcome=TraitMatchTarget(role="outcome", entity_text="serum urate"),
        search_client=search_client,
        analysis_client=FailingAnalysisClient(top_hits=[], associations=[]),
        config={
            "gwas": {"population": "EUR"},
            "mr": {
                "instrument_p_value_threshold": 5e-8,
                "min_instruments": 3,
                "clump": {"enabled": True, "r2": 0.001, "kb": 5000},
            },
        },
        persist=True,
        run_methods=True,
    )

    run = load_mr_run(connection, result.mr_run_id)
    assert result.status == "failed"
    assert result.failure_reason == "mr_analysis_error"
    assert result.failure_message == "OpenGWAS returned 401 Unauthorized"
    assert run is not None
    assert run.status == "failed"
    assert run.failure_reason == "mr_analysis_error"


class FakeTraitSearchClient:
    def __init__(self, results_by_query):
        self.results_by_query = results_by_query
        self.populations = []
        self.queries = []

    def search_traits(
        self,
        query,
        *,
        max_results=20,
        population=None,
        use_cache=True,
    ):
        self.populations.append(population)
        self.queries.append(query)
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


class FakeQueuedAIClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        parsed_json = self.responses.pop(0)
        return AIResponse(
            task_type=request.task_type,
            content="",
            parsed_json=parsed_json,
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


def _ai_query_config(
    max_refinement_rounds,
    max_generated_queries=None,
    include_trait_matching=False,
):
    prompt_config = {
        "version": "test_v1",
        "system": "Task instructions.",
        "user_template": "PAYLOAD_JSON:\n{payload_json}",
    }
    trait_search = {
        "max_refinement_rounds": max_refinement_rounds,
    }
    if max_generated_queries is not None:
        trait_search["max_generated_queries"] = max_generated_queries
    return {
        "ai": {
            "tasks": {
                "gwas_query_generation": {"prompt": prompt_config},
                "gwas_query_refinement": {"prompt": prompt_config},
                **(
                    {"gwas_trait_matching": {"prompt": prompt_config}}
                    if include_trait_matching
                    else {}
                ),
            }
        },
        "gwas": {
            "trait_search": trait_search,
        },
    }
