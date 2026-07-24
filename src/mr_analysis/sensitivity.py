"""Conservative interpretation of persisted MR method results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SIGNIFICANCE_THRESHOLD = 0.05
Q_PER_DF_MODERATE_THRESHOLD = 1.25
Q_PER_DF_HIGH_THRESHOLD = 2.0


@dataclass(frozen=True)
class MRSensitivitySummary:
    """High-level quality and sensitivity interpretation for one MR run."""

    mr_signal: str
    method_consistency: str
    heterogeneity_status: str
    pleiotropy_status: str
    outlier_status: str
    steiger_direction: str
    evidence_strength: str
    interpretation: str
    summary: str
    diagnostics: dict[str, Any] = field(default_factory=dict)


def summarize_mr_sensitivity(
    results: list[dict[str, Any]],
    *,
    sensitivity_results: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
    p_value_threshold: float = SIGNIFICANCE_THRESHOLD,
) -> MRSensitivitySummary:
    """Summarize MR evidence quality from stored method results and diagnostics."""
    thresholds = _resolve_thresholds(
        config,
        fallback_p_value_threshold=p_value_threshold,
    )
    by_method = {
        _normalize_method_name(result.get("method_name", "")): result
        for result in results
    }
    ivw = by_method.get("ivw")
    egger = by_method.get("mr_egger")
    weighted_median = by_method.get("weighted_median")
    primary = ivw or next(iter(results), None)

    mr_signal = _mr_signal(
        primary,
        p_value_threshold=thresholds["p_value_threshold"],
    )
    method_consistency = _method_consistency(
        [result for result in (ivw, egger, weighted_median) if result is not None],
        p_value_threshold=thresholds["p_value_threshold"],
    )
    heterogeneity_status = _heterogeneity_status(
        ivw,
        q_p_value_threshold=thresholds["q_p_value_threshold"],
        q_per_df_moderate_threshold=thresholds["q_per_df_moderate_threshold"],
        q_per_df_high_threshold=thresholds["q_per_df_high_threshold"],
    )
    pleiotropy_status = _pleiotropy_status(
        egger,
        intercept_p_value_threshold=thresholds["egger_intercept_p_value_threshold"],
    )
    sensitivity_results = sensitivity_results or []
    outlier_status = _sensitivity_detail(
        sensitivity_results,
        "outlier_analysis",
        "status",
        "unknown",
    )
    steiger_direction = _sensitivity_detail(
        sensitivity_results,
        "steiger_directionality",
        "direction",
        "unknown",
    )
    evidence_strength = _evidence_strength(
        mr_signal=mr_signal,
        method_consistency=method_consistency,
        heterogeneity_status=heterogeneity_status,
        pleiotropy_status=pleiotropy_status,
        outlier_status=outlier_status,
        steiger_direction=steiger_direction,
        require_outlier_analysis_for_high_strength=thresholds[
            "require_outlier_analysis_for_high_strength"
        ],
        require_steiger_for_high_strength=thresholds[
            "require_steiger_for_high_strength"
        ],
    )
    interpretation = _interpretation(
        mr_signal=mr_signal,
        method_consistency=method_consistency,
        heterogeneity_status=heterogeneity_status,
        pleiotropy_status=pleiotropy_status,
        outlier_status=outlier_status,
        steiger_direction=steiger_direction,
        require_outlier_analysis_for_high_strength=thresholds[
            "require_outlier_analysis_for_high_strength"
        ],
        require_steiger_for_high_strength=thresholds[
            "require_steiger_for_high_strength"
        ],
    )
    diagnostics = {
        "ivw_q_statistic": _diagnostic_number(ivw, "q_statistic"),
        "ivw_q_df": _diagnostic_number(ivw, "q_df"),
        "ivw_q_p_value": _diagnostic_number(ivw, "q_p_value"),
        "egger_intercept": _diagnostic_number(egger, "intercept"),
        "egger_intercept_p_value": _diagnostic_number(egger, "intercept_p_value"),
    }
    strength: dict[str, Any] = next(
        (
            item.get("details", {})
            for item in sensitivity_results
            if item.get("analysis_type") == "instrument_strength_summary"
        ),
        {},
    )
    diagnostics.update(
        {
            "minimum_f": strength.get("minimum_f"),
            "median_f": strength.get("median_f"),
            "mean_f": strength.get("mean_f"),
            "weak_instrument_count": strength.get("weak_count"),
        }
    )
    return MRSensitivitySummary(
        mr_signal=mr_signal,
        method_consistency=method_consistency,
        heterogeneity_status=heterogeneity_status,
        pleiotropy_status=pleiotropy_status,
        outlier_status=outlier_status,
        steiger_direction=steiger_direction,
        evidence_strength=evidence_strength,
        interpretation=interpretation,
        summary=_summary_text(
            primary=primary,
            method_consistency=method_consistency,
            heterogeneity_status=heterogeneity_status,
            pleiotropy_status=pleiotropy_status,
            outlier_status=outlier_status,
            steiger_direction=steiger_direction,
            evidence_strength=evidence_strength,
            interpretation=interpretation,
        ),
        diagnostics={
            key: value for key, value in diagnostics.items() if value is not None
        },
    )


def _sensitivity_detail(
    results: list[dict[str, Any]],
    analysis_type: str,
    key: str,
    default: str,
) -> str:
    for result in results:
        if result.get("analysis_type") == analysis_type:
            return str((result.get("details") or {}).get(key, default))
    return default


def _mr_signal(
    result: dict[str, Any] | None,
    *,
    p_value_threshold: float,
) -> str:
    if result is None or result.get("p_value") is None:
        return "unknown"
    return "significant" if float(result["p_value"]) < p_value_threshold else "non_significant"


def _method_consistency(
    results: list[dict[str, Any]],
    *,
    p_value_threshold: float,
) -> str:
    usable = [
        result
        for result in results
        if result.get("estimate") is not None and result.get("p_value") is not None
    ]
    if len(usable) < 2:
        return "unknown"

    signs = {_effect_sign(float(result["estimate"])) for result in usable}
    signs.discard("zero")
    significant_signs = {
        _effect_sign(float(result["estimate"]))
        for result in usable
        if float(result["p_value"]) < p_value_threshold
    }
    significant_signs.discard("zero")

    if len(signs) > 1 or len(significant_signs) > 1:
        return "inconsistent"
    if len(significant_signs) == 1 and len(significant_signs) == len(signs):
        if all(float(result["p_value"]) < p_value_threshold for result in usable):
            return "consistent"
        return "partially_consistent"
    if len(signs) == 1:
        return "partially_consistent"
    return "unknown"


def _heterogeneity_status(
    ivw: dict[str, Any] | None,
    *,
    q_p_value_threshold: float,
    q_per_df_moderate_threshold: float,
    q_per_df_high_threshold: float,
) -> str:
    if ivw is None:
        return "unknown"
    q_statistic = _diagnostic_number(ivw, "q_statistic")
    q_df = _diagnostic_number(ivw, "q_df")
    q_p_value = _diagnostic_number(ivw, "q_p_value")
    if q_statistic is None or q_df is None or q_df <= 0:
        return "unknown"
    q_per_df = q_statistic / q_df
    if q_p_value is not None and q_p_value < q_p_value_threshold:
        return "high"
    if q_per_df >= q_per_df_high_threshold:
        return "high"
    if q_per_df >= q_per_df_moderate_threshold:
        return "moderate"
    return "low"


def _pleiotropy_status(
    egger: dict[str, Any] | None,
    *,
    intercept_p_value_threshold: float,
) -> str:
    intercept_p_value = _diagnostic_number(egger, "intercept_p_value")
    if intercept_p_value is None:
        return "unknown"
    return (
        "detected"
        if intercept_p_value < intercept_p_value_threshold
        else "not_detected"
    )


def _evidence_strength(
    *,
    mr_signal: str,
    method_consistency: str,
    heterogeneity_status: str,
    pleiotropy_status: str,
    outlier_status: str,
    steiger_direction: str,
    require_outlier_analysis_for_high_strength: bool,
    require_steiger_for_high_strength: bool,
) -> str:
    if mr_signal != "significant":
        return "low"
    if method_consistency == "inconsistent" or pleiotropy_status == "detected":
        return "low"
    if heterogeneity_status == "high":
        return "low"
    if (
        method_consistency == "consistent"
        and heterogeneity_status == "low"
        and pleiotropy_status == "not_detected"
        and outlier_status in {"none_detected", "unknown"}
        and steiger_direction in {"correct", "unknown"}
    ):
        if require_outlier_analysis_for_high_strength and outlier_status == "unknown":
            return "moderate"
        if require_steiger_for_high_strength and steiger_direction == "unknown":
            return "moderate"
        return "high"
    return (
        "moderate"
        if method_consistency in {"consistent", "partially_consistent"}
        else "low"
    )


def _interpretation(
    *,
    mr_signal: str,
    method_consistency: str,
    heterogeneity_status: str,
    pleiotropy_status: str,
    outlier_status: str,
    steiger_direction: str,
    require_outlier_analysis_for_high_strength: bool,
    require_steiger_for_high_strength: bool,
) -> str:
    if mr_signal == "unknown":
        return "insufficient_data"
    if method_consistency == "inconsistent":
        return "unreliable"
    if pleiotropy_status == "detected":
        return "pleiotropy_concern"
    if heterogeneity_status == "high":
        return "suggestive_but_heterogeneous"
    if mr_signal == "significant" and method_consistency == "consistent":
        if heterogeneity_status == "low" and pleiotropy_status == "not_detected":
            if require_outlier_analysis_for_high_strength and outlier_status == "unknown":
                return "suggestive_but_unconfirmed"
            if require_steiger_for_high_strength and steiger_direction == "unknown":
                return "suggestive_but_unconfirmed"
            return "robust"
        return "suggestive_but_unconfirmed"
    return "unreliable" if mr_signal == "non_significant" else "suggestive_but_unconfirmed"


def _summary_text(
    *,
    primary: dict[str, Any] | None,
    method_consistency: str,
    heterogeneity_status: str,
    pleiotropy_status: str,
    outlier_status: str,
    steiger_direction: str,
    evidence_strength: str,
    interpretation: str,
) -> str:
    if primary is None:
        return "No MR method results are available for sensitivity interpretation."

    direction = "positive" if float(primary["estimate"]) > 0 else "negative"
    p_value = float(primary["p_value"])
    parts = [
        f"The primary MR estimate is {direction} with p={p_value:.3g}.",
        f"Method consistency is {method_consistency}.",
        f"Heterogeneity is {heterogeneity_status} and Egger intercept pleiotropy is {pleiotropy_status}.",
        f"Outlier analysis is {outlier_status}; Steiger directionality is {steiger_direction}.",
        f"Overall evidence strength is {evidence_strength}; interpretation is {interpretation}.",
    ]
    if interpretation != "robust":
        parts.append(
            "Do not treat the IVW result alone as strong causal evidence until "
            "outlier, leave-one-out, Steiger, and replication checks are available."
        )
    return " ".join(parts)


def _diagnostic_number(
    result: dict[str, Any] | None,
    key: str,
) -> float | None:
    if result is None:
        return None
    diagnostics = result.get("diagnostics") or {}
    value = diagnostics.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _effect_sign(value: float) -> str:
    if value > 0:
        return "positive"
    if value < 0:
        return "negative"
    return "zero"


def _normalize_method_name(method_name: str) -> str:
    return method_name.lower().replace("-", "_").replace(" ", "_")


def _resolve_thresholds(
    config: dict[str, Any] | None,
    *,
    fallback_p_value_threshold: float,
) -> dict[str, Any]:
    mr_config = config.get("mr", {}) if isinstance(config, dict) else {}
    sensitivity_config = mr_config.get("sensitivity", {})
    heterogeneity_config = sensitivity_config.get("heterogeneity", {})
    pleiotropy_config = sensitivity_config.get("pleiotropy", {})
    interpretation_config = sensitivity_config.get("interpretation", {})
    return {
        "p_value_threshold": _float_config(
            sensitivity_config,
            "p_value_threshold",
            _float_config(mr_config, "p_value_threshold", fallback_p_value_threshold),
        ),
        "q_p_value_threshold": _float_config(
            heterogeneity_config,
            "q_p_value_threshold",
            SIGNIFICANCE_THRESHOLD,
        ),
        "q_per_df_moderate_threshold": _float_config(
            heterogeneity_config,
            "q_per_df_moderate_threshold",
            Q_PER_DF_MODERATE_THRESHOLD,
        ),
        "q_per_df_high_threshold": _float_config(
            heterogeneity_config,
            "q_per_df_high_threshold",
            Q_PER_DF_HIGH_THRESHOLD,
        ),
        "egger_intercept_p_value_threshold": _float_config(
            pleiotropy_config,
            "egger_intercept_p_value_threshold",
            SIGNIFICANCE_THRESHOLD,
        ),
        "require_outlier_analysis_for_high_strength": bool(
            interpretation_config.get(
                "require_outlier_analysis_for_high_strength",
                True,
            )
        ),
        "require_steiger_for_high_strength": bool(
            interpretation_config.get("require_steiger_for_high_strength", True)
        ),
    }


def _float_config(
    config: dict[str, Any],
    key: str,
    default: float,
) -> float:
    value = config.get(key, default) if isinstance(config, dict) else default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
