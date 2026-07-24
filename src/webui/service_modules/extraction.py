"""Exposure/outcome extraction service operations."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from exposure_outcome import extract_exposure_outcome_relations
from exposure_outcome.database import initialize_extraction_schema
from storage.literature import initialize_literature_schema

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]
RetrievalIdsLoader = Callable[[int], list[int]]


def run_plain_text(
    project_root: Path,
    *,
    config: dict[str, Any],
    plain_text: str,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str = "",
    outcome_terms: str = "",
) -> dict[str, Any]:
    """Run transient extraction against pasted text."""
    result = extract_exposure_outcome_relations(
        plain_text=plain_text,
        method_type=method_type,
        config=config,
        extraction_config=extraction_config(
            method_type=method_type,
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
        ),
        persist=False,
        project_root=project_root,
    )
    return result_summary(result)


def run_database(
    project_root: Path,
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
    retrieval_ids_loader: RetrievalIdsLoader,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str = "",
    outcome_terms: str = "",
    normalize_entities: bool = False,
    normalization_method_type: str = "noop",
    normalization_max_workers: int | None = None,
    literature_id: int | None = None,
    literature_retrieval_run_id: int | None = None,
    literature_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Run persisted extraction against stored literature sections."""
    if literature_retrieval_run_id is not None:
        if literature_id is not None or literature_ids is not None:
            raise ValueError(
                "Use either literature_id, literature_retrieval_run_id, "
                "or literature_ids."
            )
        literature_ids = retrieval_ids_loader(literature_retrieval_run_id)
        if not literature_ids:
            raise ValueError(
                f"Literature retrieval run {literature_retrieval_run_id} "
                "has no saved literature records."
            )
    resolved_normalization_config = normalization_config(
        config,
        normalization_method_type,
        max_workers=normalization_max_workers,
    )
    with connection_factory() as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        result = extract_exposure_outcome_relations(
            connection,
            method_type=method_type,
            config=config,
            extraction_config=extraction_config(
                method_type=method_type,
                min_confidence=min_confidence,
                use_default_terms=use_default_terms,
                exposure_terms=exposure_terms,
                outcome_terms=outcome_terms,
            ),
            normalize_entities=normalize_entities,
            normalization_method_type=normalization_method_type,
            normalization_config=resolved_normalization_config,
            persist=True,
            literature_id=literature_id,
            literature_ids=literature_ids,
            project_root=project_root,
        )
    return {
        **result_summary(result),
        "run_id": result.run_id,
        "normalization_method_type": (
            normalization_method_type if normalize_entities else None
        ),
    }


def extraction_config(
    *,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str,
    outcome_terms: str,
) -> dict[str, Any]:
    if method_type in {"ai", "llm"}:
        return {}
    config: dict[str, Any] = {
        "min_confidence": min_confidence,
        "use_default_terms": use_default_terms,
    }
    exposure_values = _split_terms(exposure_terms)
    outcome_values = _split_terms(outcome_terms)
    if exposure_values:
        config["exposure_terms"] = exposure_values
    if outcome_values:
        config["outcome_terms"] = outcome_values
    return config


def normalization_config(
    config: dict[str, Any],
    method_type: str,
    *,
    max_workers: int | None = None,
) -> dict[str, Any]:
    if method_type == "gilda":
        return dict(config.get("entity_normalization", {}).get("gilda", {}))
    if method_type == "ai_gilda":
        entity_config = config.get("entity_normalization", {})
        method_config = dict(entity_config.get("ai_gilda", {}))
        method_config["gilda"] = dict(entity_config.get("gilda", {}))
        if max_workers is not None:
            method_config["max_workers"] = max(1, int(max_workers))
        return method_config
    return {}


def result_summary(result: Any) -> dict[str, Any]:
    evidence_by_relation = {
        id(evidence.relation): evidence for evidence in result.evidence
    }
    return {
        "run_id": result.run_id,
        "status": result.status,
        "entity_count": len(result.entities),
        "relation_count": len(result.relations),
        "evidence_count": len(result.evidence),
        "normalization_count": len(result.normalizations),
        "diagnostics": result.diagnostics,
        "entities": [
            {
                "entity_text": entity.entity_text,
                "confidence": entity.confidence,
                "label": entity.text_unit.label,
            }
            for entity in result.entities[:50]
        ],
        "relations": [
            {
                "exposure_text": relation.exposure.entity_text,
                "outcome_text": relation.outcome.entity_text,
                "confidence": relation.confidence,
                "effect_sign": relation.effect_sign,
                "status": relation.status,
                "evidence_text": (
                    evidence_by_relation[id(relation)].evidence_text
                    if id(relation) in evidence_by_relation
                    else None
                ),
            }
            for relation in result.relations[:50]
        ],
    }


def _split_terms(value: str) -> list[str]:
    terms = []
    for chunk in value.replace(",", "\n").splitlines():
        term = chunk.strip()
        if term:
            terms.append(term)
    return terms
