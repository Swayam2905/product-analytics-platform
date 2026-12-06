"""Statistics for A/B testing conversion proportions."""
from __future__ import annotations

import math

from scipy import stats

NULL_HYPOTHESIS = "H0: the variant and control have the same user conversion probability (p_variant = p_control)."
ALT_HYPOTHESIS = "H1: the conversion probabilities differ (two-sided: p_variant != p_control)."


def two_proportion_test(x_control: int, n_control: int, x_variant: int, n_variant: int, alpha: float = 0.05) -> dict:
    """Two-sided two-proportion z-test (pooled variance for the test, unpooled Wald interval for the difference)."""
    if min(n_control, n_variant) == 0:
        raise ValueError("Both groups need at least one user")
    p1, p2 = x_control / n_control, x_variant / n_variant
    pooled = (x_control + x_variant) / (n_control + n_variant)
    se_pooled = math.sqrt(pooled * (1 - pooled) * (1 / n_control + 1 / n_variant))
    z = (p2 - p1) / se_pooled if se_pooled > 0 else 0.0
    p_value = float(2 * stats.norm.sf(abs(z)))
    se_unpooled = math.sqrt(p1 * (1 - p1) / n_control + p2 * (1 - p2) / n_variant)
    zcrit = stats.norm.ppf(1 - alpha / 2)
    diff = p2 - p1
    significant = p_value < alpha
    return {
        "control": {"users": n_control, "conversions": x_control, "conversion_rate": p1},
        "variant": {"users": n_variant, "conversions": x_variant, "conversion_rate": p2},
        "absolute_difference": diff,
        "relative_uplift": (diff / p1) if p1 > 0 else None,
        "z_statistic": z, "p_value": p_value, "alpha": alpha,
        "confidence_interval_95": [diff - zcrit * se_unpooled, diff + zcrit * se_unpooled],
        "significant": significant,
        "conclusion": (
            f"Reject H0 at alpha={alpha}: the data are inconsistent with equal conversion rates "
            f"({'variant higher' if diff > 0 else 'control higher'})."
            if significant else
            f"Fail to reject H0 at alpha={alpha}: the observed difference is within what chance alone "
            "could produce. This is NOT evidence that the variant is equal or worse, only that this "
            "sample cannot show a difference."),
        "null_hypothesis": NULL_HYPOTHESIS, "alternative_hypothesis": ALT_HYPOTHESIS,
        "sample_ratio_mismatch": srm_check(n_control, n_variant),
        "minimum_detectable_effect_80pct_power": mde(p1, n_control, n_variant, alpha),
    }


def srm_check(n_control: int, n_variant: int, expected_share: float = 0.5) -> dict:
    """Chi-square goodness-of-fit on the allocation. p < 0.001 suggests broken randomisation."""
    n = n_control + n_variant
    exp_c, exp_v = n * (1 - expected_share), n * expected_share
    chi2 = (n_control - exp_c) ** 2 / exp_c + (n_variant - exp_v) ** 2 / exp_v
    p = float(stats.chi2.sf(chi2, 1))
    return {"chi2": chi2, "p_value": p, "mismatch_suspected": p < 0.001}


def mde(p_base: float, n1: int, n2: int, alpha: float = 0.05, power: float = 0.8) -> float | None:
    """Approximate absolute difference detectable with the given power at the observed sample sizes."""
    if p_base <= 0 or min(n1, n2) == 0:
        return None
    za, zb = stats.norm.ppf(1 - alpha / 2), stats.norm.ppf(power)
    return float((za + zb) * math.sqrt(p_base * (1 - p_base) * (1 / n1 + 1 / n2)))
