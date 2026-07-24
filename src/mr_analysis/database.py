"""SQLite persistence for Mendelian randomization analysis."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .models import (
    GWASDataset,
    MRGWASDatasetSelection,
    MRHarmonizedSNP,
    MRInstrument,
    MRResult,
    MRRun,
    MRSensitivityResult,
)


def initialize_mr_schema(connection: sqlite3.Connection) -> None:
    """Create MR analysis tables and indexes if they do not already exist."""
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS gwas_datasets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            provider_dataset_id TEXT NOT NULL,
            trait_name TEXT NOT NULL,
            population TEXT,
            sample_size INTEGER,
            case_count INTEGER,
            control_count INTEGER,
            genome_build TEXT,
            metadata_json TEXT NOT NULL,
            retrieved_at TEXT NOT NULL,
            UNIQUE (provider, provider_dataset_id)
        );

        CREATE TABLE IF NOT EXISTS mr_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            relation_id INTEGER,
            status TEXT NOT NULL,
            failure_reason TEXT,
            failure_message TEXT,
            config_json TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            instrument_count INTEGER NOT NULL DEFAULT 0,
            harmonized_snp_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (relation_id) REFERENCES exposure_outcome_relations(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS mr_gwas_dataset_selections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            gwas_dataset_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            entity_normalization_id INTEGER,
            match_status TEXT NOT NULL,
            confidence REAL,
            query_json TEXT NOT NULL,
            ai_reasoning_summary TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            FOREIGN KEY (gwas_dataset_id) REFERENCES gwas_datasets(id) ON DELETE RESTRICT,
            FOREIGN KEY (entity_normalization_id) REFERENCES entity_normalizations(id) ON DELETE SET NULL,
            UNIQUE (mr_run_id, role)
        );

        CREATE TABLE IF NOT EXISTS mr_instruments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            snp TEXT NOT NULL,
            effect_allele TEXT NOT NULL,
            other_allele TEXT NOT NULL,
            beta REAL NOT NULL,
            standard_error REAL NOT NULL,
            p_value REAL NOT NULL,
            effect_allele_frequency REAL,
            clumping_status TEXT NOT NULL,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            UNIQUE (mr_run_id, snp, effect_allele, other_allele)
        );

        CREATE TABLE IF NOT EXISTS mr_harmonized_snps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            snp TEXT NOT NULL,
            exposure_beta REAL NOT NULL,
            exposure_standard_error REAL NOT NULL,
            outcome_beta REAL NOT NULL,
            outcome_standard_error REAL NOT NULL,
            effect_allele TEXT NOT NULL,
            other_allele TEXT NOT NULL,
            harmonization_status TEXT NOT NULL,
            remove_reason TEXT,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            UNIQUE (mr_run_id, snp, effect_allele, other_allele)
        );

        CREATE TABLE IF NOT EXISTS mr_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            method_name TEXT NOT NULL,
            estimate REAL NOT NULL,
            standard_error REAL NOT NULL,
            p_value REAL NOT NULL,
            snp_count INTEGER NOT NULL,
            diagnostics_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            UNIQUE (mr_run_id, method_name)
        );

        CREATE TABLE IF NOT EXISTS mr_sensitivity_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            analysis_type TEXT NOT NULL,
            snp TEXT,
            estimate REAL,
            standard_error REAL,
            p_value REAL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            UNIQUE (mr_run_id, analysis_type, snp)
        );

        CREATE INDEX IF NOT EXISTS idx_gwas_datasets_provider
        ON gwas_datasets(provider);

        CREATE INDEX IF NOT EXISTS idx_gwas_datasets_provider_dataset_id
        ON gwas_datasets(provider_dataset_id);

        CREATE INDEX IF NOT EXISTS idx_gwas_datasets_trait_name
        ON gwas_datasets(trait_name);

        CREATE INDEX IF NOT EXISTS idx_gwas_datasets_population
        ON gwas_datasets(population);

        CREATE INDEX IF NOT EXISTS idx_mr_runs_relation_id
        ON mr_runs(relation_id);

        CREATE INDEX IF NOT EXISTS idx_mr_runs_status
        ON mr_runs(status);

        CREATE INDEX IF NOT EXISTS idx_mr_runs_failure_reason
        ON mr_runs(failure_reason);

        CREATE INDEX IF NOT EXISTS idx_mr_dataset_selections_run_id
        ON mr_gwas_dataset_selections(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_mr_dataset_selections_dataset_id
        ON mr_gwas_dataset_selections(gwas_dataset_id);

        CREATE INDEX IF NOT EXISTS idx_mr_dataset_selections_role
        ON mr_gwas_dataset_selections(role);

        CREATE INDEX IF NOT EXISTS idx_mr_dataset_selections_normalization_id
        ON mr_gwas_dataset_selections(entity_normalization_id);

        CREATE INDEX IF NOT EXISTS idx_mr_dataset_selections_match_status
        ON mr_gwas_dataset_selections(match_status);

        CREATE INDEX IF NOT EXISTS idx_mr_instruments_run_id
        ON mr_instruments(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_mr_instruments_snp
        ON mr_instruments(snp);

        CREATE INDEX IF NOT EXISTS idx_mr_instruments_clumping_status
        ON mr_instruments(clumping_status);

        CREATE INDEX IF NOT EXISTS idx_mr_harmonized_snps_run_id
        ON mr_harmonized_snps(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_mr_harmonized_snps_snp
        ON mr_harmonized_snps(snp);

        CREATE INDEX IF NOT EXISTS idx_mr_harmonized_snps_status
        ON mr_harmonized_snps(harmonization_status);

        CREATE INDEX IF NOT EXISTS idx_mr_results_run_id
        ON mr_results(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_mr_results_method_name
        ON mr_results(method_name);

        CREATE INDEX IF NOT EXISTS idx_mr_sensitivity_results_run_id
        ON mr_sensitivity_results(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_mr_sensitivity_results_type
        ON mr_sensitivity_results(analysis_type);
        """)
    connection.commit()
    _ensure_column(
        connection,
        "mr_harmonized_snps",
        "exposure_effect_allele_frequency",
        "REAL",
    )
    _ensure_column(
        connection,
        "mr_harmonized_snps",
        "outcome_effect_allele_frequency",
        "REAL",
    )
    _ensure_mr_runs_relation_id_nullable(connection)
    connection.executescript("""
        CREATE INDEX IF NOT EXISTS idx_mr_runs_relation_id
        ON mr_runs(relation_id);

        CREATE INDEX IF NOT EXISTS idx_mr_runs_status
        ON mr_runs(status);

        CREATE INDEX IF NOT EXISTS idx_mr_runs_failure_reason
        ON mr_runs(failure_reason);
        """)
    connection.commit()


