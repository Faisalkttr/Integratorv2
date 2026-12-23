"""Parsing and schema handling for the Fundamental (Home) CSV.

Handles both the legacy export (percent strings like "5.6%", multipliers like
"1.20x", comma money) and the Sovereign v5 export (raw floats: weights as
fractions, plain numbers). Kept free of Streamlit so it can be unit-tested.
"""

import numpy as np
import pandas as pd

BLANK_TOKENS = {"nan", "", "-", "--", "n/a", "na", "none", "null"}

# Columns the Fundamental CSV is expected to carry. Dollar columns differ by
# Sovereign version, so either dollar column satisfies the "deployment" slot.
FUND_REQUIRED = [
    "Ticker", "Section", "Layer", "Structural Weight", "Core",
    "Valuation Status", "Expectations Status", "Quality Status",
    "Valuation Multiplier", "Expectations Burden", "Quality Score",
    "Conviction Score", "Notes",
]
FUND_CRITICAL = ["Ticker", "Structural Weight", "Valuation Status", "Conviction Score"]
DEPLOYMENT_DOLLAR_COLUMNS = ["Recommended Buy $", "Suggested $ Deployment"]

# Sovereign v5+ columns. All optional; each unlocks a check in this app.
V5_COLUMNS = [
    "Deployment Multiplier", "Engines Complete", "Quality Confidence",
    "Expectations Confidence", "Valuation Confidence", "Core Eligibility",
    "History Integrity", "Macro Phase", "Macro Regime", "Policy Version",
    "Engine Target $", "Capped Target $", "Held $", "Recommended Buy $",
]


def parse_number(series: pd.Series) -> pd.Series:
    """Parse '1,234', '$5', '12%', '1.2x' or plain floats; blanks become NaN."""
    cleaned = (
        series.astype(str)
        .str.replace(",", "", regex=False)
        .str.replace("$", "", regex=False)
        .str.replace("%", "", regex=False)
        .str.replace("x", "", regex=False)
        .str.strip()
    )
    cleaned = cleaned.where(~cleaned.str.lower().isin(BLANK_TOKENS), np.nan)
    return pd.to_numeric(cleaned, errors="coerce")


def parse_weight_percent(series: pd.Series):
    """Structural Weight as PERCENT (0-100), plus a short description of what was done.

    * any value containing '%'  -> already percent
    * plain numbers whose total is <= 1.5 -> fractions (Sovereign v5 export), x100
    * otherwise -> already percent
    A full book sums to ~1 as fractions or ~100 as percent, so the total is a
    safe discriminator even for a scan of a few tickers.
    """
    text = series.astype(str)
    values = parse_number(series)
    if text.str.contains("%", regex=False).any():
        return values, "percent strings"
    total = values.sum(skipna=True)
    if pd.notna(total) and 0 < total <= 1.5:
        return values * 100.0, "fractions (x100)"
    return values, "percent numbers"


def prepare_fundamental(df: pd.DataFrame, notes: list) -> pd.DataFrame:
    """Normalise a raw Fundamental CSV frame in place of the old loader body."""
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    blocking = [c for c in FUND_CRITICAL if c not in df.columns]
    if blocking:
        raise ValueError(f"Fundamental CSV is missing required column(s): {', '.join(blocking)}")

    missing = [c for c in FUND_REQUIRED if c not in df.columns]
    if missing:
        notes.append(("warning", f"**Fundamental CSV** is missing expected column(s): {missing}."))
    if not any(c in df.columns for c in DEPLOYMENT_DOLLAR_COLUMNS):
        notes.append(("info", "Fundamental CSV has no dollar deployment column "
                              "(Recommended Buy $ / Suggested $ Deployment); this app sizes from its own formula."))

    weight, how = parse_weight_percent(df["Structural Weight"])
    df["Structural Weight (%)"] = weight
    if how == "fractions (x100)":
        notes.append(("info", "Structural Weight arrived as fractions (Sovereign v5 export) and was "
                              "converted to percent so sizing is not 100x too small."))

    for col in DEPLOYMENT_DOLLAR_COLUMNS + ["Engine Target $", "Capped Target $", "Held $"]:
        if col in df.columns:
            df[col] = parse_number(df[col])
    for col in ["Valuation Multiplier", "Deployment Multiplier", "Expectations Burden",
                "Quality Score", "Conviction Score"]:
        if col in df.columns:
            df[col] = parse_number(df[col])
    df["Ticker"] = df["Ticker"].astype(str).str.strip()
    return df


def single_policy_version(df: pd.DataFrame):
    """The one Policy Version in a frame, 'mixed' if several, or None if absent."""
    if df is None or "Policy Version" not in df.columns:
        return None
    vals = df["Policy Version"].dropna().astype(str).str.strip()
    vals = vals[~vals.str.lower().isin(BLANK_TOKENS | {"n/a"})]
    uniq = sorted(set(vals))
    if not uniq:
        return None
    return uniq[0] if len(uniq) == 1 else "mixed"


def data_quality_summary(df: pd.DataFrame) -> list:
    """List of (label, count, explanation) for the data-quality panel; counts of 0 are kept."""
    out = []
    n = len(df)

    def add(label, mask, why):
        out.append((label, int(mask.sum()), why))

    if "Engines Complete" in df.columns:
        complete = df["Engines Complete"].astype(str).str.startswith("3")
        add("Engines incomplete (<3 of 3)", ~complete,
            "Home capped or zeroed these; conviction is the mean of fewer engines.")
    if "History Integrity" in df.columns or "Valuation Status" in df.columns:
        add("Insufficient valuation history",
            df["Valuation Status"].astype(str).str.contains("Insufficient", na=False),
            "Valuation has no usable history; Home sizes these at 0.0x (missing-engine cap).")
    if "Quality Confidence" in df.columns:
        add("Quality confidence Low/Insufficient",
            df["Quality Confidence"].astype(str).isin(["Low", "Insufficient"]),
            "Quality score rests on thin statement data.")
    if "Core Eligibility" in df.columns:
        add("Core names QUALITY_UNVERIFIED / BELOW_GATE",
            df["Core Eligibility"].astype(str).isin(["QUALITY_UNVERIFIED", "QUALITY_BELOW_GATE"]),
            "Structural core, but Home withheld core floors.")
    if "Expectations Burden" in df.columns:
        add("Expectations burden missing", df["Expectations Burden"].isna(),
            "No forecast evidence; no burden penalty or euphoria check is possible.")
    out.append(("Tickers in file", n, ""))
    return out
