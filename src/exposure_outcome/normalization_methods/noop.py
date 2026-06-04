"""No-op entity normalization baseline."""

from __future__ import annotations

from typing import Any

from exposure_outcome.models import EntityNormalization, EntityNormalizationTarget


def normalize(
    targets: list[EntityNormalizationTarget],
    config: dict[str, Any] | None = None,
) -> list[EntityNormalization]:
    """Return unresolved normalization rows without calling an external linker."""
    return [
        EntityNormalization(
            entity=target.entity,
            normalizer_name="noop",
            normalizer_version=None,
            matched_text=target.entity.entity_text,
            normalized_name=None,
            ontology_source=None,
            ontology_id=None,
            score=None,
            match_status="unresolved",
        )
        for target in targets
    ]
