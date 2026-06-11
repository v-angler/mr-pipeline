from __future__ import annotations

from ai.models import AIResponse
from mr_analysis.models import GWASDataset
from mr_analysis.trait_matching import (
    TraitMatchTarget,
    find_gwas_trait_candidates,
    generate_trait_queries,
    score_gwas_trait_candidate,
    select_gwas_trait_candidate,
)


def test_generate_trait_queries_prefers_normalized_name_and_adds_variants():
    target = TraitMatchTarget(
        role="outcome",
        entity_text="uric acid dysregulation",
        normalized_name="serum urate",
    )

    queries = generate_trait_queries(target)

    assert queries == [
        "serum urate",
        "uric acid dysregulation",
        "urate",
        "uric acid",
    ]


def test_find_gwas_trait_candidates_merges_queries_by_dataset_id():
    target = TraitMatchTarget(
        role="outcome",
        entity_text="uric acid dysregulation",
        normalized_name="serum urate",
    )
    search_client = FakeTraitSearchClient(
        {
            "serum urate": [
                _dataset("ieu-a-1", "Urate", 1000),
                _dataset("ieu-a-2", "Serum urate levels", 2000),
            ],
            "urate": [
                _dataset("ieu-a-1", "Urate", 1000),
                _dataset("ieu-a-3", "Urate", 3000),
            ],
            "uric acid": [_dataset("ieu-a-4", "Uric acid", 500)],
        }
    )

    candidates = find_gwas_trait_candidates(
        target,
        search_client,
        max_candidates=3,
        population="EUR",
    )

    assert [candidate.dataset.provider_dataset_id for candidate in candidates] == [
        "ieu-a-3",
        "ieu-a-1",
        "ieu-a-4",
    ]
    assert search_client.queries[:4] == [
        "serum urate",
        "uric acid dysregulation",
        "urate",
        "uric acid",
    ]
    assert candidates[0].query == "urate"


def test_find_gwas_trait_candidates_allows_unlimited_merged_candidates():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")
    search_client = FakeTraitSearchClient(
        {
            "serum urate": [
                _dataset("ieu-a-1", "Serum urate", 1000),
                _dataset("ieu-a-2", "Urate", 2000),
            ]
        }
    )

    candidates = find_gwas_trait_candidates(
        target,
        search_client,
        max_candidates=0,
        population="EUR",
    )

    assert [candidate.dataset.provider_dataset_id for candidate in candidates] == [
        "ieu-a-1",
        "ieu-a-2",
    ]


def test_score_gwas_trait_candidate_marks_weak_text_overlap():
    target = TraitMatchTarget(
        role="exposure",
        entity_text="gut microbiota",
        normalized_name="Gastrointestinal Microbiome",
    )
    candidate = score_gwas_trait_candidate(
        target,
        _dataset("ieu-a-9", "Body mass index", 100000),
        query="gut microbiota",
        population="EUR",
    )

    assert candidate.match_status == "weak_candidate"
    assert candidate.score < 50


def test_score_gwas_trait_candidate_uses_population_and_sample_size():
    target = TraitMatchTarget(
        role="outcome",
        entity_text="serum urate",
        normalized_name="serum urate",
    )

    candidate = score_gwas_trait_candidate(
        target,
        _dataset("ieu-b-5137", "Urate", 440466, population="European"),
        query="urate",
        population="EUR",
    )

    assert candidate.match_status == "candidate"
    assert candidate.score > 100
    assert "population match: EUR" in candidate.reasons
    assert "sample size available" in candidate.reasons


def test_score_gwas_trait_candidate_does_not_match_short_substrings():
    target = TraitMatchTarget(role="outcome", entity_text="uric acid production")

    candidate = score_gwas_trait_candidate(
        target,
        _dataset("prot-c-3043_49_2", "ON", 100000),
        query="uric acid production",
    )

    assert candidate.match_status == "weak_candidate"
    assert candidate.score < 50
    assert not any("substring trait match" in reason for reason in candidate.reasons)


def test_score_gwas_trait_candidate_uses_configured_weights():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")

    candidate = score_gwas_trait_candidate(
        target,
        _dataset("ieu-b-5137", "Serum urate", 440466, population="European"),
        query="serum urate",
        population="EUR",
        scoring_config={
            "exact_match": 50.0,
            "candidate_threshold": 70.0,
            "population_match_bonus": 10.0,
            "sample_size_bonus_max": 1.0,
            "sample_size_bonus_divisor": 100000.0,
        },
    )

    assert candidate.score == 61.0
    assert candidate.match_status == "weak_candidate"


def test_select_gwas_trait_candidate_uses_ai_selection_when_available():
    target = TraitMatchTarget(
        role="outcome",
        entity_text="uric acid dysregulation",
        normalized_name="serum urate",
    )
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-1", "Urate", 1000),
            query="urate",
            population="EUR",
        ),
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-2", "Serum urate", 2000),
            query="serum urate",
            population="EUR",
        ),
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["ieu-a-2", "ieu-a-1"],
            "preferred_gwas_id": "ieu-a-1",
            "confidence": 0.91,
            "reasoning_summary": "Both candidates match.",
            "preferred_reasoning_summary": "ieu-a-1 has cleaner metadata.",
            "rejected_candidate_ids": [],
        }
    )

    selection = select_gwas_trait_candidate(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection.selection_method == "ai"
    assert selection.match_status == "selected"
    assert selection.candidate is not None
    assert selection.candidate.dataset.provider_dataset_id == "ieu-a-1"
    assert [
        candidate.dataset.provider_dataset_id
        for candidate in selection.accepted_candidates
    ] == ["ieu-a-2", "ieu-a-1"]
    assert selection.confidence == 0.91
    assert selection.preferred_reasoning_summary == "ieu-a-1 has cleaner metadata."
    assert selection.rejected_candidate_ids == []
    assert ai_client.requests[0].task_type == "gwas_trait_matching"


def test_select_gwas_trait_candidate_falls_back_to_top_score_without_ai():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-1", "Serum urate", 1000),
            query="serum urate",
            population="EUR",
        )
    ]

    selection = select_gwas_trait_candidate(target, candidates)

    assert selection.selection_method == "score"
    assert selection.match_status == "selected"
    assert selection.candidate is candidates[0]


class FakeTraitSearchClient:
    def __init__(self, results_by_query):
        self.results_by_query = results_by_query
        self.queries = []

    def search_traits(
        self,
        query,
        *,
        max_results=20,
        population=None,
        use_cache=True,
    ):
        self.queries.append(query)
        return self.results_by_query.get(query, [])[:max_results]


class FakeAIClient:
    def __init__(self, parsed_json):
        self.parsed_json = parsed_json
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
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
