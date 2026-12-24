"""Sub-score computation, penalty-adjusted Simon Score, and veto rules."""

import numpy as np
import pandas as pd


def compute_structural_health(
    df: pd.DataFrame, lt_weight: float = 0.70, health_weight: float = 0.30
) -> pd.Series:
    """Structural Health = lt_weight*LT Score + health_weight*Health Score.

    This exists for ONE purpose: feeding quadrant classification
    (quadrant_engine.classify_quadrant) with a horizon-appropriate signal
    for a 15-year thesis, instead of the 63-day Health Score alone. It does
    NOT replace Health Score anywhere else - euphoria_veto, liquidity_trap_veto,
    technical_multiplier (position-sizing throttle), and the tripwire detector
    all deliberately keep reading raw Health Score, because those exist to
    catch acute, quarter-scale risk regardless of the long-term trend. Do not
    redirect them to this function.

    Renormalizes when one side is missing (mirrors the missing-data policy in
    compute_sub_scores' _weighted_mean) so a single missing input drags the
    score toward whichever input IS present, not toward zero.
    """
    if "LT Score" not in df.columns and "Health Score" not in df.columns:
        return pd.Series(np.nan, index=df.index)
    if "LT Score" not in df.columns:
        return df["Health Score"].astype(float)
    if "Health Score" not in df.columns:
        return df["LT Score"].astype(float)

    lt, health = df["LT Score"], df["Health Score"]
    lt_present, health_present = lt.notna(), health.notna()
    w_lt = lt_weight * lt_present
    w_health = health_weight * health_present
    weight_total = (w_lt + w_health).replace(0, np.nan)
    weighted_sum = lt.fillna(0) * w_lt + health.fillna(0) * w_health
    return (weighted_sum / weight_total).round(1)


def normalize_0_100(series: pd.Series) -> pd.Series:
    """Min-max rescale to 0-100 across the CURRENT upload only.

    Caution: this is batch-relative, not an absolute scale. The same raw
    value for the same ticker can normalize to a different score in a
    different month if the spread of the uploaded universe changes (more
    or fewer tickers, a wider or narrower range that month). Anything
    built from this function is fine for ranking names *within* a single
    month's upload, but is not a reliable fixed yardstick for tracking a
    single name's own progress across months (used by Momentum Score's
    alpha/rel-mom inputs and by Crisis Resilience Score - see
    compute_sub_scores).
    """
    lo, hi = series.min(), series.max()
    if pd.isna(lo) or pd.isna(hi):
        # No usable evidence at all: stay missing, don't invent a neutral 50.
        return pd.Series(np.nan, index=series.index)
    if hi == lo:
        # Present-but-constant values are neutral; missing rows stay missing.
        return pd.Series(50.0, index=series.index).where(series.notna())
    return (series - lo) / (hi - lo) * 100.0


def is_valuation_halt(status) -> bool:
    return isinstance(status, str) and "Halt" in status


# Ordered so more specific / worse phrases aren't shadowed by substrings of better ones.
# Values are policy choices, not backtested. The v5 labels sit between the v4
# phrases they resemble; they are NOT neutral 50s any more.
_VALUATION_STATUS_SCORE = [
    ("Tactical Valuation Halt", 10),
    ("Core High-Expectation Zone", 40),
    ("Tactical Premium Zone", 45),
    ("Conflicting Signals", 45),
    ("Core Premium Accumulation", 50),
    ("Fundamentals Deteriorating", 55),
    ("Core Scarcity Premium", 65),
    ("Normal Range", 80),
    ("Value Zone", 100),
]
# Labels that mean "no usable valuation evidence": score is missing, not neutral.
_VALUATION_UNKNOWN_PHRASES = ("Insufficient",)


def is_valuation_unknown(status) -> bool:
    """True for a blank status, an 'Insufficient ...' status, or a label this table does not know."""
    if not isinstance(status, str) or not status.strip():
        return True
    if any(p in status for p in _VALUATION_UNKNOWN_PHRASES):
        return True
    return not any(phrase in status for phrase, _ in _VALUATION_STATUS_SCORE)


