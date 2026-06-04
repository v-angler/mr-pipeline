"""Probe Gilda grounding on extracted entities from the pipeline database.

Run from the project root:

    python tests/probes/gilda_grounding_probe.py

By default, the script reads entities from the latest extraction run in
`data/pipeline.db`. Pass custom mentions to bypass the database:

    python tests/probes/gilda_grounding_probe.py "obesity" "uric acid"
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from gilda import ground


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pipeline_config import load_config  # noqa: E402
from exposure_outcome.normalization_methods.gilda import (  # noqa: E402
    GildaSelectionConfig,
    choose_match,
    entity_text_variants,
    match_status,
    selection_config_from_dict,
)
from storage.database import sqlite_path_from_config  # noqa: E402


@dataclass(frozen=True)
class ProbeEntity:
    entity_id: int | None
    relation_id: int | None
    role: str | None
    text: str
    context: str | None
    label: str | None = None


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect Gilda grounding candidates.")
    parser.add_argument("terms", nargs="*", help="Entity mentions to ground instead of reading the database.")
    parser.add_argument("--context", help="Optional context sentence for manually provided terms.")
    parser.add_argument("--database", type=Path, help="SQLite database path. Defaults to config database_url.")
    parser.add_argument("--run-id", type=int, help="Extraction run id. Defaults to the latest run.")
    parser.add_argument("--limit", type=int, default=6, help="Number of candidates to print per entity.")
    parser.add_argument("--max-entities", type=int, default=30, help="Maximum database entities to probe.")
    parser.add_argument("--min-score", type=float)
    parser.add_argument("--accept-score", type=float)
    parser.add_argument("--priority-tie-delta", type=float)
    parser.add_argument("--review-score", type=float)
    parser.add_argument(
        "--no-variants",
        action="store_true",
        help="Disable lightweight entity-text variants when the original text has no match.",
    )
    args = parser.parse_args()

    runtime_config = _load_runtime_config()
    config = _selection_config_from_runtime_config(
        runtime_config,
        min_score=args.min_score,
        accept_score=args.accept_score,
        priority_tie_delta=args.priority_tie_delta,
        review_score=args.review_score,
    )

    if args.terms:
        entities = [
            ProbeEntity(
                entity_id=None,
                relation_id=None,
                role=None,
                text=term,
                context=args.context,
            )
            for term in args.terms
        ]
        source_label = "manual terms"
    else:
        database_path = args.database or _default_database_path()
        entities = _load_probe_entities(database_path, run_id=args.run_id, limit=args.max_entities)
        source_label = str(database_path)

    print(f"SOURCE: {source_label}")
    if not entities:
        print("No entities found to probe.")
        return

    for entity in entities:
        matches, context_used, matched_text = _ground_entity(
            entity.text,
            entity.context,
            use_variants=not args.no_variants,
        )
        selected = choose_match(matches, config)
        status = match_status(
            original_text=entity.text,
            matched_text=matched_text,
            selected=selected,
            config=config,
        )

        print(f"\nENTITY: {entity.text}")
        if entity.label:
            print(f"LABEL: {entity.label}")
        if entity.role:
            print(f"ROLE: {entity.role}")
        if entity.entity_id is not None:
            print(f"ENTITY_ID: {entity.entity_id}")
        if entity.relation_id is not None:
            print(f"RELATION_ID: {entity.relation_id}")
        if entity.context:
            print(f"CONTEXT: {entity.context}")
            if not context_used:
                print("CONTEXT_USED: no, fell back after Gilda context grounding failed")
        if matched_text != entity.text:
            print(f"MATCHED_VARIANT: {matched_text}")
        if not matches:
            print("  no matches")
            continue

        top_score = matches[0].score
        for index, match in enumerate(matches[: args.limit], start=1):
            marker = "*" if match is selected else " "
            term_info = match.term
            print(
                f"{marker} {index:>2}. score={match.score:.4f} "
                f"delta={top_score - match.score:.4f} "
                f"{term_info.db}:{term_info.id} "
                f"{term_info.entry_name}"
            )

        if selected is None:
            print("  selected: unresolved")
            continue

        print(
            "  selected: "
            f"{selected.term.db}:{selected.term.id} "
            f"{selected.term.entry_name} "
            f"score={selected.score:.4f} "
            f"status={status}"
        )


def _default_database_path() -> Path:
    config = _load_runtime_config()
    return sqlite_path_from_config(config, PROJECT_ROOT)


def _load_runtime_config() -> dict:
    return load_config(
        PROJECT_ROOT / "config" / "default.yml",
        PROJECT_ROOT / "config" / "local.yml",
    )


def _selection_config_from_runtime_config(
    runtime_config: dict,
    *,
    min_score: float | None,
    accept_score: float | None,
    priority_tie_delta: float | None,
    review_score: float | None,
) -> GildaSelectionConfig:
    gilda_config = runtime_config.get("entity_normalization", {}).get("gilda", {})
    if min_score is not None:
        gilda_config = {**gilda_config, "min_score": min_score}
    if accept_score is not None:
        gilda_config = {**gilda_config, "accept_score": accept_score}
    if priority_tie_delta is not None:
        gilda_config = {**gilda_config, "priority_tie_delta": priority_tie_delta}
    if review_score is not None:
        gilda_config = {**gilda_config, "review_score": review_score}
    return selection_config_from_dict(gilda_config)


def _load_probe_entities(database_path: Path, run_id: int | None, limit: int) -> list[ProbeEntity]:
    if not database_path.exists():
        raise FileNotFoundError(f"Database not found: {database_path}")

    with sqlite3.connect(database_path) as connection:
        selected_run_id = run_id or _latest_run_id(connection)
        if selected_run_id is None:
            return []

        rows = connection.execute(
            """
            SELECT
                extracted_entities.id,
                exposure_outcome_relations.id,
                CASE
                    WHEN extracted_entities.id = exposure_outcome_relations.exposure_entity_id
                        THEN 'exposure'
                    WHEN extracted_entities.id = exposure_outcome_relations.outcome_entity_id
                        THEN 'outcome'
                    ELSE NULL
                END AS role,
                extracted_entities.entity_text,
                relation_evidence.evidence_text,
                literature_records.title || ': ' || literature_sections.section_title AS label
            FROM extracted_entities
            JOIN exposure_outcome_relations
                ON extracted_entities.id IN (
                    exposure_outcome_relations.exposure_entity_id,
                    exposure_outcome_relations.outcome_entity_id
                )
            LEFT JOIN relation_evidence
                ON relation_evidence.relation_id = exposure_outcome_relations.id
            LEFT JOIN literature_sections
                ON literature_sections.id = extracted_entities.section_id
            LEFT JOIN literature_records
                ON literature_records.id = literature_sections.literature_id
            WHERE extracted_entities.extraction_run_id = ?
              AND exposure_outcome_relations.extraction_run_id = ?
            ORDER BY exposure_outcome_relations.id, role
            LIMIT ?
            """,
            (selected_run_id, selected_run_id, limit),
        ).fetchall()

    return [
        ProbeEntity(
            entity_id=int(row[0]),
            relation_id=int(row[1]),
            role=row[2],
            text=row[3],
            context=row[4],
            label=row[5],
        )
        for row in rows
    ]


def _latest_run_id(connection: sqlite3.Connection) -> int | None:
    row = connection.execute(
        """
        SELECT id
        FROM extraction_runs
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return int(row[0])


def _ground_entity(text: str, context: str | None, *, use_variants: bool):
    matches, context_used = _ground_with_context_fallback(text, context)
    if matches or not use_variants:
        return matches, context_used, text

    for variant in entity_text_variants(text):
        matches, context_used = _ground_with_context_fallback(variant, context)
        if matches:
            return matches, context_used, variant

    return matches, context_used, text


def _ground_with_context_fallback(text: str, context: str | None):
    if not context:
        return ground(text), False

    try:
        return ground(text, context=context), True
    except Exception as error:
        print(
            f"WARNING: Gilda context grounding failed for {text!r}: "
            f"{error.__class__.__name__}: {error}"
        )
        return ground(text), False


if __name__ == "__main__":
    main()
