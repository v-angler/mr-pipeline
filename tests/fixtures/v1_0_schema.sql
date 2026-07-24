CREATE TABLE legacy_marker (
    id INTEGER PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT INTO legacy_marker (id, value) VALUES (1, 'preserve-me');

CREATE TABLE literature_retrieval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    max_records INTEGER NOT NULL,
    record_count INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

INSERT INTO literature_retrieval_runs (
    query, max_records, record_count, created_at
) VALUES ('legacy query', 10, 0, '2025-01-01T00:00:00+00:00');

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
    relation_id, status, config_json, started_at,
    instrument_count, harmonized_snp_count
) VALUES (
    7, 'completed', '{}', '2025-01-01T00:00:00+00:00', 3, 3
);

CREATE TABLE mr_harmonized_snps (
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
    UNIQUE (mr_run_id, snp, effect_allele, other_allele)
);

INSERT INTO mr_harmonized_snps (
    mr_run_id, snp, exposure_beta, exposure_standard_error,
    outcome_beta, outcome_standard_error, effect_allele, other_allele,
    harmonization_status
) VALUES (1, 'rs1', 0.1, 0.02, 0.2, 0.05, 'A', 'G', 'retained');
