"""Turn the raw SEC, price, and market data into the tables the dashboard reads.

    annual.csv       one row per company per fiscal year: the reported figures and every
                     ratio the Buffett tests use
    market.csv       the Buffett Indicator by quarter, with its long-run trend
    market_now.csv   today's Buffett Indicator estimate, its band, and the 10-year yield
    checks.csv, valuation.csv   written by buffett.py from annual.csv (see run_buffett)

Run:  python process.py
"""

from __future__ import annotations

import sys

import numpy as np
import pandas as pd

import config
from pipeline_utils import read_csv_or_none, write_csv_if_changed

SPLIT_RATIOS = [1.5, 2, 3, 4, 5, 7, 8, 10, 15, 20]
BASE_COLUMNS = list(config.DURATION_TAGS) + list(config.INSTANT_TAGS)


# ---------------------------------------------------------------------------
# Picking one value per figure per year
# ---------------------------------------------------------------------------
def fiscal_year(end: pd.Timestamp) -> int:
    """Name a fiscal year by the calendar year it ends in; years that end in the first
    week of January (52/53-week calendars) belong to the year before."""
    return end.year - 1 if end.month == 1 and end.day <= 7 else end.year


def year_ends(facts: pd.DataFrame) -> list[pd.Timestamp]:
    """Fiscal year-end dates, taken from the full-year net income figures."""
    ni = facts[facts["concept"] == "net_income"]
    ends = sorted(pd.to_datetime(ni["end"]).unique())
    kept: list[pd.Timestamp] = []
    for e in ends:                       # merge dates a few days apart (52/53-week years)
        if kept and (e - kept[-1]).days < 300:
            kept[-1] = e
        else:
            kept.append(pd.Timestamp(e))
    return kept[-config.FISCAL_YEARS:]


def pick(facts: pd.DataFrame, concept: str, end: pd.Timestamp) -> tuple[float, str] | tuple[None, None]:
    """The preferred tag's value for a year end (within 10 days), latest filing first."""
    rows = facts[facts["concept"] == concept]
    if rows.empty:
        return None, None
    near = rows[(pd.to_datetime(rows["end"]) - end).abs() <= pd.Timedelta(days=10)]
    if near.empty:
        return None, None
    best = near.sort_values(["rank", "filed"], ascending=[True, False]).iloc[0]
    return float(best["value"]), best["tag"]