def valuation_status_base(status) -> float:
    """Base valuation score; NaN when the status carries no usable evidence."""
    if is_valuation_unknown(status):
        return np.nan
    for phrase, value in _VALUATION_STATUS_SCORE:
        if phrase in status:
            return float(value)
    return np.nan


# Expectations Burden is a 0-100 score in Sovereign v3+. 55 is Home's own
# "high burden" cut-off (it throttles to 0.75x there). The old threshold of 15
# was set for the v2.1 scale and would veto nearly every strong name.
EUPHORIA_BURDEN_THRESHOLD = 55.0


def euphoria_veto(row, burden_threshold: float = EUPHORIA_BURDEN_THRESHOLD) -> bool:
    """Health looks strong but valuation is halted or expectations are overextended.
    A missing burden never triggers the veto (no evidence either way)."""
    burden = row.get("Expectations Burden")
    burden_flag = pd.notna(burden) and burden > burden_threshold
    return bool(
        row.get("Health Score", 0) > 70
        and (is_valuation_halt(row.get("Valuation Status")) or burden_flag)
    )


def liquidity_trap_veto(row) -> bool:
    """Fundamentals are excellent but price action hasn't confirmed - capital sits idle."""
    good_fundamentals = (
        pd.notna(row.get("Conviction Score"))
        and row.get("Conviction Score", 0) > 70
        and pd.notna(row.get("Quality Score"))
        and row.get("Quality Score", 0) > 80
    )
    poor_technical = pd.notna(row.get("Health Score")) and row.get("Health Score", 100) < 40
    return bool(good_fundamentals and poor_technical)


def technical_multiplier(health) -> float:
    if pd.isna(health):
        return 0.0
    if health > 70:
        return 1.2
    if health >= 50:
        return 1.0
    if health >= 40:
        return 0.7
    return 0.0


