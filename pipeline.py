"""Full scoring pipeline (no Streamlit), so it can be unit-tested."""

import numpy as np
import pandas as pd

import scoring_engine as se
import quadrant_engine as qe
import regime_engine as re_


def score_merged(
    merged: pd.DataFrame, weights: dict, total_capital: float, regime: str, apply_sizing_gate: bool,
    euphoria_burden_threshold: float = se.EUPHORIA_BURDEN_THRESHOLD, respect_home_cap: bool = True,
) -> pd.DataFrame:
    df = merged.copy()

    df = se.compute_sub_scores(df)
    df["Euphoria Veto"] = df.apply(lambda r: se.euphoria_veto(r, euphoria_burden_threshold), axis=1)
    df["Liquidity Trap"] = df.apply(se.liquidity_trap_veto, axis=1)

    composite = se.compute_composite_score(df, weights)
    df["Simon Score (Pre-Penalty)"] = composite.round(1)
    df["Simon Score"] = se.apply_veto_penalties(composite, df["Euphoria Veto"], df["Liquidity Trap"])

    df["Structural Health Score"] = se.compute_structural_health(df)
    df["Quadrant"] = df.apply(
        lambda r: qe.classify_quadrant(r, burden_threshold=euphoria_burden_threshold), axis=1
    )

    layer_col = "Layer_fund" if "Layer_fund" in df.columns else "Layer"
    section_col = "Section_fund" if "Section_fund" in df.columns else "Section"
    df = re_.apply_regime_overlay(df, regime, layer_col, section_col)
    df["Simon Score"] = (df["Simon Score"] + df["Regime Adjustment"]).clip(0, 100).round(1)

    df["Technical Multiplier"] = df["Health Score"].apply(se.technical_multiplier)
    df["Conviction Multiplier"] = (df["Conviction Score"].fillna(0) / 100.0).round(3)
    df["Computed Allocation (Pre-Quadrant-Gate) ($)"] = (
        total_capital
        * (df["Structural Weight (%)"].fillna(0) / 100.0)
        * df["Conviction Multiplier"]
        * df["Technical Multiplier"]
    ).round(0)

    if apply_sizing_gate:
        df["Quadrant Sizing Gate"] = df["Quadrant"].map(qe.QUADRANT_SIZING_GATE).fillna(0.0)
    else:
        df["Quadrant Sizing Gate"] = 1.0

    df["Computed Allocation ($)"] = (
        df["Computed Allocation (Pre-Quadrant-Gate) ($)"] * df["Quadrant Sizing Gate"]
    ).clip(lower=0).round(0)

    # Home's final Deployment Multiplier already folds in the macro overlay and the
    # quality / expectations / missing-engine caps. This app must never size above it.
    df["Home Ceiling ($)"] = np.nan
    if respect_home_cap and "Deployment Multiplier" in df.columns:
        # A blank multiplier is missing evidence, not permission to size
        # uncapped: cap those names at $0 and flag the gap. (A file with no
        # multiplier column at all still sizes, with the app-level warning.)
        multiplier = df["Deployment Multiplier"].clip(lower=0)
        ceiling = total_capital * (df["Structural Weight (%)"].fillna(0) / 100.0) * multiplier
        df["Home Ceiling ($)"] = ceiling.fillna(0).round(0)
        df["Computed Allocation ($)"] = np.minimum(
            df["Computed Allocation ($)"], ceiling.fillna(0)
        ).round(0)
        if "Evidence Gaps" in df.columns:
            missing_mult = df["Deployment Multiplier"].isna()
            df.loc[missing_mult, "Evidence Gaps"] = df.loc[missing_mult, "Evidence Gaps"].apply(
                lambda g: f"{g}; deployment multiplier" if g else "deployment multiplier"
            )
    df.loc[df["Euphoria Veto"] | df["Liquidity Trap"], "Computed Allocation ($)"] = 0

    return df
