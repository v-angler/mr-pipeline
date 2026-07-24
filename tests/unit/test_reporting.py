from __future__ import annotations

import json
import zipfile

from reporting.generator import generate_report_bundle


def test_generate_report_bundle_is_content_addressed_and_reusable(tmp_path):
    detail = {
        "run": {
            "id": 4,
            "status": "completed",
            "config": {
                "random_seed": 7,
                "gwas": {
                    "population": "EUR",
                    "opengwas_jwt": "must-not-leak",
                },
            },
        },
        "selections": [{"role": "exposure", "provider_dataset_id": "ieu-a-1"}],
        "instruments": [{"snp": "rs1", "beta": 0.1}],
        "harmonized_snps": [
            {
                "snp": "rs1",
                "exposure_beta": 0.1,
                "outcome_beta": 0.2,
                "outcome_standard_error": 0.05,
                "harmonization_status": "retained",
            }
        ],
        "results": [
            {
                "method_name": "IVW",
                "estimate": 2.0,
                "standard_error": 0.2,
                "p_value": 0.001,
                "snp_count": 3,
            }
        ],
        "sensitivity": {"summary": "Suggestive result."},
        "sensitivity_results": [],
        "evidence_context": None,
    }

    first = generate_report_bundle(detail, reports_root=tmp_path)
    detail["reports"] = [{"id": 99, "content_hash": first["content_hash"]}]
    second = generate_report_bundle(detail, reports_root=tmp_path)

    assert first == second
    bundle = tmp_path / "mr_runs" / "4" / first["content_hash"]
    assert (bundle / "report.html").exists()
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["mr_run_id"] == 4
    assert manifest["dataset_ids"] == ["ieu-a-1"]
    assert manifest["analysis_config"]["gwas"]["opengwas_jwt"] == "[redacted]"
    assert manifest["software_versions"]["python"]
    assert len(manifest["input_sha256"]) == 64
    assert (bundle / "scatter.png").exists()
    assert (bundle / "scatter.svg").exists()
    assert "scatter.svg" in manifest["files"]
    with zipfile.ZipFile(bundle / "report_bundle.zip") as archive:
        assert "report.html" in archive.namelist()
        assert "mr_results.csv" in archive.namelist()
        assert "scatter.svg" in archive.namelist()