def compute_sub_scores(df: pd.DataFrame) -> pd.DataFrame:
    """Momentum / Quality / Valuation / Crisis Resilience, each 0-100.

    Quadrant membership and the euphoria/liquidity-trap vetoes deliberately
    stay on Health Score (63-day) elsewhere in this codebase - that's an
    explicit, separate decision, not an oversight. Momentum Score and
    Crisis Resilience Score, computed here, are display/ranking metrics
    only (nothing downstream vetoes or classifies off them), so they're
    built to honestly reflect a long horizon:

    Momentum Score is a weighted blend of LT Score (45%), 12-1 Rel Mom
    (30%), 252D Slope (15%) - all genuinely 252-day/skip-month signals -
    plus a small 63D Alpha weight (10%) as a "is the market starting to
    confirm right now" tiebreaker. Health Score is intentionally excluded
    here (it already drives quadrants/vetoes separately; including it
    again would just re-inject the same 63-day signal this score exists
    to avoid).

    Crisis Resilience Score uses only the LT-suffixed capture ratios and
    crisis alpha, plus full-period Max Drawdown - not the 63-day Crisis
    Alpha or Drawdown Efficiency (per the Technical Engine's own source,
    Drawdown Efficiency divides a 63-day alpha by a 63-day drawdown).

    All normalize_0_100 calls below are still batch-relative - see that
    function's docstring for what this means for month-to-month
    comparability.
    """
    df = df.copy()

    def _weighted_mean(parts: dict) -> pd.Series:
        """Weighted average of {name: (series, weight)}, skipping any
        component that's NaN for a given row and renormalizing the
        remaining weights so a missing input doesn't silently drag the
        score toward zero."""
        weighted_sum = pd.Series(0.0, index=df.index)
        weight_total = pd.Series(0.0, index=df.index)
        for series, weight in parts.values():
            present = series.notna()
            weighted_sum = weighted_sum.add(series.fillna(0) * weight * present, fill_value=0)
            weight_total = weight_total.add(weight * present, fill_value=0)
        return (weighted_sum / weight_total.replace(0, np.nan))

    mom_parts = {}
    if "LT Score" in df:
        mom_parts["lt"] = (df["LT Score"], 0.45)
    if "12-1 Rel Mom" in df:
        mom_parts["relmom"] = (normalize_0_100(df["12-1 Rel Mom"]), 0.30)
    if "252D Slope" in df:
        mom_parts["slope252"] = (normalize_0_100(df["252D Slope"]), 0.15)
    if "63D Alpha vs BM" in df:
        mom_parts["alpha63"] = (normalize_0_100(df["63D Alpha vs BM"]), 0.10)
    df["Momentum Score"] = _weighted_mean(mom_parts).round(1)

    # Quality Composite uses raw Quality Score ONLY - not averaged with
    # Conviction Score. Conviction Score (as computed by the Fundamental
    # Engine upstream) is itself already a blend that includes the
    # Valuation Multiplier (empirically: Conviction Score correlates
    # ~0.65 with Valuation Score on real data, vs ~0.08 for raw Quality
    # Score). Averaging it into "Quality" would quietly double-count
    # valuation inside a leg that's supposed to sit independently next to
    # the Valuation Score leg in compute_composite_score. Conviction
    # Score is still used on its own elsewhere (Conviction Multiplier in
    # position sizing, and the liquidity-trap check) - it's just no
    # longer folded into this quality metric.
    if "Quality Score" in df:
        df["Quality Composite"] = df["Quality Score"].round(1)
    else:
        df["Quality Composite"] = np.nan

    base = df["Valuation Status"].apply(valuation_status_base)
    # A missing burden gets NO penalty (there is no evidence to penalise) but is
    # not scored as "zero burden" either: it is flagged in "Evidence Gaps".
    burden = df["Expectations Burden"] if "Expectations Burden" in df else pd.Series(np.nan, index=df.index)
    burden_penalty = burden.fillna(0).clip(lower=0, upper=30)
    df["Valuation Score"] = (base - burden_penalty).clip(lower=0, upper=100).round(1)
    gaps = pd.Series("", index=df.index)
    gaps = gaps.where(~base.isna(), gaps + "valuation; ")
    gaps = gaps.where(~burden.isna(), gaps + "expectations; ")
    df["Evidence Gaps"] = gaps.str.rstrip("; ")

    crisis_parts = {}
    if "Crisis Alpha (LT)" in df:
        crisis_parts["ca_lt"] = (normalize_0_100(df["Crisis Alpha (LT)"]), 0.45)
    if "Down Capture (LT)" in df:
        # Lower down-capture is better (captured less of the benchmark's
        # downside), so negate before normalizing.
        crisis_parts["down_lt"] = (normalize_0_100(-df["Down Capture (LT)"]), 0.30)
    if "Up Capture (LT)" in df:
        crisis_parts["up_lt"] = (normalize_0_100(df["Up Capture (LT)"]), 0.10)
    if "Max Drawdown" in df:
        crisis_parts["max_dd"] = (normalize_0_100(df["Max Drawdown"]), 0.15)
    df["Crisis Resilience Score"] = _weighted_mean(crisis_parts).round(1)


    return df


def compute_composite_score(df: pd.DataFrame, weights: dict) -> pd.Series:
    """Weighted blend of the sub-scores that are actually present.

    Missing sub-scores are excluded and the remaining weights renormalized
    (mirrors compute_sub_scores' _weighted_mean) instead of being filled
    with a neutral 50, which quietly rewarded missing evidence. This also
    means the weights need not sum to 1. All-missing (or all-zero weights)
    yields NaN, not a fabricated score.
    """
    parts = [
        (df["Momentum Score"], weights["momentum"]),
        (df["Quality Composite"], weights["quality"]),
        (df["Valuation Score"], weights["valuation"]),
        (df["Crisis Resilience Score"], weights["crisis"]),
    ]
    weighted_sum = pd.Series(0.0, index=df.index)
    weight_total = pd.Series(0.0, index=df.index)
    for series, weight in parts:
        present = series.notna()
        weighted_sum = weighted_sum.add(series.fillna(0) * weight * present, fill_value=0)
        weight_total = weight_total.add(weight * present, fill_value=0)
    return weighted_sum / weight_total.replace(0, np.nan)


def apply_veto_penalties(score: pd.Series, euphoria: pd.Series, trap: pd.Series) -> pd.Series:
    """Euphoria and liquidity-trap flags directly discount the score instead of
    being cosmetic labels next to an unchanged number."""
    s = score.astype(float).copy()
    s = s.where(~euphoria, s * 0.60)
    s = s.where(~trap, s * 0.70)
    return s.round(1)
