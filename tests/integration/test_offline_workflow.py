from __future__ import annotations

import json
import zipfile
from pathlib import Path

from exposure_outcome import extract_exposure_outcome_relations
from lit_mining.models import LiteratureRecord, LiteratureSection
from mr_analysis import (
    GWASDataset,
    GWASSNPAssociation,
    TraitMatchTarget,
    initialize_mr_schema,
    run_mr_analysis,
)
from storage.database import connect_database
from storage.literature import initialize_literature_schema, upsert_literature_record
from webui.services import generate_mr_report


def test_offline_literature_to_mr_report_workflow(tmp_path):
    _write_project_config(tmp_path)
    config = {
        "paths": {"database_url": "sqlite:///data/pipeline.db"},
        "gwas": {"population": "EUR"},
        "mr": {
            "methods": ["ivw"],
            "instrument_p_value_threshold": 5e-8,
            "min_instruments": 3,
            "clump": {"enabled": True, "r2": 0.001, "kb": 5000},
            "harmonization": {"remove_palindromic": False},
        },
        "random_seed": 7,
    }
    connection = connect_database(config, tmp_path)
    initialize_literature_schema(connection)
    literature_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="offline-1",
            pmcid=None,
            doi=None,
            title="Offline causal statement",
            available_text_level="abstract",
            source_database="fixture",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="Smoking increases lung cancer risk.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    extraction = extract_exposure_outcome_relations(
        connection,
        method_type="rule_based",
        extraction_config={
            "use_default_terms": False,
            "exposure_terms": ["smoking"],
            "outcome_terms": ["lung cancer risk"],
        },
        literature_ids=[literature_id],
    )
    relation_id = connection.execute(
        "SELECT id FROM exposure_outcome_relations"
    ).fetchone()[0]

    initialize_mr_schema(connection)
    search_client = _FakeTraitSearchClient()
    analysis_client = _FakeAnalysisClient()
    result = run_mr_analysis(
        relation_id=relation_id,
        connection=connection,
        exposure=TraitMatchTarget(role="exposure", entity_text="smoking"),
        outcome=TraitMatchTarget(role="outcome", entity_text="lung cancer risk"),
        search_client=search_client,
        analysis_client=analysis_client,
        config=config,
        persist=True,
        run_methods=True,
    )
    connection.close()

    assert extraction.run_id is not None
    assert result.status == "completed"
    report = generate_mr_report(tmp_path, int(result.mr_run_id))
    bundle = (
        tmp_path
        / "reports"
        / "mr_runs"
        / str(result.mr_run_id)
        / report["content_hash"]
    )
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["dataset_ids"] == ["fixture-exposure", "fixture-outcome"]
    assert {"forest.png", "forest.svg", "report.html"} <= set(manifest["files"])
    with zipfile.ZipFile(bundle / "report_bundle.zip") as archive:
        assert {"manifest.json", "mr_results.csv", "report.html"} <= set(
            archive.namelist()
        )


def _write_project_config(project_root: Path) -> None:
    config_dir = project_root / "config"
    config_dir.mkdir()
    (config_dir / "default.yml").write_text(
        """
paths:
  database_url: sqlite:///data/pipeline.db
  reports_dir: reports
gwas:
  population: EUR
mr:
  sensitivity: {}
""".strip(),
        encoding="utf-8",
    )


class _FakeTraitSearchClient:
    def search_traits(self, query, **kwargs):
        if "smoking" in query:
            return [
                GWASDataset(
                    provider="fixture",
                    provider_dataset_id="fixture-exposure",
                    trait_name="Smoking initiation",
                    population="European",
                    sample_size=100_000,
                )
            ]
        return [
            GWASDataset(
                provider="fixture",
                provider_dataset_id="fixture-outcome",
                trait_name="Lung cancer risk",
                population="European",
                sample_size=200_000,
            )
        ]


class _FakeAnalysisClient:
    def fetch_top_hits(self, dataset_id, **kwargs):
        return [
            _association(dataset_id, "rs1", 0.1, 0.2),
            _association(dataset_id, "rs2", 0.2, 0.4),
            _association(dataset_id, "rs3", 0.3, 0.6),
        ]

    def clump_variants(self, variants, p_values, **kwargs):
        return variants

    def fetch_associations(self, variants, dataset_id, **kwargs):
        return [
            _association(dataset_id, "rs1", 0.1, 0.2, standard_error=0.05),
            _association(dataset_id, "rs2", 0.2, 0.4, standard_error=0.05),
            _association(dataset_id, "rs3", 0.3, 0.6, standard_error=0.05),
        ]


def _association(
    dataset_id: str,
    snp: str,
    exposure_beta: float,
    outcome_beta: float,
    *,
    standard_error: float = 0.02,
) -> GWASSNPAssociation:
    beta = outcome_beta if dataset_id == "fixture-outcome" else exposure_beta
    return GWASSNPAssociation(
        provider_dataset_id=dataset_id,
        snp=snp,
        effect_allele="A",
        other_allele="G",
        beta=beta,
        standard_error=standard_error,
        p_value=1e-9,
    )
