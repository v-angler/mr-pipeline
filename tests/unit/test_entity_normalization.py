from __future__ import annotations

from dataclasses import dataclass

from exposure_outcome import normalize_extracted_entities
from exposure_outcome.database import (
    create_normalization_run,
    create_extraction_run,
    initialize_extraction_schema,
    load_entities_for_normalization,
    store_extraction_results,
)
from exposure_outcome.models import (
    EntityNormalization,
    EntityNormalizationTarget,
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)
from exposure_outcome.normalization_methods.gilda import (
    GildaSelectionConfig,
    choose_match,
    entity_normalization_from_match,
    entity_text_variants,
    ground_entity_text,
    load_gilda_rules,
    strip_allowed_suffix,
)
from exposure_outcome.normalizers import run_normalizer
from lit_mining.models import LiteratureRecord, LiteratureSection
from storage.literature import initialize_literature_schema, upsert_literature_record

import sqlite3


def test_noop_normalizer_returns_unresolved_results():
    target = _normalization_target("Obesity", context="Obesity increases blood pressure.")

    normalizations = run_normalizer([target], method_type="noop")

    assert len(normalizations) == 1
    assert normalizations[0].normalizer_name == "noop"
    assert normalizations[0].matched_text == "Obesity"
    assert normalizations[0].normalized_name is None
    assert normalizations[0].match_status == "unresolved"


def test_gilda_choose_match_uses_namespace_priority_for_near_ties():
    matches = [
        _match("MESH", "D009765", "Obesity", 0.7778),
        _match("DOID", "DOID:9970", "obesity", 0.7778),
    ]

    selected = choose_match(matches, GildaSelectionConfig())

    assert selected.term.db == "DOID"
    assert selected.term.id == "DOID:9970"


def test_gilda_match_status_distinguishes_accepted_and_variant_matches():
    config = GildaSelectionConfig(accept_score=0.8)
    target = _normalization_target("Obesity")
    accepted = entity_normalization_from_match(
        target=target,
        selected=_match("DOID", "DOID:9970", "obesity", 0.85),
        matched_text="Obesity",
        config=config,
        normalizer_version="test",
    )
    variant = entity_normalization_from_match(
        target=_normalization_target("gut microbes"),
        selected=_match("MESH", "D000069196", "Gastrointestinal Microbiome", 0.54),
        matched_text="gut microbiota",
        config=config,
        normalizer_version="test",
    )

    assert accepted.match_status == "accepted"
    assert variant.match_status == "variant_match"


def test_gilda_entity_text_variants_cover_project_examples():
    assert "gut microbiota" in entity_text_variants("gut microbes")
    assert "Lactobacillus fermentum" in entity_text_variants("Lactobacillus fermentum GR-3")
    assert "purine" in entity_text_variants("purine substrates")


def test_gilda_entity_text_variants_do_not_strip_protected_suffixes():
    assert "uric acid" not in entity_text_variants("uric acid transporters")
    assert "uric acid" not in entity_text_variants("uric acid production")
    assert "uric acid" not in entity_text_variants("uric acid dysregulation")
    assert "enzyme activity" not in entity_text_variants("metabolic enzyme activity")
    assert "host" not in entity_text_variants("host pathways")


def test_gilda_strippable_suffixes_only_strip_configured_generic_terms():
    rules = load_gilda_rules()

    assert strip_allowed_suffix("purine substrates", rules) == "purine"
    assert strip_allowed_suffix("uric acid transporters", rules) is None
    assert strip_allowed_suffix("metabolic enzyme activity", rules) is None


def test_gilda_grounding_does_not_try_protected_suffix_stems():
    calls = []

    def fake_ground(text, context=None):
        calls.append(text)
        if text == "uric acid":
            return [_match("CHEBI", "CHEBI:27226", "uric acid", 0.78)]
        return []

    matches, matched_text = ground_entity_text(
        "uric acid transporters",
        context=None,
        ground_fn=fake_ground,
        config=GildaSelectionConfig(rules=load_gilda_rules()),
    )

    assert matches == []
    assert matched_text == "uric acid transporters"
    assert "uric acid" not in calls


def test_gilda_grounding_tries_strippable_suffix_stems():
    def fake_ground(text, context=None):
        if text == "purine":
            return [_match("CHEBI", "CHEBI:35584", "purine", 0.78)]
        return []

    matches, matched_text = ground_entity_text(
        "purine substrates",
        context=None,
        ground_fn=fake_ground,
        config=GildaSelectionConfig(rules=load_gilda_rules()),
    )

    assert len(matches) == 1
    assert matched_text == "purine"


def test_gilda_rules_are_loaded_from_method_rules_file():
    rules = load_gilda_rules()

    assert rules.entity_text_replacements["gut microbes"] == "gut microbiota"
    assert "transporters" in rules.protected_suffixes
    assert "substrates" in rules.strippable_suffixes


