from __future__ import annotations

import sqlite3

from exposure_outcome import extract_exposure_outcome_relations
from exposure_outcome.database import create_extraction_run, initialize_extraction_schema, store_extraction_results
from exposure_outcome.models import (
    EntityNormalization,
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)
from lit_mining.models import LiteratureRecord, LiteratureSection
from storage.literature import initialize_literature_schema, upsert_literature_record


def test_plain_text_extraction_is_transient():
    result = extract_exposure_outcome_relations(
        plain_text="High LDL cholesterol is associated with coronary artery disease.",
        method_type="fake_method",
        extractor=_fake_extractor,
        persist=False,
    )

    assert result.run_id is None
    assert len(result.relations) == 1
    assert result.relations[0].exposure.entity_text == "Fake exposure"
    assert result.relations[0].outcome.entity_text == "Fake outcome"


def test_database_extraction_persists_results():
    connection = _connection_with_record("1", "Smoking increases lung cancer risk.")

    result = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
    )

    assert result.run_id is not None
    assert connection.execute("SELECT COUNT(*) FROM extraction_runs").fetchone()[0] == 1
    assert connection.execute("SELECT status FROM extraction_runs").fetchone()[0] == "completed"
    assert connection.execute("SELECT COUNT(*) FROM extracted_entities").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM exposure_outcome_relations").fetchone()[0] == 1
    assert connection.execute("SELECT effect_sign FROM exposure_outcome_relations").fetchone()[0] == "unknown"
    assert connection.execute("SELECT COUNT(*) FROM relation_evidence").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM normalization_runs").fetchone()[0] == 0


def test_database_extraction_can_optionally_normalize_entities():
    connection = _connection_with_record("normalize", "Smoking increases lung cancer risk.")

    result = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
        normalize_entities=True,
        normalization_method_type="fake_normalizer",
        normalization_config={"accept_score": 0.8},
        normalizer=_fake_normalizer,
    )

    assert result.run_id is not None
    assert len(result.normalizations) == 2
    assert connection.execute("SELECT COUNT(*) FROM normalization_runs").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM entity_normalizations").fetchone()[0] == 2
    run_row = connection.execute(
        """
        SELECT extraction_run_id, method_type, normalizer_name, normalizer_version,
               status, entity_count, config_json
        FROM normalization_runs
        """
    ).fetchone()
    assert run_row[:6] == (
        result.run_id,
        "fake_normalizer",
        "fake_normalizer",
        "test",
        "completed",
        2,
    )
    assert '"accept_score": 0.8' in run_row[6]


def test_database_extraction_accepts_injected_extractor():
    connection = _connection_with_record("fake", "The fake method controls this output.")

    result = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
    )

    assert result.run_id is not None
    assert result.relations[0].exposure.entity_text == "Fake exposure"
    assert result.relations[0].outcome.entity_text == "Fake outcome"
    assert connection.execute("SELECT COUNT(*) FROM extracted_entities").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM exposure_outcome_relations").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM relation_evidence").fetchone()[0] == 1


def test_database_extraction_can_scope_to_literature_ids():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    first_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="scope-1",
            pmcid=None,
            doi=None,
            title="Article 1",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Ignored exposure increases ignored outcome.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    second_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="scope-2",
            pmcid=None,
            doi=None,
            title="Article 2",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Selected exposure increases selected outcome.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )

    result = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
        literature_ids=[second_id],
    )

    assert first_id != second_id
    assert result.run_id is not None
    assert connection.execute("SELECT record_count FROM extraction_runs").fetchone()[0] == 1
    evidence_row = connection.execute(
        """
        SELECT literature_sections.literature_id
        FROM relation_evidence
        JOIN literature_sections
            ON literature_sections.id = relation_evidence.section_id
        """
    ).fetchone()
    assert evidence_row[0] == second_id


def test_database_extraction_uses_default_config_when_connection_is_missing(tmp_path):
    database_path = tmp_path / "pipeline.db"
    config = {"paths": {"database_url": f"sqlite:///{database_path}"}}
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="2",
            pmcid=None,
            doi=None,
            title="Article 2",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Alcohol consumption increases blood pressure.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    connection.close()

    result = extract_exposure_outcome_relations(
        config=config,
        method_type="fake_method",
        extractor=_fake_extractor,
    )

    assert result.run_id is not None
    with sqlite3.connect(database_path) as check_connection:
        assert check_connection.execute("SELECT COUNT(*) FROM extraction_runs").fetchone()[0] == 1
        assert check_connection.execute("SELECT COUNT(*) FROM exposure_outcome_relations").fetchone()[0] == 1


