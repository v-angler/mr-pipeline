from __future__ import annotations

from mr_analysis.sensitivity import summarize_mr_sensitivity


def test_sensitivity_summary_flags_pleiotropy_over_ivw_significance():
    summary = summarize_mr_sensitivity(
        [
            {
                "method_name": "IVW",
                "estimate": -0.17147,
                "standard_error": 0.007,
                "p_value": 1.22e-117,
                "snp_count": 160,
                "diagnostics": {
                    "q_statistic": 7089.21,
                    "q_df": 159,
                    "q_p_value": 0.0,
                },
            },
            {
                "method_name": "MR-Egger",
                "estimate": -0.170991,
                "standard_error": 0.007,
                "p_value": 6.07e-117,
                "snp_count": 160,
                "diagnostics": {
                    "intercept": 0.01,
                    "intercept_p_value": 0.002586,
                },
            },
            {
                "method_name": "Weighted median",
                "estimate": -0.0469755,
                "standard_error": 0.008,
                "p_value": 2.67e-10,
                "snp_count": 160,
                "diagnostics": {},
            },
        ]
    )

    assert summary.mr_signal == "significant"
    assert summary.method_consistency == "consistent"
    assert summary.heterogeneity_status == "high"
    assert summary.pleiotropy_status == "detected"
    assert summary.evidence_strength == "low"
    assert summary.interpretation == "pleiotropy_concern"
    assert "Do not treat the IVW result alone" in summary.summary


def test_sensitivity_summary_requires_diagnostics_for_robust_interpretation():
    summary = summarize_mr_sensitivity(
        [
            {
                "method_name": "IVW",
                "estimate": 0.25,
                "standard_error": 0.05,
                "p_value": 0.001,
                "snp_count": 3,
                "diagnostics": {},
            }
        ]
    )

    assert summary.mr_signal == "significant"
    assert summary.method_consistency == "unknown"
    assert summary.heterogeneity_status == "unknown"
    assert summary.pleiotropy_status == "unknown"
    assert summary.evidence_strength == "low"
    assert summary.interpretation == "suggestive_but_unconfirmed"
