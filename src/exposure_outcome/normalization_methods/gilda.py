"""Gilda-based entity normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from exposure_outcome.models import EntityNormalization, EntityNormalizationTarget


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RULES_PATH = PROJECT_ROOT / "config" / "entity_normalization" / "gilda_rules.yml"
DEFAULT_ALLOWED_NAMESPACES = (
    "DOID",
    "HP",
    "CHEBI",
    "HGNC",
    "UNIPROT",
    "FPLX",
    "GO",
    "EFO",
    "MESH",
)
DEFAULT_NAMESPACE_PRIORITY = DEFAULT_ALLOWED_NAMESPACES


@dataclass(frozen=True)
class GildaRules:
    """Method-specific mention rewrite and review rules."""

    entity_text_replacements: dict[str, str]
    protected_suffixes: tuple[str, ...]
    strippable_suffixes: tuple[str, ...]


@dataclass(frozen=True)
class GildaSelectionConfig:
    """Configuration controlling Gilda match selection."""

    min_score: float = 0.5
    accept_score: float = 0.8
    review_score: float = 0.65
    priority_tie_delta: float = 0.02
    enable_variants: bool = True
    allowed_namespaces: tuple[str, ...] = DEFAULT_ALLOWED_NAMESPACES
    namespace_priority: tuple[str, ...] = DEFAULT_NAMESPACE_PRIORITY
    rules: GildaRules | None = None
    normalizer_version: str | None = None


def normalize(
    targets: list[EntityNormalizationTarget],
    config: dict[str, Any] | None = None,
) -> list[EntityNormalization]:
    """Normalize extracted entity mentions with Gilda."""
    from gilda import ground

    selection_config = selection_config_from_dict(config or {})
    normalizer_version = selection_config.normalizer_version or _gilda_version()
    normalizations = []

    for target in targets:
        matches, matched_text = ground_entity_text(
            target.entity.entity_text,
            context=target.context_text,
            ground_fn=ground,
            config=selection_config,
        )
        selected = choose_match(matches, selection_config)
        normalizations.append(
            entity_normalization_from_match(
                target=target,
                selected=selected,
                matched_text=matched_text,
                config=selection_config,
                normalizer_version=normalizer_version,
            )
        )

    return normalizations


def selection_config_from_dict(config: dict[str, Any]) -> GildaSelectionConfig:
    """Build Gilda selection configuration from runtime config."""
    rules_path = config.get("rules_path", DEFAULT_RULES_PATH)
    return GildaSelectionConfig(
        min_score=float(config.get("min_score", 0.5)),
        accept_score=float(config.get("accept_score", 0.8)),
        review_score=float(config.get("review_score", 0.65)),
        priority_tie_delta=float(config.get("priority_tie_delta", 0.02)),
        enable_variants=bool(config.get("enable_variants", True)),
        allowed_namespaces=_tuple_config(config, "allowed_namespaces", DEFAULT_ALLOWED_NAMESPACES),
        namespace_priority=_tuple_config(config, "namespace_priority", DEFAULT_NAMESPACE_PRIORITY),
        rules=load_gilda_rules(Path(rules_path)),
        normalizer_version=config.get("normalizer_version"),
    )


def load_gilda_rules(path: Path = DEFAULT_RULES_PATH) -> GildaRules:
    """Load method-specific Gilda normalization rules from YAML."""
    if not path.exists():
        return GildaRules(
            entity_text_replacements={},
            protected_suffixes=(),
            strippable_suffixes=(),
        )

    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        raise ValueError(f"Gilda rules must contain a mapping: {path}")

    replacements = data.get("entity_text_replacements", {})
    if not isinstance(replacements, dict):
        raise ValueError(f"entity_text_replacements must be a mapping: {path}")

    protected_suffixes = data.get("protected_suffixes", ())
    if not isinstance(protected_suffixes, list | tuple):
        raise ValueError(f"protected_suffixes must be a list: {path}")

    strippable_suffixes = data.get("strippable_suffixes", ())
    if not isinstance(strippable_suffixes, list | tuple):
        raise ValueError(f"strippable_suffixes must be a list: {path}")

    return GildaRules(
        entity_text_replacements={
            str(key).lower(): str(value)
            for key, value in replacements.items()
        },
        protected_suffixes=tuple(str(suffix).lower() for suffix in protected_suffixes),
        strippable_suffixes=tuple(str(suffix).lower() for suffix in strippable_suffixes),
    )


def ground_entity_text(
    text: str,
    *,
    context: str | None,
    ground_fn,
    config: GildaSelectionConfig,
) -> tuple[list[Any], str]:
    """Ground the original entity text, then configured variants if needed."""
    matches = _ground_with_context_fallback(ground_fn, text, context)
    if matches or not config.enable_variants:
        return matches, text

    for variant in entity_text_variants_from_rules(text, _rules_for_config(config)):
        matches = _ground_with_context_fallback(ground_fn, variant, context)
        if matches:
            return matches, variant

    return matches, text


def choose_match(matches: list[Any], config: GildaSelectionConfig):
    """Choose a Gilda match using score first and namespace priority for near ties."""
    candidates = [
        match
        for match in matches
        if match.score >= config.min_score
        and _namespace_allowed(match.term.db, config.allowed_namespaces)
    ]
    if not candidates:
        return None

    candidates.sort(key=lambda match: match.score, reverse=True)
    top_score = candidates[0].score
    near_top = [
        match
        for match in candidates
        if top_score - match.score <= config.priority_tie_delta
    ]
    priority_rank = {
        namespace: index
        for index, namespace in enumerate(config.namespace_priority)
    }
    return min(
        near_top,
        key=lambda match: priority_rank.get(match.term.db, len(priority_rank)),
    )


def entity_normalization_from_match(
    *,
    target: EntityNormalizationTarget,
    selected,
    matched_text: str,
    config: GildaSelectionConfig,
    normalizer_version: str | None,
) -> EntityNormalization:
    """Convert a selected Gilda match into the project normalization model."""
    if selected is None:
        return EntityNormalization(
            entity=target.entity,
            normalizer_name="gilda",
            normalizer_version=normalizer_version,
            matched_text=None,
            normalized_name=None,
            ontology_source=None,
            ontology_id=None,
            score=None,
            match_status="unresolved",
        )

    return EntityNormalization(
        entity=target.entity,
        normalizer_name="gilda",
        normalizer_version=normalizer_version,
        matched_text=matched_text,
        normalized_name=selected.term.entry_name,
        ontology_source=selected.term.db,
        ontology_id=selected.term.id,
        score=float(selected.score),
        match_status=match_status(
            original_text=target.entity.entity_text,
            matched_text=matched_text,
            selected=selected,
            config=config,
        ),
    )


def match_status(
    *,
    original_text: str,
    matched_text: str,
    selected,
    config: GildaSelectionConfig,
) -> str:
    """Classify selected matches for downstream review."""
    if selected is None:
        return "unresolved"

    if matched_text.lower() != original_text.lower():
        return "variant_match"

    if selected.score >= config.accept_score:
        return "accepted"
    return "needs_review"


def entity_text_variants(text: str) -> list[str]:
    """Generate lightweight variants for common over-specific mentions."""
    return entity_text_variants_from_rules(text, load_gilda_rules())


def entity_text_variants_from_rules(text: str, rules: GildaRules) -> list[str]:
    """Generate lightweight variants using configured Gilda rules."""
    variants = []
    normalized_text = normalize_spaces(text.replace("-", " "))
    _append_variant(variants, normalized_text, original=text)

    strain_removed = re.sub(
        r"\s+[A-Z]{1,4}-?\d+[A-Za-z0-9-]*$",
        "",
        text,
    )
    _append_variant(variants, strain_removed, original=text)

    lowered = text.lower()
    if lowered in rules.entity_text_replacements:
        _append_variant(variants, rules.entity_text_replacements[lowered], original=text)

    stripped = strip_allowed_suffix(text, rules)
    if stripped is not None:
        _append_variant(variants, stripped, original=text)

    return variants


def strip_allowed_suffix(text: str, rules: GildaRules) -> str | None:
    """Strip a configured generic suffix unless the mention has a protected suffix."""
    if has_suffix(text, rules.protected_suffixes):
        return None

    lowered = text.lower().strip()
    for suffix in rules.strippable_suffixes:
        for separator in (" ", "-"):
            ending = f"{separator}{suffix}"
            if lowered.endswith(ending):
                return text[: -len(ending)]
    return None


def has_suffix(text: str, suffixes: tuple[str, ...]) -> bool:
    """Return true when text ends with one of the configured suffix tokens."""
    lowered = text.lower().strip()
    return any(
        lowered == suffix
        or lowered.endswith(f" {suffix}")
        or lowered.endswith(f"-{suffix}")
        for suffix in suffixes
    )


def normalize_spaces(value: str) -> str:
    """Collapse whitespace in generated variants."""
    return re.sub(r"\s+", " ", value).strip()


def _tuple_config(config: dict[str, Any], key: str, default_value: tuple[str, ...]) -> tuple[str, ...]:
    configured = config.get(key)
    if configured is None:
        return default_value
    return tuple(str(item) for item in configured)


def _namespace_allowed(namespace: str, allowed_namespaces: tuple[str, ...]) -> bool:
    return not allowed_namespaces or namespace in allowed_namespaces


def _ground_with_context_fallback(ground_fn, text: str, context: str | None):
    if not context:
        return ground_fn(text)

    try:
        return ground_fn(text, context=context)
    except Exception:
        return ground_fn(text)


def _append_variant(variants: list[str], value: str, *, original: str) -> None:
    variant = normalize_spaces(value)
    if variant and variant.lower() != original.lower() and variant not in variants:
        variants.append(variant)


def _rules_for_config(config: GildaSelectionConfig) -> GildaRules:
    return config.rules or load_gilda_rules()


def _gilda_version() -> str | None:
    try:
        import gilda

        return getattr(gilda, "__version__", None)
    except Exception:
        return None
