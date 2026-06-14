"""Entity normalization selection and dispatch."""

from __future__ import annotations

from typing import Any, Protocol

from .models import EntityNormalization, EntityNormalizationTarget


class Normalizer(Protocol):
    """Common callable interface for entity normalization methods."""

    def __call__(
        self,
        targets: list[EntityNormalizationTarget],
        config: dict[str, Any] | None = None,
    ) -> list[EntityNormalization]:
        """Normalize extracted entity mentions."""


def select_normalizer(method_type: str) -> Normalizer:
    """Return the entity normalization method implementation for a method name."""
    if method_type == "noop":
        from .normalization_methods.noop import normalize

        return normalize
    if method_type == "gilda":
        from .normalization_methods.gilda import normalize

        return normalize
    if method_type == "ai_gilda":
        from .normalization_methods.ai_gilda import normalize

        return normalize

    raise ValueError(f"Unsupported entity normalization method: {method_type}")


def run_normalizer(
    targets: list[EntityNormalizationTarget],
    method_type: str = "gilda",
    config: dict[str, Any] | None = None,
    normalizer: Normalizer | None = None,
) -> list[EntityNormalization]:
    """Run the selected entity normalization method."""
    selected_normalizer = normalizer or select_normalizer(method_type)
    return selected_normalizer(targets, config)
