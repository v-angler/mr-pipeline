"""MR estimation methods for harmonized summary data."""

from __future__ import annotations

import math
from collections.abc import Iterable

from .models import MRHarmonizedSNP, MRResult
from .preparation import retained_harmonized_snps


class MRMethodError(ValueError):
    """Raised when MR methods cannot be estimated from the supplied SNPs."""


def run_mr_methods(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
    method_names: Iterable[str] | None = None,
    min_instruments: int = 3,
) -> list[MRResult]:
    """Run configured MR methods on retained harmonized SNPs."""
    usable_snps = _usable_snps(retained_harmonized_snps(harmonized_snps))
    if len(usable_snps) < min_instruments:
        raise MRMethodError(
            f"At least {min_instruments} usable harmonized SNPs are required."
        )

    methods = list(method_names or ["ivw", "mr_egger", "weighted_median"])
    results = []
    for method_name in methods:
        normalized_name = _normalize_method_name(method_name)
        if normalized_name == "ivw":
            results.append(run_ivw(usable_snps, mr_run_id=mr_run_id))
        elif normalized_name == "mr_egger":
            results.append(run_mr_egger(usable_snps, mr_run_id=mr_run_id))
        elif normalized_name == "weighted_median":
            results.append(run_weighted_median(usable_snps, mr_run_id=mr_run_id))
        else:
            raise MRMethodError(f"Unsupported MR method: {method_name}")
    return results


def run_ivw(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
) -> MRResult:
    """Estimate inverse-variance weighted MR through the origin."""
    usable_snps = _usable_snps(harmonized_snps)
    denominator = sum(_weight(snp) * snp.exposure_beta**2 for snp in usable_snps)
    if denominator <= 0:
        raise MRMethodError("IVW denominator is zero.")

    numerator = sum(
        _weight(snp) * snp.exposure_beta * snp.outcome_beta for snp in usable_snps
    )
    estimate = numerator / denominator
    standard_error = math.sqrt(1 / denominator)
    p_value = _two_sided_normal_p_value(estimate / standard_error)
    q_statistic = sum(
        _weight(snp) * (snp.outcome_beta - estimate * snp.exposure_beta) ** 2
        for snp in usable_snps
    )
    q_df = max(len(usable_snps) - 1, 0)
    return MRResult(
        mr_run_id=mr_run_id,
        method_name="IVW",
        estimate=estimate,
        standard_error=standard_error,
        p_value=p_value,
        snp_count=len(usable_snps),
        diagnostics={
            "q_statistic": q_statistic,
            "q_df": q_df,
            "q_p_value": _chi_square_survival_p_value(q_statistic, q_df),
        },
    )


def run_mr_egger(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
) -> MRResult:
    """Estimate MR-Egger as weighted regression with an intercept."""
    usable_snps = _usable_snps(harmonized_snps)
    if len(usable_snps) < 3:
        raise MRMethodError("MR-Egger requires at least three usable SNPs.")

    weights = [_weight(snp) for snp in usable_snps]
    exposure = [snp.exposure_beta for snp in usable_snps]
    outcome = [snp.outcome_beta for snp in usable_snps]

    sum_w = sum(weights)
    sum_x = sum(w * x for w, x in zip(weights, exposure))
    sum_y = sum(w * y for w, y in zip(weights, outcome))
    sum_xx = sum(w * x * x for w, x in zip(weights, exposure))
    sum_xy = sum(w * x * y for w, x, y in zip(weights, exposure, outcome))
    determinant = sum_w * sum_xx - sum_x**2
    if determinant <= 0:
        raise MRMethodError("MR-Egger regression matrix is singular.")

    intercept = (sum_xx * sum_y - sum_x * sum_xy) / determinant
    estimate = (sum_w * sum_xy - sum_x * sum_y) / determinant
    standard_error = math.sqrt(sum_w / determinant)
    intercept_standard_error = math.sqrt(sum_xx / determinant)
    p_value = _two_sided_normal_p_value(estimate / standard_error)

    return MRResult(
        mr_run_id=mr_run_id,
        method_name="MR-Egger",
        estimate=estimate,
        standard_error=standard_error,
        p_value=p_value,
        snp_count=len(usable_snps),
        diagnostics={
            "intercept": intercept,
            "intercept_standard_error": intercept_standard_error,
            "intercept_p_value": _two_sided_normal_p_value(
                intercept / intercept_standard_error
            ),
        },
    )


def run_weighted_median(
    harmonized_snps: list[MRHarmonizedSNP],
    *,
    mr_run_id: int,
) -> MRResult:
    """Estimate MR using the weighted median of SNP ratio estimates."""
    usable_snps = _usable_snps(harmonized_snps)
    ratios = [
        (
            snp.outcome_beta / snp.exposure_beta,
            _ratio_weight(snp),
        )
        for snp in usable_snps
    ]
    ratios.sort(key=lambda item: item[0])
    total_weight = sum(weight for _, weight in ratios)
    if total_weight <= 0:
        raise MRMethodError("Weighted median total weight is zero.")

    cumulative_weight = 0.0
    estimate = ratios[-1][0]
    for ratio, weight in ratios:
        cumulative_weight += weight
        if cumulative_weight >= total_weight / 2:
            estimate = ratio
            break

    standard_error = math.sqrt(1 / total_weight)
    p_value = _two_sided_normal_p_value(estimate / standard_error)
    return MRResult(
        mr_run_id=mr_run_id,
        method_name="Weighted median",
        estimate=estimate,
        standard_error=standard_error,
        p_value=p_value,
        snp_count=len(usable_snps),
        diagnostics={},
    )


def _usable_snps(harmonized_snps: list[MRHarmonizedSNP]) -> list[MRHarmonizedSNP]:
    return [
        snp
        for snp in harmonized_snps
        if snp.harmonization_status == "retained"
        and snp.exposure_beta != 0
        and snp.outcome_standard_error > 0
    ]


def _weight(snp: MRHarmonizedSNP) -> float:
    return 1 / (snp.outcome_standard_error**2)


def _ratio_weight(snp: MRHarmonizedSNP) -> float:
    ratio_se = abs(snp.outcome_standard_error / snp.exposure_beta)
    if ratio_se == 0:
        return 0.0
    return 1 / (ratio_se**2)


def _normalize_method_name(method_name: str) -> str:
    return method_name.lower().replace("-", "_").replace(" ", "_")


def _two_sided_normal_p_value(z_score: float) -> float:
    return math.erfc(abs(z_score) / math.sqrt(2))


def _chi_square_survival_p_value(statistic: float, df: int) -> float:
    """Approximate chi-square upper-tail p-value with Wilson-Hilferty transform."""
    if df <= 0:
        return 1.0
    if statistic <= 0:
        return 1.0
    z_score = ((statistic / df) ** (1 / 3) - (1 - 2 / (9 * df))) / math.sqrt(
        2 / (9 * df)
    )
    return min(max(0.5 * math.erfc(z_score / math.sqrt(2)), 0.0), 1.0)
