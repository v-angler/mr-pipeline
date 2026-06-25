from __future__ import annotations

import json
import sqlite3

from exposure_outcome.database import (
    create_extraction_run,
    initialize_extraction_schema,
    store_extraction_results,
)
from exposure_outcome.models import (
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)
from lit_mining.models import LiteratureRecord, LiteratureSection
from mr_analysis import (
    GWASDataset,
    MRGWASDatasetSelection,
    MRHarmonizedSNP,
    MRInstrument,
    MRResult,
    OpenGWASCache,
    create_mr_run,
    finish_mr_run,
    initialize_mr_schema,
    load_mr_run,
    mark_stale_mr_runs_failed,
    store_gwas_dataset_selection,
    store_mr_harmonized_snps,
    store_mr_instruments,
    store_mr_results,
    upsert_gwas_dataset,
)
from storage.literature import initialize_literature_schema, upsert_literature_record


def test_initialize_mr_schema_creates_expected_tables():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)

    table_names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }

    assert {
        "gwas_datasets",
        "mr_runs",
        "mr_gwas_dataset_selections",
        "mr_instruments",
        "mr_harmonized_snps",
        "mr_results",
    } <= table_names
    relation_id_column = [
        row
        for row in connection.execute("PRAGMA table_info(mr_runs)").fetchall()
        if row[1] == "relation_id"
    ][0]
    assert relation_id_column[3] == 0


def test_gwas_dataset_is_upserted_by_provider_dataset_id():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)

    first_id = upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-2",
            trait_name="Body mass index",
            population="EUR",
            sample_size=1000,
            metadata={"unit": "SD"},
        ),
    )
    second_id = upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-2",
            trait_name="BMI",
            population="EUR",
            sample_size=2000,
            metadata={"updated": True},
        ),
    )

    row = connection.execute(
        """
        SELECT trait_name, sample_size, metadata_json
        FROM gwas_datasets
        WHERE id = ?
        """,
        (first_id,),
    ).fetchone()
    assert first_id == second_id
    assert row[0] == "BMI"
    assert row[1] == 2000
    assert json.loads(row[2]) == {"updated": True}


def test_mr_run_status_and_result_persistence():
    connection = _connection_with_relation()
    relation_id = connection.execute(
        "SELECT id FROM exposure_outcome_relations"
    ).fetchone()[0]

    run_id = create_mr_run(
        connection,
        relation_id=relation_id,
        config={"population": "EUR"},
    )
    store_mr_instruments(
        connection,
        [
            MRInstrument(
                mr_run_id=run_id,
                snp="rs1",
                effect_allele="A",
                other_allele="G",
                beta=0.1,
                standard_error=0.02,
                p_value=1e-8,
                effect_allele_frequency=0.45,
                clumping_status="retained",
            )
        ],
    )
    store_mr_harmonized_snps(
        connection,
        [
            MRHarmonizedSNP(
                mr_run_id=run_id,
                snp="rs1",
                exposure_beta=0.1,
                exposure_standard_error=0.02,
                outcome_beta=0.2,
                outcome_standard_error=0.05,
                effect_allele="A",
                other_allele="G",
                harmonization_status="retained",
            )
        ],
    )
    store_mr_results(
        connection,
        [
            MRResult(
                mr_run_id=run_id,
                method_name="IVW",
                estimate=2.0,
                standard_error=0.5,
                p_value=0.01,
                snp_count=1,
                diagnostics={"q_p_value": 0.8},
            )
        ],
    )
    finish_mr_run(
        connection,
        run_id,
        status="completed",
        instrument_count=1,
        harmonized_snp_count=1,
    )

    run = load_mr_run(connection, run_id)
    result_row = connection.execute("""
        SELECT method_name, estimate, standard_error, p_value, snp_count, diagnostics_json
        FROM mr_results
        """).fetchone()

    assert run is not None
    assert run.status == "completed"
    assert run.config == {"population": "EUR"}
    assert run.instrument_count == 1
    assert run.harmonized_snp_count == 1
    assert result_row[:5] == ("IVW", 2.0, 0.5, 0.01, 1)
    assert json.loads(result_row[5]) == {"q_p_value": 0.8}


def test_mark_stale_mr_runs_failed_only_updates_old_non_terminal_runs():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)
    old_run_id = create_mr_run(connection, config={}, status="running")
    fresh_run_id = create_mr_run(connection, config={}, status="running")
    completed_run_id = create_mr_run(connection, config={}, status="completed")
    connection.execute(
        "UPDATE mr_runs SET started_at = ? WHERE id = ?",
        ("2026-01-01T00:00:00+00:00", old_run_id),
    )
    connection.execute(
        "UPDATE mr_runs SET started_at = ?, finished_at = ? WHERE id = ?",
        (
            "2026-01-01T00:00:00+00:00",
            "2026-01-01T00:01:00+00:00",
            completed_run_id,
        ),
    )
    connection.commit()

    updated = mark_stale_mr_runs_failed(
        connection,
        started_before="2026-01-02T00:00:00+00:00",
    )

    assert updated == 1
    assert load_mr_run(connection, old_run_id).status == "failed"
    assert load_mr_run(connection, old_run_id).failure_reason == "stale_running"
    assert load_mr_run(connection, fresh_run_id).status == "running"
    assert load_mr_run(connection, completed_run_id).status == "completed"


def test_mr_run_can_be_created_without_relation_id():
    connection = sqlite3.connect(":memory:")
    initialize_mr_schema(connection)

    run_id = create_mr_run(connection, config={"input": {"source_type": "manual"}})
    run = load_mr_run(connection, run_id)

    assert run is not None
    assert run.relation_id is None
    assert run.config["input"]["source_type"] == "manual"


