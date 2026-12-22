import io
import numpy as np
import pandas as pd
import pytest

import fundamentals as fd
import pipeline
import scoring_engine as se
import tripwire_engine as tw

WEIGHTS = {"momentum": .35, "quality": .25, "valuation": .25, "crisis": .15}


def v5_csv(rows):
    return pd.read_csv(io.StringIO(rows))


V5 = """Ticker,Section,Layer,Structural Weight,Core,Valuation Status,Expectations Status,Quality Status,Valuation Multiplier,Expectations Burden,Quality Score,Conviction Score,Engines Complete,Deployment Multiplier,Policy Version,Notes
AAA,S,L,0.056,True,✅ Normal Range,x,y,1.0,20.0,80.0,70.0,3 of 3,1.0,2026.12-v5.0,
BBB,S,L,0.044,False,⚪ Insufficient Valuation History,x,y,0.0,,60.0,55.0,2 of 3,0.0,2026.12-v5.0,
"""


def test_fraction_weights_become_percent():
    notes = []
    df = fd.prepare_fundamental(v5_csv(V5), notes)
    assert df["Structural Weight (%)"].tolist() == pytest.approx([5.6, 4.4])
    assert any("fractions" in m for _, m in notes)


def test_legacy_percent_strings_still_work():
    legacy = V5.replace("0.056", "5.6%").replace("0.044", "4.4%")
    df = fd.prepare_fundamental(v5_csv(legacy), [])
    assert df["Structural Weight (%)"].tolist() == pytest.approx([5.6, 4.4])


def test_legacy_plain_percent_numbers_not_rescaled():
    legacy = V5.replace("0.056", "56").replace("0.044", "44")
    df = fd.prepare_fundamental(v5_csv(legacy), [])
    assert df["Structural Weight (%)"].tolist() == pytest.approx([56, 44])


def test_no_missing_deployment_column_warning_with_new_schema():
    notes = []
    df = v5_csv(V5)
    df["Recommended Buy $"] = [1000.0, 0.0]
    fd.prepare_fundamental(df, notes)
    assert not any("Suggested $ Deployment" in m or "no dollar" in m for _, m in notes)


def test_new_valuation_labels_not_neutral():
    f = se.valuation_status_base
    assert np.isnan(f("⚪ Insufficient Valuation History"))
    assert np.isnan(f("some label nobody has seen"))
    assert f("🟣 Conflicting Signals") == 45
    assert f("⚠️ Cheap, Fundamentals Deteriorating") == 55
    assert f("🟠 Core High-Expectation Zone") == 40
    assert f("🔴 Tactical Valuation Halt") == 10
    assert f("💎 Value Zone") == 100


def test_euphoria_threshold_is_configurable_and_nan_safe():
    row = {"Health Score": 80, "Valuation Status": "✅ Normal Range", "Expectations Burden": 30}
    assert se.euphoria_veto(row) is False          # 30 < 55
    assert se.euphoria_veto(row, burden_threshold=15) is True
    row["Expectations Burden"] = np.nan
    assert se.euphoria_veto(row) is False


def _merged():
    fund = fd.prepare_fundamental(v5_csv(V5), [])
    n = len(fund)
    tech = pd.DataFrame({
        "Asset": fund["Ticker"], "Health Score": [75.0] * n, "LT Score": [70.0] * n,
        "63D Alpha vs BM": [0.05] * n, "Regime": ["Bull"] * n,
    })
    return pd.merge(tech, fund, left_on="Asset", right_on="Ticker", suffixes=("_tech", "_fund"))


def test_home_deployment_multiplier_caps_allocation():
    m = _merged()
    m.loc[m["Ticker"] == "AAA", "Deployment Multiplier"] = 0.25
    out = pipeline.score_merged(m, WEIGHTS, 100_000, "Neutral (no adjustment)", False)
    aaa = out[out["Ticker"] == "AAA"].iloc[0]
    assert aaa["Home Ceiling ($)"] == pytest.approx(100_000 * 0.056 * 0.25)
    assert aaa["Computed Allocation ($)"] <= aaa["Home Ceiling ($)"] + 1
    bbb = out[out["Ticker"] == "BBB"].iloc[0]
    assert bbb["Computed Allocation ($)"] == 0           # Home says 0.0x


def test_cap_can_be_switched_off():
    m = _merged()
    m["Deployment Multiplier"] = 0.0
    out = pipeline.score_merged(m, WEIGHTS, 100_000, "Neutral (no adjustment)", False, respect_home_cap=False)
    assert out["Computed Allocation ($)"].sum() > 0


def test_missing_burden_flagged_not_penalised():
    out = pipeline.score_merged(_merged(), WEIGHTS, 100_000, "Neutral (no adjustment)", False)
    bbb = out[out["Ticker"] == "BBB"].iloc[0]
    assert "expectations" in bbb["Evidence Gaps"] and "valuation" in bbb["Evidence Gaps"]
    assert out[out["Ticker"] == "AAA"].iloc[0]["Evidence Gaps"] == ""


def test_old_csv_without_multiplier_still_sizes():
    m = _merged().drop(columns=["Deployment Multiplier"])
    out = pipeline.score_merged(m, WEIGHTS, 100_000, "Neutral (no adjustment)", False)
    assert out["Home Ceiling ($)"].isna().all()
    assert out["Computed Allocation ($)"].sum() > 0


def test_conviction_tripwires_can_be_suppressed():
    cur = pd.DataFrame({"Ticker": ["A"], "Health Score": [75.0], "Conviction Score": [72.0]})
    prev = pd.DataFrame({"Ticker": ["A"], "Health Score": [45.0], "Conviction Score": [60.0]})
    full = tw.detect_tripwires(cur, prev)
    cut = tw.detect_tripwires(cur, prev, include_conviction=False)
    assert full["Signal"].str.contains("Conviction").any()
    assert not cut["Signal"].str.contains("Conviction").any()
    assert cut["Signal"].str.contains("Health").any()


def test_policy_version_detection():
    df = fd.prepare_fundamental(v5_csv(V5), [])
    assert fd.single_policy_version(df) == "2026.12-v5.0"
    assert fd.single_policy_version(df.drop(columns=["Policy Version"])) is None


def test_data_quality_counts():
    df = fd.prepare_fundamental(v5_csv(V5), [])
    got = {l: n for l, n, _ in fd.data_quality_summary(df)}
    assert got["Engines incomplete (<3 of 3)"] == 1
    assert got["Insufficient valuation history"] == 1
    assert got["Expectations burden missing"] == 1
