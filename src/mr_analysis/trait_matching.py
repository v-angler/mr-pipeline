"""GWAS trait candidate generation for MR analysis."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from ai.clients import AIClient

from .models import GWASDataset, GWASSelectionRole

DEFAULT_TRAIT_SCORING = {
    "exact_match": 100.0,
    "substring_match": 80.0,
    "candidate_threshold": 50.0,
    "population_match_bonus": 5.0,
    "sample_size_bonus_max": 5.0,
    "sample_size_bonus_divisor": 100000.0,
}


class TraitSearchClient(Protocol):
    """Minimal OpenGWAS-compatible client used by trait matching."""

    def search_traits(
        self,
        query: str,
        *,
        max_results: int = 20,
        population: str | None = None,
        use_cache: bool = True,
    ) -> list[GWASDataset]:
        """Search GWAS datasets for one text query."""


@dataclass(frozen=True)
class TraitMatchTarget:
    """One exposure or outcome trait that needs a GWAS dataset."""

    role: GWASSelectionRole
    entity_text: str
    normalized_name: str | None = None
    ontology_source: str | None = None
    ontology_id: str | None = None
    evidence_text: str | None = None


@dataclass
class GWASTraitCandidate:
    """One ranked GWAS dataset candidate for a trait target."""

    dataset: GWASDataset
    query: str
    score: float
    match_status: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class GWASTraitQuerySearch:
    """Candidate search results produced by one OpenGWAS query."""

    query: str
    candidates: list[GWASTraitCandidate] = field(default_factory=list)


@dataclass
class GWASTraitSelection:
    """Reviewed GWAS trait candidates for one target."""

    target: TraitMatchTarget
    candidate: GWASTraitCandidate | None
    match_status: str
    accepted_candidates: list[GWASTraitCandidate] = field(default_factory=list)
    confidence: float | None = None
    reasoning_summary: str | None = None
    preferred_reasoning_summary: str | None = None
    rejected_candidate_ids: list[str] = field(default_factory=list)
    retry_queries: list[str] = field(default_factory=list)
    selection_method: str = "score"


def generate_trait_queries(target: TraitMatchTarget) -> list[str]:
    """Generate lightweight non-AI OpenGWAS trait search queries."""
    queries = []
    for value in [target.normalized_name, target.entity_text]:
        if value:
            _append_unique(queries, value)

    for query in list(queries):
        for variant in _trait_query_variants(query):
            _append_unique(queries, variant)

    return queries


def find_gwas_trait_candidates(
    target: TraitMatchTarget,
    search_client: TraitSearchClient,
    *,
    queries: list[str] | None = None,
    max_candidates: int | None = 20,
    max_results_per_query: int | None = None,
    population: str | None = None,
    use_cache: bool = True,
    config: dict[str, Any] | None = None,
) -> list[GWASTraitCandidate]:
    """Search, merge, and rank GWAS dataset candidates for one trait target."""
    candidates, _ = find_gwas_trait_candidates_with_trace(
        target,
        search_client,
        queries=queries,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=config,
    )
    return candidates


def find_gwas_trait_candidates_with_trace(
    target: TraitMatchTarget,
    search_client: TraitSearchClient,
    *,
    queries: list[str] | None = None,
    max_candidates: int | None = 20,
    max_results_per_query: int | None = None,
    population: str | None = None,
    use_cache: bool = True,
    config: dict[str, Any] | None = None,
) -> tuple[list[GWASTraitCandidate], list[GWASTraitQuerySearch]]:
    """Search, merge, rank, and retain per-query GWAS candidate traces."""
    max_results = max_results_per_query or max_candidates or 20
    scoring_config = _trait_scoring_config(config)
    candidates_by_dataset_id: dict[str, GWASTraitCandidate] = {}
    query_searches = []

    for query in queries or generate_trait_queries(target):
        datasets = search_client.search_traits(
            query,
            max_results=max_results,
            population=population,
            use_cache=use_cache,
        )
        query_candidates = []
        for dataset in datasets:
            candidate = score_gwas_trait_candidate(
                target,
                dataset,
                query=query,
                population=population,
                scoring_config=scoring_config,
            )
            query_candidates.append(candidate)
            current = candidates_by_dataset_id.get(dataset.provider_dataset_id)
            if current is None or _candidate_sort_key(candidate) > _candidate_sort_key(
                current
            ):
                candidates_by_dataset_id[dataset.provider_dataset_id] = candidate
        query_candidates.sort(key=_candidate_sort_key, reverse=True)
        query_searches.append(
            GWASTraitQuerySearch(query=query, candidates=query_candidates)
        )

    candidates = list(candidates_by_dataset_id.values())
    candidates.sort(key=_candidate_sort_key, reverse=True)
    if max_candidates is None or max_candidates <= 0:
        return candidates, query_searches
    return candidates[:max_candidates], query_searches


def select_gwas_trait_candidate(
    target: TraitMatchTarget,
    candidates: list[GWASTraitCandidate],
    *,
    config: dict[str, Any] | None = None,
    ai_client: AIClient | None = None,
) -> GWASTraitSelection:
    """Select one GWAS candidate, using AI when configured and available."""
    if not candidates:
        return GWASTraitSelection(
            target=target,
            candidate=None,
            match_status="no_match",
            confidence=0.0,
            reasoning_summary="No GWAS trait candidates were found.",
        )

    if config is not None and ai_client is not None:
        from .trait_reviewer import review_gwas_trait_candidates

        try:
            ai_selection = review_gwas_trait_candidates(
                target,
                candidates,
                config=config,
                ai_client=ai_client,
            )
        except KeyError:
            ai_selection = None
        if ai_selection is not None:
            return ai_selection

    candidate = candidates[0]
    return GWASTraitSelection(
        target=target,
        candidate=candidate,
        match_status=(
            "selected" if candidate.match_status == "candidate" else "uncertain"
        ),
        accepted_candidates=[candidate],
        confidence=min(candidate.score / 100.0, 1.0),
        reasoning_summary="Selected highest-scoring rule-based GWAS trait candidate.",
        selection_method="score",
    )


def score_gwas_trait_candidate(
    target: TraitMatchTarget,
    dataset: GWASDataset,
    *,
    query: str,
    population: str | None = None,
    scoring_config: dict[str, Any] | None = None,
) -> GWASTraitCandidate:
    """Score one GWAS dataset against a target trait using text and metadata only."""
    scoring = _trait_scoring_config(scoring_config)
    score = 0.0
    reasons = []
    target_terms = [
        term for term in [target.normalized_name, target.entity_text, query] if term
    ]
    trait_text = _normalize_text(dataset.trait_name)

    for term in target_terms:
        term_text = _normalize_text(term)
        if not term_text or not trait_text:
            continue
        if term_text == trait_text:
            score = max(score, scoring["exact_match"])
            reasons.append(f"exact trait match: {term}")
        elif _safe_phrase_contains(term_text, trait_text):
            score = max(score, scoring["substring_match"])
            reasons.append(f"substring trait match: {term}")
        else:
            overlap_score = _token_overlap_score(term_text, trait_text)
            if overlap_score:
                score = max(score, overlap_score)
                reasons.append(f"token overlap: {term}")

    if population and _population_matches(population, dataset.population):
        score += scoring["population_match_bonus"]
        reasons.append(f"population match: {population}")

    if dataset.sample_size:
        score += min(
            scoring["sample_size_bonus_max"],
            dataset.sample_size / scoring["sample_size_bonus_divisor"],
        )
        reasons.append("sample size available")

    match_status = (
        "candidate" if score >= scoring["candidate_threshold"] else "weak_candidate"
    )
    return GWASTraitCandidate(
        dataset=dataset,
        query=query,
        score=score,
        match_status=match_status,
        reasons=_dedupe(reasons),
    )


def _trait_query_variants(query: str) -> list[str]:
    normalized = _normalize_text(query)
    variants = []

    serum_match = re.fullmatch(r"serum (.+)", normalized)
    if serum_match:
        variants.append(serum_match.group(1))

    if normalized == "uric acid":
        variants.append("urate")
    elif normalized == "urate":
        variants.append("uric acid")
    elif normalized == "serum urate":
        variants.extend(["urate", "uric acid"])

    return variants


def _trait_scoring_config(config: dict[str, Any] | None) -> dict[str, float]:
    if config is not None and "gwas" in config:
        raw_config = (
            config.get("gwas", {}).get("trait_search", {}).get("scoring", {})
        )
    else:
        raw_config = config or {}

    scoring = dict(DEFAULT_TRAIT_SCORING)
    for key in scoring:
        if key in raw_config and raw_config[key] is not None:
            scoring[key] = float(raw_config[key])

    if scoring["sample_size_bonus_divisor"] <= 0:
        scoring["sample_size_bonus_divisor"] = (
            DEFAULT_TRAIT_SCORING["sample_size_bonus_divisor"]
        )
    return scoring


def _candidate_sort_key(candidate: GWASTraitCandidate) -> tuple[float, int, str]:
    return (
        candidate.score,
        candidate.dataset.sample_size or 0,
        candidate.dataset.trait_name.lower(),
    )


def _token_overlap_score(query_text: str, trait_text: str) -> float:
    query_tokens = set(query_text.split())
    trait_tokens = set(trait_text.split())
    if not query_tokens or not trait_tokens:
        return 0.0
    overlap = len(query_tokens & trait_tokens)
    if not overlap:
        return 0.0
    return 40.0 * overlap / len(query_tokens)


def _safe_phrase_contains(left_text: str, right_text: str) -> bool:
    """Return true when either text contains the other as a phrase."""
    left_tokens = left_text.split()
    right_tokens = right_text.split()
    if not left_tokens or not right_tokens:
        return False
    if len(left_tokens) == 1 and len(left_tokens[0]) < 4:
        return False
    if len(right_tokens) == 1 and len(right_tokens[0]) < 4:
        return False
    return _contains_token_sequence(left_tokens, right_tokens) or _contains_token_sequence(
        right_tokens,
        left_tokens,
    )


def _contains_token_sequence(
    haystack_tokens: list[str],
    needle_tokens: list[str],
) -> bool:
    if len(needle_tokens) > len(haystack_tokens):
        return False
    last_start = len(haystack_tokens) - len(needle_tokens)
    for start in range(last_start + 1):
        if haystack_tokens[start : start + len(needle_tokens)] == needle_tokens:
            return True
    return False


def _population_matches(expected: str, observed: str | None) -> bool:
    if not observed:
        return False
    expected_normalized = _normalize_text(expected)
    observed_normalized = _normalize_text(observed)
    aliases = {
        "eur": "european",
        "eas": "east asian",
        "afr": "african",
        "amr": "american",
        "sas": "south asian",
    }
    expected_normalized = aliases.get(expected_normalized, expected_normalized)
    return expected_normalized in observed_normalized


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value.lower())).strip()


def _append_unique(values: list[str], value: str) -> None:
    cleaned = value.strip()
    if not cleaned:
        return
    existing = {_normalize_text(item) for item in values}
    if _normalize_text(cleaned) not in existing:
        values.append(cleaned)


def _dedupe(values: list[str]) -> list[str]:
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result
