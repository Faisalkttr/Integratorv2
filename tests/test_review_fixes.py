"""Regression tests for the 2026-12-24 review fixes."""
import io

import numpy as np
import pandas as pd
import pytest

import fundamentals as fd
import pipeline
import quadrant_engine as qe
import rebalance_engine as rb
import scoring_engine as se

WEIGHTS = {"momentum": .35, "quality": .25, "valuation": .25, "crisis": .15}


def _row(burden):
    return {
        "Structural Health Score": 80, "Conviction Score": 80,
        "Valuation Status": "Normal Range", "Expectations Burden": burden,
        "Euphoria Veto": False,
    }


def test_q1a_uses_v5_burden_scale():
    assert qe.classify_quadrant(_row(20)) == "Q1A: Institutional Sweet Spot"
    assert qe.classify_quadrant(_row(54)) == "Q1A: Institutional Sweet Spot"
    assert qe.classify_quadrant(_row(56)) == "Q1: Macro Anchor"


def test_q1a_missing_burden_is_not_sweet_spot():
    assert qe.classify_quadrant(_row(np.nan)) == "Q1: Macro Anchor"


def test_q1a_threshold_is_configurable():
    assert qe.classify_quadrant(_row(20), burden_threshold=15) == "Q1: Macro Anchor"


def test_normalize_missing_stays_missing():
    assert se.normalize_0_100(pd.Series([np.nan, np.nan])).isna().all()
    out = se.normalize_0_100(pd.Series([5.0, 5.0, np.nan]))
    assert out.iloc[0] == 50.0 and pd.isna(out.iloc[2])


def test_composite_renormalizes_over_present_scores():
    df = pd.DataFrame({
        "Momentum Score": [80.0], "Quality Composite": [np.nan],
        "Valuation Score": [40.0], "Crisis Resilience Score": [np.nan],
    })
    # (80*.35 + 40*.25) / (.35+.25), not filled with neutral 50s.
    assert se.compute_composite_score(df, WEIGHTS).iloc[0] == pytest.approx(63.333, abs=0.01)


def test_composite_all_missing_is_nan_and_weights_need_not_sum_to_one():
    df = pd.DataFrame({
        "Momentum Score": [np.nan, 80.0], "Quality Composite": [np.nan, 80.0],
        "Valuation Score": [np.nan, 80.0], "Crisis Resilience Score": [np.nan, 80.0],
    })
    out = se.compute_composite_score(df, {k: v * 2 for k, v in WEIGHTS.items()})
    assert pd.isna(out.iloc[0]) and out.iloc[1] == pytest.approx(80.0)


def _merged(multiplier):
    fund = fd.prepare_fundamental(pd.read_csv(io.StringIO(
        "Ticker,Section,Layer,Structural Weight,Core,Valuation Status,"
        "Expectations Status,Quality Status,Valuation Multiplier,"
        "Expectations Burden,Quality Score,Conviction Score,Deployment Multiplier,Notes\n"
        f"AAA,S,L,0.10,True,Normal Range,x,y,1.0,20,80,80,{multiplier},\n"
    )), [])
    tech = pd.DataFrame({
        "Asset": ["AAA"], "Health Score": [75.0], "LT Score": [70.0],
        "63D Alpha vs BM": [0.05], "Regime": ["Bull"],
    })
    return pd.merge(tech, fund, left_on="Asset", right_on="Ticker",
                    suffixes=("_tech", "_fund"))


def test_blank_deployment_multiplier_caps_at_zero_and_is_flagged():
    out = pipeline.score_merged(_merged(""), WEIGHTS, 100_000,
                                 "Neutral (no adjustment)", False)
    row = out.iloc[0]
    assert row["Computed Allocation ($)"] == 0
    assert row["Home Ceiling ($)"] == 0
    assert "deployment multiplier" in row["Evidence Gaps"]


def test_negative_deployment_multiplier_cannot_size_negative():
    out = pipeline.score_merged(_merged("-1"), WEIGHTS, 100_000,
                                 "Neutral (no adjustment)", False)
    assert out.iloc[0]["Computed Allocation ($)"] == 0


def _scored(veto=False, quadrant="Q1: Macro Anchor"):
    return pd.DataFrame({
        "Asset": ["A", "B"], "Structural Weight (%)": [50.0, 50.0],
        "Quadrant": [quadrant, "Q1: Macro Anchor"],
        "Euphoria Veto": [veto, False], "Liquidity Trap": [False, False],
        "Computed Allocation ($)": [0.0, 100.0],
    })


def test_vetoed_holding_is_held_not_exited():
    port = pd.DataFrame({"Ticker": ["A"], "Current Value": [100.0]})
    merged, _ = rb.compute_rebalance(_scored(veto=True), port, 100.0)
    # A is 100% of the uploaded book vs a 50% target, so Trim wins over veto-hold.
    assert merged.iloc[0]["Recommendation"].endswith("Trim")
    port = pd.DataFrame({"Ticker": ["A", "B"], "Current Value": [50.0, 50.0]})
    merged, _ = rb.compute_rebalance(_scored(veto=True), port, 100.0)
    assert "vetoed" in merged.iloc[0]["Recommendation"]


def test_q4_holding_still_exits():
    port = pd.DataFrame({"Ticker": ["A", "B"], "Current Value": [50.0, 50.0]})
    merged, _ = rb.compute_rebalance(_scored(quadrant="Q4: Broken"), port, 100.0)
    assert merged.iloc[0]["Recommendation"].endswith("Exit")


def test_unreadable_holding_makes_all_weights_unknown():
    port = pd.DataFrame({"Ticker": ["A", "B"], "Current Value": [100.0, np.nan]})
    merged, _ = rb.compute_rebalance(_scored(), port, 100.0)
    assert merged["Current Weight (%)"].isna().all()
    assert (merged["Recommendation"] == "⚠️ Check holding value").all()


def test_mixed_weight_column_converts_plain_fractions_and_warns():
    values, how = fd.parse_weight_percent(pd.Series(["5.6%", 0.044]))
    assert values.tolist() == pytest.approx([5.6, 4.4])
    assert how.startswith("mixed")


def test_partial_fraction_book_warns():
    notes = []
    fd.prepare_fundamental(pd.read_csv(io.StringIO(
        "Ticker,Structural Weight,Valuation Status,Conviction Score\n"
        "AAA,0.005,Normal Range,80\nBBB,0.005,Normal Range,80\n"
    )), notes)
    assert any("100x too large" in m for _, m in notes)


def test_data_quality_without_valuation_status_does_not_crash():
    assert fd.data_quality_summary(pd.DataFrame({"History Integrity": ["x"]}))
