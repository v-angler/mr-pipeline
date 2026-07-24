from __future__ import annotations

import pytest

from mr_analysis.diagnostics import (
    instrument_strength_results,
    leave_one_out_results,
    steiger_directionality_result,
)
from mr_analysis.models import MRHarmonizedSNP, MRInstrument


def test_instrument_strength_reports_weak_instruments():
    results = instrument_strength_results(
        [
            _instrument("rs1", beta=0.2, standard_error=0.02),
            _instrument("rs2", beta=0.03, standard_error=0.02),
        ],
        mr_run_id=7,
    )

    summary = results[-1].details
    assert summary["minimum_f"] == pytest.approx(2.25)
    assert summary["weak_count"] == 1
    assert summary["mean_f"] == pytest.approx(51.125)


def test_leave_one_out_returns_one_ivw_result_per_snp():
    results = leave_one_out_results(
        [
            _harmonized("rs1", 0.1, 0.2),
            _harmonized("rs2", 0.2, 0.4),
            _harmonized("rs3", 0.3, 0.6),
        ],
        mr_run_id=7,
    )

    assert [result.snp for result in results] == ["rs1", "rs2", "rs3"]
    assert all(result.estimate == pytest.approx(2.0) for result in results)


def test_steiger_returns_unknown_without_required_metadata():
    result = steiger_directionality_result(
        [_harmonized("rs1", 0.1, 0.2, frequencies=False)],
        mr_run_id=7,
        exposure_sample_size=1000,
        outcome_sample_size=1000,
    )

    assert result.details["direction"] == "unknown"
    assert result.details["reason"] == "effect_allele_frequency_missing"


def test_steiger_compares_approximate_variance_explained():
    result = steiger_directionality_result(
        [_harmonized("rs1", 0.3, 0.05)],
        mr_run_id=7,
        exposure_sample_size=1000,
        outcome_sample_size=1000,
    )

    assert result.details["direction"] == "correct"
    assert result.details["exposure_r2"] > result.details["outcome_r2"]


def _instrument(snp: str, *, beta: float, standard_error: float) -> MRInstrument:
    return MRInstrument(
        mr_run_id=7,
        snp=snp,
        effect_allele="A",
        other_allele="G",
        beta=beta,
        standard_error=standard_error,
        p_value=1e-9,
    )


def _harmonized(
    snp: str,
    exposure_beta: float,
    outcome_beta: float,
    *,
    frequencies: bool = True,
) -> MRHarmonizedSNP:
    return MRHarmonizedSNP(
        mr_run_id=7,
        snp=snp,
        exposure_beta=exposure_beta,
        exposure_standard_error=0.02,
        outcome_beta=outcome_beta,
        outcome_standard_error=0.05,
        effect_allele="A",
        other_allele="G",
        harmonization_status="retained",
        exposure_effect_allele_frequency=0.4 if frequencies else None,
        outcome_effect_allele_frequency=0.4 if frequencies else None,
    )