def _ensure_mr_runs_relation_id_nullable(connection: sqlite3.Connection) -> None:
    columns = connection.execute("PRAGMA table_info(mr_runs)").fetchall()
    relation_id_column = next(
        (column for column in columns if column[1] == "relation_id"),
        None,
    )
    if relation_id_column is None or not int(relation_id_column[3]):
        return

    foreign_keys_enabled = int(connection.execute("PRAGMA foreign_keys").fetchone()[0])
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.executescript("""
        CREATE TABLE mr_runs_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            relation_id INTEGER,
            status TEXT NOT NULL,
            failure_reason TEXT,
            failure_message TEXT,
            config_json TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            instrument_count INTEGER NOT NULL DEFAULT 0,
            harmonized_snp_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (relation_id) REFERENCES exposure_outcome_relations(id) ON DELETE CASCADE
        );

        INSERT INTO mr_runs_new (
            id, relation_id, status, failure_reason, failure_message,
            config_json, started_at, finished_at, instrument_count,
            harmonized_snp_count
        )
        SELECT
            id, relation_id, status, failure_reason, failure_message,
            config_json, started_at, finished_at, instrument_count,
            harmonized_snp_count
        FROM mr_runs;

        DROP TABLE mr_runs;
        ALTER TABLE mr_runs_new RENAME TO mr_runs;
        """)
    if foreign_keys_enabled:
        connection.execute("PRAGMA foreign_keys = ON")
    connection.commit()


def upsert_gwas_dataset(connection: sqlite3.Connection, dataset: GWASDataset) -> int:
    """Insert or update one provider GWAS dataset metadata row."""
    retrieved_at = dataset.retrieved_at or _utc_now()
    connection.execute(
        """
        INSERT INTO gwas_datasets (
            provider, provider_dataset_id, trait_name, population, sample_size,
            case_count, control_count, genome_build, metadata_json, retrieved_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(provider, provider_dataset_id) DO UPDATE SET
            trait_name = excluded.trait_name,
            population = excluded.population,
            sample_size = excluded.sample_size,
            case_count = excluded.case_count,
            control_count = excluded.control_count,
            genome_build = excluded.genome_build,
            metadata_json = excluded.metadata_json,
            retrieved_at = excluded.retrieved_at
        """,
        (
            dataset.provider,
            dataset.provider_dataset_id,
            dataset.trait_name,
            dataset.population,
            dataset.sample_size,
            dataset.case_count,
            dataset.control_count,
            dataset.genome_build,
            _json_dumps(dataset.metadata),
            retrieved_at,
        ),
    )
    row = connection.execute(
        """
        SELECT id
        FROM gwas_datasets
        WHERE provider = ?
          AND provider_dataset_id = ?
        """,
        (dataset.provider, dataset.provider_dataset_id),
    ).fetchone()
    connection.commit()
    dataset.id = int(row[0])
    dataset.retrieved_at = retrieved_at
    return dataset.id