def test_database_extraction_without_persistence_does_not_create_run_metadata():
    connection = _connection_with_record("3", "Coffee consumption decreases fatigue.")

    result = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
        persist=False,
    )

    assert result.run_id is None
    assert len(result.relations) == 1
    assert connection.execute("SELECT COUNT(*) FROM extraction_runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM extraction_configs").fetchone()[0] == 0


def test_extraction_config_is_reused_for_identical_settings():
    connection = _connection_with_record("4", "Air pollution increases asthma risk.")

    first = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
        extraction_config={"min_confidence": 0.5},
    )
    second = extract_exposure_outcome_relations(
        connection,
        method_type="fake_method",
        extractor=_fake_extractor,
        extraction_config={"min_confidence": 0.5},
    )

    assert first.run_id != second.run_id
    assert connection.execute("SELECT COUNT(*) FROM extraction_runs").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM extraction_configs").fetchone()[0] == 1


def test_persisted_entities_require_section_provenance():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    text_unit = TextUnit(literature_id=None, section_id=None, label="missing section", text="A increases B.")
    result = ExtractionResult(
        run_id=1,
        entities=[
            ExtractedEntity(
                entity_text="A",
                start_offset=0,
                end_offset=1,
                confidence=0.9,
                text_unit=text_unit,
            )
        ],
    )

    try:
        store_extraction_results(connection, 1, result)
    except ValueError as error:
        assert "section provenance" in str(error)
    else:
        raise AssertionError("Expected missing section provenance to fail")


def test_initialize_extraction_schema_adds_missing_effect_sign_column():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
        CREATE TABLE exposure_outcome_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extraction_run_id INTEGER NOT NULL,
            exposure_entity_id INTEGER NOT NULL,
            outcome_entity_id INTEGER NOT NULL,
            confidence REAL NOT NULL,
            status TEXT NOT NULL
        )
        """
    )

    initialize_extraction_schema(connection)

    columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(exposure_outcome_relations)").fetchall()
    }
    assert "effect_sign" in columns


def test_store_extraction_results_rejects_entity_normalizations():
    connection = _connection_with_record("normalization", "Obesity increases blood pressure.")
    run_id = create_extraction_run(connection, method_type="fake_method", record_count=1)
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
    entity = ExtractedEntity(
        entity_text="Obesity",
        start_offset=0,
        end_offset=7,
        confidence=0.9,
        text_unit=text_unit,
    )
    result = ExtractionResult(
        run_id=run_id,
        entities=[entity],
        normalizations=[
            EntityNormalization(
                entity=entity,
                normalizer_name="gilda",
                normalizer_version="1.6.0",
                matched_text="obesity",
                normalized_name="obesity",
                ontology_source="DOID",
                ontology_id="DOID:9970",
                score=0.78,
                match_status="accepted",
            )
        ],
    )

    try:
        store_extraction_results(connection, run_id, result)
    except ValueError as error:
        assert "normalization run" in str(error)
    else:
        raise AssertionError("Expected extraction persistence to reject normalization rows")


def _connection_with_record(pmid: str, section_text: str) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid=pmid,
            pmcid=None,
            doi=None,
            title=f"Article {pmid}",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text=section_text,
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    return connection


def _fake_extractor(text_units: list[TextUnit], config=None) -> ExtractionResult:
    unit = text_units[0]
    exposure = ExtractedEntity(
        entity_text="Fake exposure",
        start_offset=0,
        end_offset=13,
        confidence=0.99,
        text_unit=unit,
    )
    outcome = ExtractedEntity(
        entity_text="Fake outcome",
        start_offset=17,
        end_offset=29,
        confidence=0.98,
        text_unit=unit,
    )
    relation = ExposureOutcomeRelation(exposure=exposure, outcome=outcome, confidence=0.97)
    evidence = RelationEvidence(
        relation=relation,
        text_unit=unit,
        evidence_text=unit.text,
        start_offset=0,
        end_offset=len(unit.text),
    )
    return ExtractionResult(
        run_id=None,
        entities=[exposure, outcome],
        relations=[relation],
        evidence=[evidence],
    )


def _fake_normalizer(targets, config=None):
    return [
        EntityNormalization(
            entity=target.entity,
            normalizer_name="fake_normalizer",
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
