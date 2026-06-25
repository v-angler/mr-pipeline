from __future__ import annotations

import pytest

from mr_analysis.methods import MRMethodError, run_ivw, run_mr_methods
from mr_analysis.models import MRHarmonizedSNP


def test_run_mr_methods_returns_configured_method_results():
    harmonized_snps = [
        _snp("rs1", exposure_beta=0.1, outcome_beta=0.2),
        _snp("rs2", exposure_beta=0.2, outcome_beta=0.4),
        _snp("rs3", exposure_beta=0.3, outcome_beta=0.6),
    ]

    results = run_mr_methods(
        harmonized_snps,
        mr_run_id=9,
        method_names=["ivw", "mr_egger", "weighted_median"],
        min_instruments=3,
    )

    assert [result.method_name for result in results] == [
        "IVW",
        "MR-Egger",
        "Weighted median",
    ]
    assert all(result.mr_run_id == 9 for result in results)
    assert all(result.snp_count == 3 for result in results)
    assert results[0].estimate == pytest.approx(2.0)
    assert results[2].estimate == pytest.approx(2.0)


def test_run_ivw_filters_removed_snps():
    result = run_ivw(
        [
            _snp("rs1", exposure_beta=0.1, outcome_beta=0.2),
            _snp("rs2", exposure_beta=0.2, outcome_beta=0.4, status="removed"),
        ],
        mr_run_id=1,
    )

    assert result.snp_count == 1
    assert result.estimate == pytest.approx(2.0)
    assert result.diagnostics["q_df"] == 0
    assert result.diagnostics["q_p_value"] == pytest.approx(1.0)


def test_run_ivw_reports_heterogeneity_degrees_of_freedom_and_p_value():
    result = run_ivw(
        [
            _snp("rs1", exposure_beta=0.1, outcome_beta=0.2),
            _snp("rs2", exposure_beta=0.2, outcome_beta=0.1),
            _snp("rs3", exposure_beta=0.3, outcome_beta=0.9),
        ],
        mr_run_id=1,
    )

    assert result.diagnostics["q_df"] == 2
    assert 0 <= result.diagnostics["q_p_value"] <= 1


def test_run_mr_methods_requires_minimum_usable_snps():
    with pytest.raises(MRMethodError, match="usable harmonized SNPs"):
        run_mr_methods(
            [_snp("rs1", exposure_beta=0.1, outcome_beta=0.2)],
            mr_run_id=1,
            min_instruments=3,
        )


def _snp(
    snp: str,
    *,
    exposure_beta: float,
    outcome_beta: float,
    status: str = "retained",
) -> MRHarmonizedSNP:
    return MRHarmonizedSNP(
        mr_run_id=1,
        snp=snp,
        exposure_beta=exposure_beta,
        exposure_standard_error=0.02,
        outcome_beta=outcome_beta,
        outcome_standard_error=0.05,
        effect_allele="A",
        other_allele="G",
        harmonization_status=status,
    )
