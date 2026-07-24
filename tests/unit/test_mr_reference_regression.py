from __future__ import annotations

import json
import math
from pathlib import Path

from mr_analysis.methods import run_mr_methods
from mr_analysis.models import MRHarmonizedSNP

FIXTURE = Path(__file__).parents[1] / "fixtures" / "mr_reference_results.json"


def test_mr_estimators_match_frozen_analytical_reference():
    reference = json.loads(FIXTURE.read_text(encoding="utf-8"))
    snps = [
        MRHarmonizedSNP(
            mr_run_id=1,
            snp=row[0],
            exposure_beta=row[1],
            exposure_standard_error=row[2],
            outcome_beta=row[3],
            outcome_standard_error=row[4],
            effect_allele="A",
            other_allele="G",
            harmonization_status="retained",
        )
        for row in reference["snps"]
    ]

    results = run_mr_methods(snps, mr_run_id=1)

    for result in results:
        expected = reference["expected"][result.method_name]
        for field in ("estimate", "standard_error", "p_value"):
            assert math.isclose(
                getattr(result, field),
                expected[field],
                rel_tol=1e-6,
                abs_tol=1e-10,
            )
        diagnostic_name = {
            "IVW": "q_statistic",
            "MR-Egger": "intercept",
        }.get(result.method_name)
        if diagnostic_name:
            assert math.isclose(
                result.diagnostics[diagnostic_name],
                expected[diagnostic_name],
                rel_tol=1e-6,
                abs_tol=1e-10,
            )