def create_mr_run(
    connection: sqlite3.Connection,
    *,
    relation_id: int | None = None,
    config: dict[str, Any] | None = None,
    status: str = "running",
) -> int:
    """Create metadata for one MR analysis run."""
    cursor = connection.execute(
        """
        INSERT INTO mr_runs (relation_id, status, config_json, started_at)
        VALUES (?, ?, ?, ?)
        """,
        (relation_id, status, _json_dumps(config or {}), _utc_now()),
    )
    connection.commit()
    return int(cursor.lastrowid)


def load_mr_run(connection: sqlite3.Connection, run_id: int) -> MRRun | None:
    """Load one MR run metadata row."""
    row = connection.execute(
        """
        SELECT
            id, relation_id, status, failure_reason, failure_message,
            config_json, started_at, finished_at, instrument_count,
            harmonized_snp_count
        FROM mr_runs
        WHERE id = ?
        """,
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    return MRRun(
        id=int(row[0]),
        relation_id=int(row[1]) if row[1] is not None else None,
        status=row[2],
        failure_reason=row[3],
        failure_message=row[4],
        config=json.loads(row[5]),
        started_at=row[6],
        finished_at=row[7],
        instrument_count=int(row[8]),
        harmonized_snp_count=int(row[9]),
    )


def finish_mr_run(
    connection: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    failure_reason: str | None = None,
    failure_message: str | None = None,
    instrument_count: int | None = None,
    harmonized_snp_count: int | None = None,
) -> None:
    """Update MR run terminal status and summary counters."""
    connection.execute(
        """
        UPDATE mr_runs
        SET status = ?,
            failure_reason = ?,
            failure_message = ?,
            finished_at = ?,
            instrument_count = COALESCE(?, instrument_count),
            harmonized_snp_count = COALESCE(?, harmonized_snp_count)
        WHERE id = ?
        """,
        (
            status,
            failure_reason,
            failure_message,
            _utc_now(),
            instrument_count,
            harmonized_snp_count,
            run_id,
        ),
    )
    connection.commit()


def mark_stale_mr_runs_failed(
    connection: sqlite3.Connection,
    *,
    started_before: str,
    failure_reason: str = "stale_running",
    failure_message: str = "MR run was still running after the stale-run cutoff.",
) -> int:
    """Mark old non-terminal MR runs as failed."""
    cursor = connection.execute(
        """
        UPDATE mr_runs
        SET status = 'failed',
            failure_reason = ?,
            failure_message = ?,
            finished_at = ?
        WHERE status IN ('created', 'running')
          AND finished_at IS NULL
          AND started_at < ?
        """,
        (
            failure_reason,
            failure_message,
            _utc_now(),
            started_before,
        ),
    )
    connection.commit()
    return int(cursor.rowcount)


def store_gwas_dataset_selection(
    connection: sqlite3.Connection,
    selection: MRGWASDatasetSelection,
) -> int:
    """Store the selected exposure or outcome GWAS dataset for a run."""
    connection.execute(
        """
        INSERT INTO mr_gwas_dataset_selections (
            mr_run_id, gwas_dataset_id, role, entity_normalization_id,
            match_status, confidence, query_json, ai_reasoning_summary, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(mr_run_id, role) DO UPDATE SET
            gwas_dataset_id = excluded.gwas_dataset_id,
            entity_normalization_id = excluded.entity_normalization_id,
            match_status = excluded.match_status,
            confidence = excluded.confidence,
            query_json = excluded.query_json,
            ai_reasoning_summary = excluded.ai_reasoning_summary,
            created_at = excluded.created_at
        """,
        (
            selection.mr_run_id,
            selection.gwas_dataset_id,
            selection.role,
            selection.entity_normalization_id,
            selection.match_status,
            selection.confidence,
            _json_dumps(selection.query),
            selection.ai_reasoning_summary,
            _utc_now(),
        ),
    )
    row = connection.execute(
        """
        SELECT id
        FROM mr_gwas_dataset_selections
        WHERE mr_run_id = ?
          AND role = ?
        """,
        (selection.mr_run_id, selection.role),
    ).fetchone()
    connection.commit()
    selection.id = int(row[0])
    return selection.id


def store_mr_instruments(
    connection: sqlite3.Connection,
    instruments: list[MRInstrument],
) -> None:
    """Persist exposure-side instruments for one or more MR runs."""
    for instrument in instruments:
        cursor = connection.execute(
            """
            INSERT INTO mr_instruments (
                mr_run_id, snp, effect_allele, other_allele, beta,
                standard_error, p_value, effect_allele_frequency, clumping_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                instrument.mr_run_id,
                instrument.snp,
                instrument.effect_allele,
                instrument.other_allele,
                instrument.beta,
                instrument.standard_error,
                instrument.p_value,
                instrument.effect_allele_frequency,
                instrument.clumping_status,
            ),
        )
        instrument.id = int(cursor.lastrowid)
    connection.commit()


def store_mr_harmonized_snps(
    connection: sqlite3.Connection,
    harmonized_snps: list[MRHarmonizedSNP],
) -> None:
    """Persist harmonized exposure/outcome SNP associations."""
    for harmonized_snp in harmonized_snps:
        cursor = connection.execute(
            """
            INSERT INTO mr_harmonized_snps (
                mr_run_id, snp, exposure_beta, exposure_standard_error,
                outcome_beta, outcome_standard_error, effect_allele,
                other_allele, harmonization_status,
                exposure_effect_allele_frequency,
                outcome_effect_allele_frequency, remove_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                harmonized_snp.mr_run_id,
                harmonized_snp.snp,
                harmonized_snp.exposure_beta,
                harmonized_snp.exposure_standard_error,
                harmonized_snp.outcome_beta,
                harmonized_snp.outcome_standard_error,
                harmonized_snp.effect_allele,
                harmonized_snp.other_allele,
                harmonized_snp.harmonization_status,
                harmonized_snp.exposure_effect_allele_frequency,
                harmonized_snp.outcome_effect_allele_frequency,
                harmonized_snp.remove_reason,
            ),
        )
        harmonized_snp.id = int(cursor.lastrowid)
    connection.commit()


def store_mr_results(connection: sqlite3.Connection, results: list[MRResult]) -> None:
    """Persist method-specific MR estimates."""
    for result in results:
        connection.execute(
            """
            INSERT INTO mr_results (
                mr_run_id, method_name, estimate, standard_error,
                p_value, snp_count, diagnostics_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(mr_run_id, method_name) DO UPDATE SET
                estimate = excluded.estimate,
                standard_error = excluded.standard_error,
                p_value = excluded.p_value,
                snp_count = excluded.snp_count,
                diagnostics_json = excluded.diagnostics_json,
                created_at = excluded.created_at
            """,
            (
                result.mr_run_id,
                result.method_name,
                result.estimate,
                result.standard_error,
                result.p_value,
                result.snp_count,
                _json_dumps(result.diagnostics),
                _utc_now(),
            ),
        )
        row = connection.execute(
            """
            SELECT id
            FROM mr_results
            WHERE mr_run_id = ?
              AND method_name = ?
            """,
            (result.mr_run_id, result.method_name),
        ).fetchone()
        result.id = int(row[0])
    connection.commit()


def store_mr_sensitivity_results(
    connection: sqlite3.Connection,
    results: list[MRSensitivityResult],
) -> None:
    """Persist run-level and SNP-level sensitivity diagnostics."""
    for result in results:
        connection.execute(
            """
            INSERT INTO mr_sensitivity_results (
                mr_run_id, analysis_type, snp, estimate, standard_error,
                p_value, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(mr_run_id, analysis_type, snp) DO UPDATE SET
                estimate = excluded.estimate,
                standard_error = excluded.standard_error,
                p_value = excluded.p_value,
                details_json = excluded.details_json,
                created_at = excluded.created_at
            """,
            (
                result.mr_run_id,
                result.analysis_type,
                result.snp,
                result.estimate,
                result.standard_error,
                result.p_value,
                _json_dumps(result.details),
                _utc_now(),
            ),
        )
        row = connection.execute(
            """
            SELECT id FROM mr_sensitivity_results
            WHERE mr_run_id = ? AND analysis_type = ? AND snp IS ?
            """,
            (result.mr_run_id, result.analysis_type, result.snp),
        ).fetchone()
        result.id = int(row[0])
    connection.commit()


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    definition: str,
) -> None:
    columns = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in columns:
        connection.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
        )
        connection.commit()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True)