def test_initialize_mr_schema_allows_manual_runs_after_old_not_null_schema():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE mr_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            relation_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            failure_reason TEXT,
            failure_message TEXT,
            config_json TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            instrument_count INTEGER NOT NULL DEFAULT 0,
            harmonized_snp_count INTEGER NOT NULL DEFAULT 0
        );

        INSERT INTO mr_runs (
            relation_id, status, config_json, started_at
        ) VALUES (
            7, 'completed', '{"legacy": true}', '2026-01-01T00:00:00Z'
        );
        """)

    initialize_mr_schema(connection)
    relation_id_column = [
        row
        for row in connection.execute("PRAGMA table_info(mr_runs)").fetchall()
        if row[1] == "relation_id"
    ][0]
    manual_run_id = create_mr_run(
        connection,
        config={"input": {"source_type": "manual"}},
    )

    rows = connection.execute(
        "SELECT id, relation_id, config_json FROM mr_runs ORDER BY id"
    ).fetchall()
    assert relation_id_column[3] == 0
    assert rows[0][1] == 7
    assert rows[1][0] == manual_run_id
    assert rows[1][1] is None


def test_gwas_dataset_selection_keeps_one_dataset_per_role_per_run():
    connection = _connection_with_relation()
    relation_id = connection.execute(
        "SELECT id FROM exposure_outcome_relations"
    ).fetchone()[0]
    run_id = create_mr_run(connection, relation_id=relation_id)
    first_dataset_id = upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-1",
            trait_name="Uric acid",
        ),
    )
    second_dataset_id = upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-2",
            trait_name="Serum urate",
        ),
    )

    first_selection_id = store_gwas_dataset_selection(
        connection,
        MRGWASDatasetSelection(
            mr_run_id=run_id,
            gwas_dataset_id=first_dataset_id,
            role="exposure",
            match_status="uncertain",
            confidence=0.6,
            query={"queries": ["uric acid"]},
            ai_reasoning_summary="initial candidate",
        ),
    )
    second_selection_id = store_gwas_dataset_selection(
        connection,
        MRGWASDatasetSelection(
            mr_run_id=run_id,
            gwas_dataset_id=second_dataset_id,
            role="exposure",
            match_status="selected",
            confidence=0.9,
            query={"queries": ["serum urate"]},
            ai_reasoning_summary="better candidate",
        ),
    )

    rows = connection.execute("""
        SELECT id, gwas_dataset_id, role, match_status, confidence, query_json
        FROM mr_gwas_dataset_selections
        """).fetchall()
    assert first_selection_id == second_selection_id
    assert rows == [
        (
            first_selection_id,
            second_dataset_id,
            "exposure",
            "selected",
            0.9,
            '{"queries": ["serum urate"]}',
        )
    ]


def test_mr_results_keep_one_row_per_method_per_run():
    connection = _connection_with_relation()
    relation_id = connection.execute(
        "SELECT id FROM exposure_outcome_relations"
    ).fetchone()[0]
    run_id = create_mr_run(connection, relation_id=relation_id)

    store_mr_results(
        connection,
        [
            MRResult(
                mr_run_id=run_id,
                method_name="IVW",
                estimate=1.0,
                standard_error=0.2,
                p_value=0.03,
                snp_count=5,
            )
        ],
    )
    store_mr_results(
        connection,
        [
            MRResult(
                mr_run_id=run_id,
                method_name="IVW",
                estimate=1.1,
                standard_error=0.25,
                p_value=0.02,
                snp_count=6,
            )
        ],
    )

    rows = connection.execute(
        "SELECT method_name, estimate, standard_error, p_value, snp_count FROM mr_results"
    ).fetchall()
    assert rows == [("IVW", 1.1, 0.25, 0.02, 6)]


def test_opengwas_cache_uses_stable_request_paths(tmp_path):
    cache = OpenGWASCache(tmp_path)
    params = {"query": "serum urate", "population": "EUR"}

    first_path = cache.write_json(
        "gwas/search", params, {"results": [{"id": "ieu-a-2"}]}
    )
    second_path = cache.response_path(
        "gwas/search", {"population": "EUR", "query": "serum urate"}
    )

    assert first_path == second_path
    assert cache.read_json("gwas/search", params) == {"results": [{"id": "ieu-a-2"}]}


def _connection_with_relation() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)

    literature_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="1",
            pmcid=None,
            doi=None,
            title="Article 1",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Gut microbiota affects serum urate.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    section_id = connection.execute(
        "SELECT id FROM literature_sections WHERE literature_id = ?",
        (literature_id,),
    ).fetchone()[0]
    text_unit = TextUnit(
        literature_id=literature_id,
        section_id=section_id,
        label="Article 1: Abstract",
        text="Gut microbiota affects serum urate.",
    )
    exposure = ExtractedEntity(
        entity_text="Gut microbiota",
        start_offset=0,
        end_offset=14,
        confidence=0.9,
        text_unit=text_unit,
    )
    outcome = ExtractedEntity(
        entity_text="serum urate",
        start_offset=23,
        end_offset=34,
        confidence=0.9,
        text_unit=text_unit,
    )
    relation = ExposureOutcomeRelation(
        exposure=exposure,
        outcome=outcome,
        confidence=0.8,
        status="candidate",
    )
    run_id = create_extraction_run(connection, method_type="fake", record_count=1)
    store_extraction_results(
        connection,
        run_id,
        ExtractionResult(
            run_id=run_id,
            entities=[exposure, outcome],
            relations=[relation],
            evidence=[
                RelationEvidence(
                    relation=relation,
                    text_unit=text_unit,
                    evidence_text="Gut microbiota affects serum urate.",
                    start_offset=0,
                    end_offset=35,
                )
            ],
        ),
    )
    return connection