def test_normalization_workflow_loads_context_and_persists_results():
    connection = _connection_with_extraction_result()

    normalizations = normalize_extracted_entities(
        connection,
        method_type="fake",
        normalizer=_fake_normalizer,
    )

    assert len(normalizations) == 2
    assert connection.execute("SELECT COUNT(*) FROM normalization_runs").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM entity_normalizations").fetchone()[0] == 2
    run_row = connection.execute(
        """
        SELECT extraction_run_id, method_type, normalizer_name, normalizer_version,
               status, entity_count
        FROM normalization_runs
        """
    ).fetchone()
    assert run_row == (1, "fake", "fake", "test", "completed", 2)
    rows = connection.execute(
        """
        SELECT normalization_runs.method_type,
               entity_normalizations.matched_text,
               entity_normalizations.normalized_name,
               entity_normalizations.ontology_source,
               entity_normalizations.ontology_id,
               entity_normalizations.match_status
        FROM entity_normalizations
        JOIN normalization_runs
            ON normalization_runs.id = entity_normalizations.normalization_run_id
        ORDER BY entity_normalizations.id
        """
    ).fetchall()
    assert rows == [
        ("fake", "Obesity", "obesity", "TEST", "TEST:Obesity", "accepted"),
        ("fake", "blood pressure", "blood pressure", "TEST", "TEST:blood pressure", "accepted"),
    ]


def test_normalization_workflow_does_not_create_run_when_not_persisting():
    connection = _connection_with_extraction_result()

    normalizations = normalize_extracted_entities(
        connection,
        method_type="fake",
        normalizer=_fake_normalizer,
        persist=False,
    )

    assert len(normalizations) == 2
    assert connection.execute("SELECT COUNT(*) FROM normalization_runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM entity_normalizations").fetchone()[0] == 0


def test_normalization_workflow_marks_run_failed_when_normalizer_fails():
    connection = _connection_with_extraction_result()

    def failing_normalizer(targets, config=None):
        raise RuntimeError("normalizer failed")

    try:
        normalize_extracted_entities(
            connection,
            method_type="fake",
            normalizer=failing_normalizer,
        )
    except RuntimeError:
        pass

    row = connection.execute(
        "SELECT method_type, status, entity_count FROM normalization_runs"
    ).fetchone()
    assert row == ("fake", "failed", 2)


def test_create_normalization_run_allows_independent_run_metadata():
    connection = sqlite3.connect(":memory:")
    initialize_extraction_schema(connection)

    run_id = create_normalization_run(
        connection,
        method_type="manual_terms",
        config={"source": "scratch"},
        normalizer_name="noop",
    )

    row = connection.execute(
        """
        SELECT id, extraction_run_id, method_type, normalizer_name, status, entity_count
        FROM normalization_runs
        """
    ).fetchone()
    assert row == (run_id, None, "manual_terms", "noop", "running", 0)


def test_load_entities_for_normalization_uses_relation_evidence_context():
    connection = _connection_with_extraction_result()
    run_id = connection.execute("SELECT id FROM extraction_runs").fetchone()[0]

    targets = load_entities_for_normalization(connection, run_id)

    assert len(targets) == 2
    assert targets[0].context_text == "Obesity increases blood pressure."
    assert targets[0].entity.id is not None
    assert targets[0].entity.text_unit.section_id is not None


def _connection_with_extraction_result() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="normalization-test",
            pmcid=None,
            doi=None,
            title="Normalization Test",
            available_text_level="abstract",
            source_database="manual_test",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Obesity increases blood pressure.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    literature_id, section_id = connection.execute(
        """
        SELECT literature_records.id, literature_sections.id
        FROM literature_records
        JOIN literature_sections
            ON literature_sections.literature_id = literature_records.id
        """
    ).fetchone()
    text_unit = TextUnit(
        literature_id=literature_id,
        section_id=section_id,
        label="abstract",
        text="Obesity increases blood pressure.",
    )
    exposure = ExtractedEntity(
        entity_text="Obesity",
        start_offset=0,
        end_offset=7,
        confidence=0.9,
        text_unit=text_unit,
    )
    outcome = ExtractedEntity(
        entity_text="blood pressure",
        start_offset=18,
        end_offset=32,
        confidence=0.9,
        text_unit=text_unit,
    )
    relation = ExposureOutcomeRelation(
        exposure=exposure,
        outcome=outcome,
        confidence=0.8,
        effect_sign="positive",
    )
    evidence = RelationEvidence(
        relation=relation,
        text_unit=text_unit,
        evidence_text="Obesity increases blood pressure.",
        start_offset=0,
        end_offset=33,
    )
    run_id = create_extraction_run(connection, method_type="fake", record_count=1)
    store_extraction_results(
        connection,
        run_id,
        ExtractionResult(
            run_id=run_id,
            entities=[exposure, outcome],
            relations=[relation],
            evidence=[evidence],
        ),
    )
    return connection


def _normalization_target(entity_text: str, context: str | None = None) -> EntityNormalizationTarget:
    text_unit = TextUnit(literature_id=1, section_id=1, label="abstract", text=context or entity_text)
    entity = ExtractedEntity(
        entity_text=entity_text,
        start_offset=0,
        end_offset=len(entity_text),
        confidence=0.9,
        text_unit=text_unit,
    )
    return EntityNormalizationTarget(entity=entity, context_text=context)


def _fake_normalizer(targets: list[EntityNormalizationTarget], config=None) -> list[EntityNormalization]:
    return [
        EntityNormalization(
            entity=target.entity,
            normalizer_name="fake",
            normalizer_version="test",
            matched_text=target.entity.entity_text,
            normalized_name=target.entity.entity_text.lower(),
            ontology_source="TEST",
            ontology_id=f"TEST:{target.entity.entity_text}",
            score=1.0,
            match_status="accepted",
        )
        for target in targets
    ]


def _match(db: str, identifier: str, entry_name: str, score: float):
    return _ScoredMatch(
        term=_Term(db=db, id=identifier, entry_name=entry_name),
        score=score,
    )


@dataclass(frozen=True)
class _Term:
    db: str
    id: str
    entry_name: str


@dataclass(frozen=True)
class _ScoredMatch:
    term: _Term
    score: float
