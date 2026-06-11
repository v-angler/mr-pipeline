from __future__ import annotations

from ai.models import AIResponse
from mr_analysis.models import GWASDataset
from mr_analysis.trait_matching import (
    TraitMatchTarget,
    score_gwas_trait_candidate,
)
from mr_analysis.trait_reviewer import review_gwas_trait_candidates


def test_review_gwas_trait_candidates_selects_valid_ai_choice():
    target = TraitMatchTarget(
        role="outcome",
        entity_text="uric acid dysregulation",
        normalized_name="serum urate",
        evidence_text="Probiotic interventions improve uric acid dysregulation.",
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
            _dataset("ieu-b-5137", "Urate", 440466),
            query="urate",
            population="EUR",
        ),
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["ieu-b-5137", "ieu-a-1"],
            "confidence": 0.93,
            "reasoning_summary": "Both are matching urate datasets.",
            "rejected_candidate_ids": [],
            "retry_queries": [],
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is not None
    assert selection.selection_method == "ai"
    assert selection.match_status == "selected"
    assert selection.candidate is not None
    assert selection.candidate.dataset.provider_dataset_id == "ieu-b-5137"
    assert [
        candidate.dataset.provider_dataset_id
        for candidate in selection.accepted_candidates
    ] == ["ieu-b-5137", "ieu-a-1"]
    assert selection.confidence == 0.93
    assert selection.rejected_candidate_ids == []
    assert ai_client.requests[0].task_type == "gwas_trait_matching"
    assert ai_client.requests[0].metadata == {
        "role": "outcome",
        "candidate_count": 2,
    }


def test_review_gwas_trait_candidates_uses_preferred_candidate_for_current_run():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-1", "Urate", 1000),
            query="urate",
            population="EUR",
        ),
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-b-5137", "Urate", 440466),
            query="urate",
            population="EUR",
        ),
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["ieu-a-1", "ieu-b-5137"],
            "preferred_gwas_id": "ieu-b-5137",
            "confidence": 0.9,
            "reasoning_summary": "Both candidates match.",
            "preferred_reasoning_summary": "ieu-b-5137 has the largest sample size.",
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is not None
    assert selection.candidate is candidates[1]
    assert selection.accepted_candidates == candidates
    assert (
        selection.preferred_reasoning_summary
        == "ieu-b-5137 has the largest sample size."
    )


def test_review_gwas_trait_candidates_accepts_no_match_with_retry_queries():
    target = TraitMatchTarget(role="exposure", entity_text="gut microbiota")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-2", "Body mass index", 200000),
            query="gut microbiota",
            population="EUR",
        )
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "no_match",
            "confidence": 0.86,
            "reasoning_summary": "BMI does not represent gut microbiota.",
            "retry_queries": ["gut microbiome", "intestinal microbiome"],
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is not None
    assert selection.match_status == "no_match"
    assert selection.candidate is None
    assert selection.accepted_candidates == []
    assert selection.retry_queries == ["gut microbiome", "intestinal microbiome"]


def test_review_gwas_trait_candidates_rejects_selected_weak_candidates():
    target = TraitMatchTarget(role="exposure", entity_text="结婚")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset(
                "ukb-b-14624",
                "Illness, injury, bereavement, stress in last 2 years: "
                "Marital separation/divorce",
                459742,
            ),
            query="marital status",
            population="EUR",
        )
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["ukb-b-14624"],
            "preferred_gwas_id": "ukb-b-14624",
            "confidence": 1.0,
            "reasoning_summary": "Candidate relates to marital status.",
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is not None
    assert selection.match_status == "no_match"
    assert selection.candidate is None
    assert selection.accepted_candidates == []
    assert selection.rejected_candidate_ids == ["ukb-b-14624"]
    assert "below the local candidate threshold" in selection.reasoning_summary


def test_review_gwas_trait_candidates_rejects_invalid_selected_id():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-b-5137", "Urate", 440466),
            query="urate",
            population="EUR",
        )
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["missing-id"],
            "confidence": 0.9,
            "reasoning_summary": "Invalid id.",
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is None


def test_review_gwas_trait_candidates_uses_first_accepted_candidate_without_preferred_id():
    target = TraitMatchTarget(role="outcome", entity_text="serum urate")
    candidates = [
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-a-1", "Urate", 1000),
            query="urate",
            population="EUR",
        ),
        score_gwas_trait_candidate(
            target,
            _dataset("ieu-b-5137", "Urate", 440466),
            query="urate",
            population="EUR",
        ),
    ]
    ai_client = FakeAIClient(
        {
            "match_status": "selected",
            "accepted_gwas_ids": ["ieu-a-1", "ieu-b-5137"],
            "confidence": 0.9,
            "reasoning_summary": "Both candidates match.",
        }
    )

    selection = review_gwas_trait_candidates(
        target,
        candidates,
        config=_ai_config(),
        ai_client=ai_client,
    )

    assert selection is not None
    assert selection.candidate is candidates[0]
    assert selection.accepted_candidates == candidates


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
