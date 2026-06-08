from __future__ import annotations

from mr_analysis.models import GWASDataset
from mr_analysis.trait_matching import (
    TraitMatchTarget,
    find_gwas_trait_candidates,
    generate_trait_queries,
    score_gwas_trait_candidate,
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
