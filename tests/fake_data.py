"""Synthetic SEC, Nasdaq, and FRED responses for the tests."""

from __future__ import annotations

import pandas as pd

YEARS = list(range(2015, 2026))          # fiscal years ending Dec 31


def wonderful(n: int = len(YEARS)) -> dict[str, list[float]]:
    """A Coca-Cola-like business: high returns, wide margins, little capital, shrinking share count."""
    rev = [40e9 * 1.06 ** i for i in range(n)]
    ni = [r * 0.22 for r in rev]
    shares = [4.4e9 * 0.99 ** i for i in range(n)]
    return {
        "revenue": rev, "cost_of_revenue": [r * 0.4 for r in rev], "operating_income": [r * 0.3 for r in rev],
        "pretax_income": [r * 0.28 for r in rev], "income_tax": [r * 0.06 for r in rev], "net_income": ni,
        "eps_diluted": [x / s for x, s in zip(ni, shares)], "shares_diluted": shares,
        "dep_amort": [r * 0.03 for r in rev], "capex": [r * 0.03 for r in rev],
        "operating_cash_flow": [x * 1.1 for x in ni], "interest_expense": [r * 0.01 for r in rev],
        "dividends_paid": [x * 0.5 for x in ni], "buybacks": [x * 0.3 for x in ni],
        "equity": [x / 0.3 for x in ni], "total_assets": [x * 10 for x in ni],
        "current_assets": [30e9] * n, "current_liabilities": [20e9] * n, "cash": [10e9] * n,
        "long_term_debt_total": [x * 1.0 for x in ni], "short_term_borrowings": [0.0] * n,
    }


def weak(n: int = len(YEARS)) -> dict[str, list[float]]:
    """A low-margin, heavily indebted business whose earnings swing and share count grows."""
    rev = [50e9] * n
    ni = [2e9 if i % 2 else -0.5e9 for i in range(n)]
    shares = [1e9 * 1.05 ** i for i in range(n)]
    return {
        "revenue": rev, "cost_of_revenue": [r * 0.85 for r in rev], "operating_income": [3e9] * n,
        "pretax_income": [x * 1.2 for x in ni], "income_tax": [0.2e9] * n, "net_income": ni,
        "eps_diluted": [x / s for x, s in zip(ni, shares)], "shares_diluted": shares,
        "dep_amort": [3e9] * n, "capex": [5e9] * n, "operating_cash_flow": [4e9] * n,
        "interest_expense": [2e9] * n, "dividends_paid": [0.5e9] * n, "buybacks": [0.0] * n,
        "equity": [10e9] * n, "total_assets": [80e9] * n, "current_assets": [10e9] * n,
        "current_liabilities": [15e9] * n, "cash": [2e9] * n, "long_term_debt_total": [40e9] * n,
        "short_term_borrowings": [5e9] * n,
    }


def bank(n: int = len(YEARS)) -> dict[str, list[float]]:
    ni = [30e9 * 1.07 ** i for i in range(n)]
    shares = [3.5e9 * 0.98 ** i for i in range(n)]
    return {"revenue": [x * 3 for x in ni], "net_income": ni, "eps_diluted": [x / s for x, s in zip(ni, shares)],
            "shares_diluted": shares, "dividends_paid": [x * 0.3 for x in ni], "buybacks": [x * 0.3 for x in ni],
            "equity": [x / 0.15 for x in ni], "total_assets": [x * 80 for x in ni],
            "pretax_income": [x * 1.25 for x in ni], "income_tax": [x * 0.25 for x in ni]}


def companyfacts(values: dict[str, list[float]], years=YEARS, split: tuple[int, float] | None = None,
                 tag_overrides: dict[str, str] | None = None) -> dict:
    """SEC companyfacts JSON. Each figure is filed in the 10-K after its year ends, and each year
    is filed again (restated, 1% higher for net income) in the next year's 10-K. A quarterly
    10-Q fact is added to make sure it is ignored. split=(year, ratio): share counts and EPS
    before `year` are reported on the old basis (as old filings were)."""
    import config
    gaap: dict = {}
    for concept, vals in values.items():
        tags = config.DURATION_TAGS.get(concept) or config.INSTANT_TAGS.get(concept)
        tag = (tag_overrides or {}).get(concept, tags[0])
        unit = config.UNITS.get(concept, "USD")
        instant = concept in config.INSTANT_TAGS
        entries = []
        for y, v in zip(years, vals):
            if split and y < split[0] and concept in ("shares_diluted", "eps_diluted"):
                v = v / split[1] if concept == "shares_diluted" else v * split[1]
            base = {"end": f"{y}-12-31", "val": v, "fy": y + 1, "fp": "FY", "form": "10-K", "filed": f"{y + 1}-02-20"}
            if not instant:
                base["start"] = f"{y}-01-01"
            entries.append(base)
            if concept == "net_income":     # restated in the following year's report
                entries.append({**base, "val": v * 1.01, "filed": f"{y + 2}-02-20", "fy": y + 2})
        if not instant:
            entries.append({"start": f"{years[-1]}-07-01", "end": f"{years[-1]}-09-30", "val": 1.0,
                            "fy": years[-1], "fp": "Q3", "form": "10-Q", "filed": f"{years[-1]}-10-30"})
        gaap[tag] = {"units": {unit: entries}}
    return {"facts": {"us-gaap": gaap, "dei": {}}}


def submissions(sic: int, accn: str = "0000000000-26-000001") -> dict:
    return {"sic": str(sic), "sicDescription": "Test industry", "fiscalYearEnd": "1231",
            "filings": {"recent": {"form": ["10-Q", "10-K", "8-K"], "accessionNumber": ["q", accn, "x"]}}}


def tickers(watchlist: dict) -> dict:
    return {str(i): {"cik_str": 1000 + i, "ticker": t, "title": n.upper()} for i, (t, n) in enumerate(watchlist.items())}


def nasdaq(start_price: float = 50.0, growth: float = 0.08, end: str = "2026-12-04") -> dict:
    days = pd.bdate_range("2016-01-04", end)
    n = len(days)
    rows = [{"date": d.strftime("%m/%d/%Y"), "close": f"${start_price * (1 + growth) ** (i / 252):,.2f}",
             "volume": "1,000", "open": "$1", "high": "$1", "low": "$1"} for i, d in enumerate(days)]
    return {"data": {"symbol": "X", "totalRecords": n, "tradesTable": {"rows": rows[::-1]}}}


def fred(series_id: str, start: str) -> str:
    lines = [f"observation_date,{series_id}"]
    if series_id == "DAAA":
        lines += [f"{d:%Y-%m-%d},5.40" for d in pd.bdate_range("2026-11-01", "2026-12-03")]
    elif series_id == "DGS10":
        lines += [f"{d:%Y-%m-%d},4.50" for d in pd.bdate_range("2026-11-01", "2026-12-03")]
    elif series_id == "SP500":
        lines += [f"{d:%Y-%m-%d},{6000 if d <= pd.Timestamp('2026-06-30') else 6600}"
                  for d in pd.bdate_range("2025-01-01", "2026-12-03")]
    else:
        q = pd.date_range("1950-01-01", "2026-04-01" if series_id == "NCBEILQ027S" else "2026-07-01", freq="QS")
        for i, d in enumerate(q):
            gdp = 300.0 * 1.015 ** i
            v = gdp if series_id == "GDP" else gdp * (0.5 + 1.5 * i / (len(q) - 1)) * 1000
            lines.append(f"{d:%Y-%m-%d},{v:.1f}")
    return "\n".join(lines) + "\n"
