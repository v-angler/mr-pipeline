"""Extractor selection and dispatch."""

from __future__ import annotations

from typing import Any, Protocol

from .models import ExtractionResult, TextUnit


class Extractor(Protocol):
    """Common callable interface for extraction methods."""

    def __call__(self, text_units: list[TextUnit], config: dict[str, Any] | None = None) -> ExtractionResult:
        """Extract entities, relations, and evidence from text units."""


def select_extractor(method_type: str) -> Extractor:
    """Return the extraction method implementation for a method name."""
    if method_type == "rule_based":
        from .methods.rule_based import extract

        return extract
    if method_type in {"ai", "llm"}:
        from .methods.ai import extract

        return extract

    raise ValueError(f"Unsupported extraction method: {method_type}")


def run_extractor(
    text_units: list[TextUnit],
    method_type: str = "rule_based",
    config: dict[str, Any] | None = None,
    extractor: Extractor | None = None,
) -> ExtractionResult:
    """Run the selected extraction method."""
    selected_extractor = extractor or select_extractor(method_type)
    return selected_extractor(text_units, config)