def base_table(ticker: str, facts: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for end in year_ends(facts):
        row = {"ticker": ticker, "fy_end": end, "fiscal_year": fiscal_year(end)}
        for concept in BASE_COLUMNS:
            row[concept], _ = pick(facts, concept, end)
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Stock splits
# ---------------------------------------------------------------------------
def split_factors(shares: pd.Series) -> pd.Series:
    """Cumulative split factor for each year, so older share counts match today's basis.

    Recent years are restated after a split, older ones are not, so a split shows up as a
    jump in the diluted share count between two years by close to a whole ratio (2-for-1,
    10-for-1). Ordinary buybacks and issuance move the count by a few percent at most.
    """
    factor = pd.Series(1.0, index=shares.index)
    vals = shares.to_numpy(dtype=float)
    for i in range(len(vals) - 1, 0, -1):
        a, b = vals[i - 1], vals[i]
        if not (a > 0 and b > 0):
            continue
        ratio = b / a
        match = [r for r in SPLIT_RATIOS if abs(ratio / r - 1) < 0.12]
        if ratio > 1.35 and match:
            factor.iloc[:i] *= match[0]
    return factor


# ---------------------------------------------------------------------------
# Ratios
# ---------------------------------------------------------------------------
def _div(a, b):
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where((b == 0) | pd.isna(b) | pd.isna(a), np.nan, a / b)
    return out


def maintenance_capex(capex: pd.Series, dna: pd.Series, mode: str | None = None) -> pd.Series:
    """Buffett's owner earnings subtract only the spending needed to maintain the business."""
    capex = capex.fillna(0)
    if (mode or config.MAINTENANCE_CAPEX) == "all":
        return capex
    return np.minimum(capex, dna.fillna(capex))


def derive(df: pd.DataFrame, prices: pd.DataFrame | None) -> pd.DataFrame:
    d = df.sort_values("fy_end").reset_index(drop=True).copy()
    num = lambda c: pd.to_numeric(d[c], errors="coerce")

    # Shares and per-share figures on today's share basis. Net income / EPS gives each
    # year's share count as reported, which fills years without a share count and catches
    # counts tagged in thousands or millions by mistake.
    reported = num("shares_diluted")
    implied = pd.Series(_div(num("net_income"), num("eps_diluted"))).where(num("eps_diluted").abs() > 0.005)
    ratio = implied / reported
    scale = np.where(ratio > 500, 10 ** np.round(np.log10(ratio.where(ratio > 0))), 1.0)
    scale = np.where(np.abs(ratio / scale - 1) < 0.2, scale, 1.0)
    reported = reported * scale
    shares_asis = reported.where(reported.notna(), implied.where(implied > 0))
    factor = split_factors(shares_asis)
    d["split_factor"] = factor
    d["shares"] = shares_asis * factor
    eps_reported = num("eps_diluted") / factor
    eps_calc = _div(num("net_income"), d["shares"])
    d["eps"] = eps_reported.where(eps_reported.notna(), eps_calc)

    # Gross profit and margins.
    gp = num("gross_profit")
    d["gross_profit"] = gp.where(gp.notna(), num("revenue") - num("cost_of_revenue"))
    rev = num("revenue")
    d["gross_margin"] = 100 * _div(d["gross_profit"], rev)
    d["net_margin"] = 100 * _div(num("net_income"), rev)

    # Operating profit and interest. Without an operating-income line, use pretax income
    # plus interest; companies that report only net interest show it as a negative number.
    net_int = num("net_interest")
    interest = num("interest_expense")
    interest = interest.where(interest.notna(), (-net_int).clip(lower=0))
    d["interest"] = interest
    ebit = num("operating_income")
    d["ebit"] = ebit.where(ebit.notna(), num("pretax_income") + interest.fillna(0))
    d["operating_margin"] = 100 * _div(d["ebit"], rev)
    d["interest_cover"] = _div(d["ebit"], interest)

    # Debt: total long-term debt (or its non-current and current parts) plus short-term borrowings.
    total_lt = num("long_term_debt_total")
    parts = num("long_term_debt_noncurrent") + num("debt_current").fillna(0)
    lt = total_lt.where(total_lt.notna(), parts)
    d["total_debt"] = lt + num("short_term_borrowings").fillna(0)

    eq = num("equity")
    avg_eq = (eq + eq.shift(1)).div(2).where(eq.shift(1).notna(), eq)
    d["negative_equity"] = eq <= 0
    d["roe"] = 100 * pd.Series(_div(num("net_income"), avg_eq)).where(avg_eq > 0)
    d["roa"] = 100 * _div(num("net_income"), num("total_assets"))

    tax = pd.Series(_div(num("income_tax"), num("pretax_income"))).clip(0, 0.35).fillna(0.21)
    d["tax_rate"] = 100 * tax
    nopat = d["ebit"] * (1 - tax)
    ic = d["total_debt"].fillna(0) + eq - num("cash").fillna(0)
    avg_ic = (ic + ic.shift(1)).div(2).where(ic.shift(1).notna(), ic)
    d["roic"] = 100 * pd.Series(_div(nopat, avg_ic)).where(avg_ic > 0)

    capex, dna, ni = num("capex"), num("dep_amort"), num("net_income")
    d["capex_to_ni"] = 100 * pd.Series(_div(capex, ni)).where(ni > 0)
    d["maintenance_capex"] = maintenance_capex(capex, dna)
    d["owner_earnings"] = ni + dna.fillna(0) - d["maintenance_capex"]
    d["free_cash_flow"] = num("operating_cash_flow") - capex.fillna(0)
    d["oe_per_share"] = _div(d["owner_earnings"], d["shares"])
    d["debt_years"] = pd.Series(_div(d["total_debt"], ni)).where(ni > 0)
    d["debt_to_equity"] = pd.Series(_div(d["total_debt"], eq)).where(eq > 0)
    d["current_ratio"] = _div(num("current_assets"), num("current_liabilities"))
    d["bvps"] = _div(eq, d["shares"])
    divs = num("dividends_paid").abs()
    d["dividends_paid"] = divs
    d["dps"] = _div(divs.fillna(0), d["shares"])
    d["payout"] = 100 * pd.Series(_div(divs.fillna(0), ni)).where(ni > 0)
    d["retained_eps"] = d["eps"] - d["dps"]

    # Price at each fiscal year end (split-adjusted weekly closes).
    d["price"] = np.nan
    if prices is not None and not prices.empty:
        p = prices.sort_values("date")
        for i, end in enumerate(d["fy_end"]):
            before = p[p["date"] <= end]
            if not before.empty and (end - before["date"].iloc[-1]).days <= 10:
                d.loc[i, "price"] = before["close"].iloc[-1]
    d["market_cap"] = d["price"] * d["shares"]
    d["pe"] = pd.Series(_div(d["price"], d["eps"])).where(d["eps"] > 0)
    d["pb"] = pd.Series(_div(d["price"], d["bvps"])).where(d["bvps"] > 0)
    return d


def company_table(ticker: str, facts: pd.DataFrame, prices: pd.DataFrame | None,
                  close: float | None = None, market_cap: float | None = None) -> pd.DataFrame:
    """One company's fiscal years with every ratio. Used by the daily pipeline and by the
    dashboard's live search, so a searched ticker is judged exactly like the watchlist."""
    base = base_table(ticker, facts)
    if base.empty:
        return base
    base["shares_estimated"] = False
    # Companies that never report a single diluted share count (several share classes,
    # like Visa) borrow it from Nasdaq's market cap.
    if base["shares_diluted"].isna().all() and market_cap and close and close > 0:
        base["shares_diluted"] = market_cap / close
        base["shares_estimated"] = True
    return derive(base, prices)


def build_annual(facts: pd.DataFrame, weekly: pd.DataFrame | None, latest: pd.DataFrame | None) -> pd.DataFrame:
    frames = []
    for ticker in config.WATCHLIST:
        f = facts[facts["ticker"] == ticker]
        if f.empty:
            continue
        close = cap = None
        if latest is not None:
            row = latest[latest["ticker"] == ticker]
            if not row.empty:
                close = float(row["close"].iloc[0])
                cap = float(row["market_cap"].iloc[0]) if pd.notna(row["market_cap"].iloc[0]) else None
        p = None if weekly is None else weekly[weekly["ticker"] == ticker]
        table = company_table(ticker, f, p, close, cap)
        if not table.empty:
            frames.append(table)
    out = pd.concat(frames, ignore_index=True)
    out["fy_end"] = out["fy_end"].dt.strftime("%Y-%m-%d")
    return out


# ---------------------------------------------------------------------------
# Buffett Indicator (market value of corporate equities / GDP)
# ---------------------------------------------------------------------------
def buffett_band(ratio: float) -> tuple[str, float]:
    for upper, label, mos in config.BUFFETT_BANDS:
        if ratio <= upper:
            return label, mos
    return config.BUFFETT_BANDS[-1][1], config.BUFFETT_BANDS[-1][2]


def build_market(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    wide = raw.pivot_table(index="date", columns="key", values="value", aggfunc="last").sort_index()
    q = wide[["equities", "gdp_nominal"]].dropna().copy()
    q["ratio"] = 100 * (q["equities"] / 1e6) / (q["gdp_nominal"] / 1e3)
    t = np.arange(len(q))
    slope, intercept = np.polyfit(t, np.log(q["ratio"]), 1)
    q["trend"] = np.exp(intercept + slope * t)
    q = q.reset_index()
    q["quarter"] = pd.PeriodIndex(q["date"], freq="Q").astype(str)
    hist = q[["date", "quarter", "ratio", "trend"]].round(3)

    last = q.iloc[-1]
    ratio, as_of, basis = float(last["ratio"]), str(last["date"]), "official"
    if "sp500" in wide:
        idx = wide["sp500"].dropna()
        q_end = (pd.Timestamp(last["date"]) + pd.offsets.QuarterEnd(0)).strftime("%Y-%m-%d")
        at_end = idx[idx.index <= q_end]
        if not at_end.empty and idx.index.max() > at_end.index.max():
            gdp_latest = wide["gdp_nominal"].dropna().iloc[-1] / 1e3
            eq_now = (last["equities"] / 1e6) * idx.iloc[-1] / at_end.iloc[-1]
            ratio, as_of, basis = 100 * eq_now / gdp_latest, idx.index.max(), "estimate"
    band, mos = buffett_band(ratio)
    y10 = wide["treasury_10y"].dropna() if "treasury_10y" in wide else pd.Series(dtype=float)
    now = pd.DataFrame([{
        "as_of": as_of, "buffett_pct": round(ratio, 1), "basis": basis,
        "official_quarter": last["quarter"], "official_pct": round(float(last["ratio"]), 1),
        "trend_pct": round(float(np.exp(intercept + slope * (len(q) - 1))), 1),
        "band": band, "margin_of_safety": mos,
        "treasury_10y": float(y10.iloc[-1]) if not y10.empty else np.nan,
        "treasury_date": y10.index[-1] if not y10.empty else "",
    }])
    return hist, now


# ---------------------------------------------------------------------------
def main() -> int:
    facts = read_csv_or_none(config.FACTS_RAW_FILE)
    if facts is None or facts.empty:
        print("No SEC data yet. Run collect_fundamentals.py first.")
        return 1
    weekly = read_csv_or_none(config.PRICES_RAW_FILE, parse_dates=["date"])
    latest = read_csv_or_none(config.LATEST_PRICE_FILE)
    annual = build_annual(facts, weekly, latest)
    write_csv_if_changed(annual.round(6), config.ANNUAL_FILE)
    print(f"annual.csv: {annual['ticker'].nunique()} companies, {len(annual)} company-years")

    market_raw = read_csv_or_none(config.MARKET_RAW_FILE)
    if market_raw is not None and not market_raw.empty:
        hist, now = build_market(market_raw)
        write_csv_if_changed(hist, config.MARKET_FILE)
        write_csv_if_changed(now, config.MARKET_NOW_FILE)
        print(f"Buffett Indicator {now['buffett_pct'].iloc[0]:.0f}% ({now['band'].iloc[0]}), "
              f"margin of safety required {now['margin_of_safety'].iloc[0]:.0f}%")

    import berkshire
    berkshire.main()                                  # Berkshire's 13F portfolio
    import buffett                                    # tests and valuation use annual.csv
    return buffett.main()


if __name__ == "__main__":
    sys.exit(main())
