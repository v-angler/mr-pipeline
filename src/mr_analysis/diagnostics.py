"""Deterministic MR instrument-strength and sensitivity diagnostics."""

from __future__ import annotations

from statistics import mean, median

from .methods import MRMethodError, run_ivw
from .models import MRHarmonizedSNP, MRInstrument, MRSensitivityResult
from .preparation import retained_harmonized_snps


def instrument_strength_results(
    instruments: list[MRInstrument],
    *,
    mr_run_id: int,
    weak_threshold: float = 10.0,
) -> list[MRSensitivityResult]:
    """Calculate per-instrument and aggregate first-stage F statistics."""
    rows = []
    values = []
    for instrument in instruments:
        if instrument.standard_error <= 0:
            continue
        f_statistic = (instrument.beta / instrument.standard_error) ** 2
        values.append(f_statistic)
        rows.append(
            MRSensitivityResult(
                mr_run_id=mr_run_id,
                analysis_type="instrument_strength",
                snp=instrument.snp,
                details={
                    "f_statistic": f_statistic,
                    "weak": f_statistic < weak_threshold,
                    "weak_threshold": weak_threshold,
                },
            )
        )
    rows.append(
        MRSensitivityResult(
            mr_run_id=mr_run_id,
            analysis_type="instrument_strength_summary",
            details={
                "count": len(values),
                "minimum_f": min(values) if values else None,
                "median_f": median(values) if values else None,
                "mean_f": mean(values) if values else None,
                "weak_count": sum(value < weak_threshold for value in values),
                "weak_threshold": weak_threshold,
            },
        )
    )
    return rows


def leave_one_out_results(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
) -> list[MRSensitivityResult]:
    """Re-run IVW after excluding each retained SNP in turn."""
    usable = retained_harmonized_snps(harmonized_snps)
    if len(usable) < 3:
        return [
            MRSensitivityResult(
                mr_run_id=mr_run_id,
                analysis_type="leave_one_out_summary",
                details={
                    "status": "insufficient_data",
                    "reason": "At least three retained SNPs are required.",
                },
            )
        ]
    rows = []
    for omitted in usable:
        subset = [snp for snp in usable if snp is not omitted]
        try:
            result = run_ivw(subset, mr_run_id=mr_run_id)
        except MRMethodError as error:
            rows.append(
                MRSensitivityResult(
                    mr_run_id=mr_run_id,
                    analysis_type="leave_one_out",
                    snp=omitted.snp,
                    details={"status": "failed", "reason": str(error)},
                )
            )
            continue
        rows.append(
            MRSensitivityResult(
                mr_run_id=mr_run_id,
                analysis_type="leave_one_out",
                snp=omitted.snp,
                estimate=result.estimate,
                standard_error=result.standard_error,
                p_value=result.p_value,
                details={"status": "completed", "retained_count": len(subset)},
            )
        )
    return rows


def steiger_directionality_result(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
    exposure_sample_size: int | None,
    outcome_sample_size: int | None,
    exposure_is_binary: bool = False,
    outcome_is_binary: bool = False,
) -> MRSensitivityResult:
    """Compare approximate variance explained on both trait sides."""
    if exposure_is_binary or outcome_is_binary:
        return _unknown_steiger(mr_run_id, "binary_trait_scale_not_supported")
    if not exposure_sample_size or not outcome_sample_size:
        return _unknown_steiger(mr_run_id, "sample_size_missing")
    usable = [
        snp
        for snp in retained_harmonized_snps(harmonized_snps)
        if snp.exposure_effect_allele_frequency is not None
        and snp.outcome_effect_allele_frequency is not None
    ]
    if not usable:
        return _unknown_steiger(mr_run_id, "effect_allele_frequency_missing")
    exposure_r2 = sum(
        _variance_explained(
            snp.exposure_beta,
            float(snp.exposure_effect_allele_frequency),
        )
        for snp in usable
    )
    outcome_r2 = sum(
        _variance_explained(
            snp.outcome_beta,
            float(snp.outcome_effect_allele_frequency),
        )
        for snp in usable
    )
    direction = "correct" if exposure_r2 > outcome_r2 else "reverse"
    return MRSensitivityResult(
        mr_run_id=mr_run_id,
        analysis_type="steiger_directionality",
        details={
            "status": "completed",
            "direction": direction,
            "exposure_r2": exposure_r2,
            "outcome_r2": outcome_r2,
            "snp_count": len(usable),
            "exposure_sample_size": exposure_sample_size,
            "outcome_sample_size": outcome_sample_size,
            "scale_assumption": "standardized_quantitative_trait",
        },
    )


def _unknown_steiger(mr_run_id: int, reason: str) -> MRSensitivityResult:
    return MRSensitivityResult(
        mr_run_id=mr_run_id,
        analysis_type="steiger_directionality",
        details={"status": "unknown", "direction": "unknown", "reason": reason},
    )


def _variance_explained(beta: float, effect_allele_frequency: float) -> float:
    return 2 * effect_allele_frequency * (1 - effect_allele_frequency) * beta**2
