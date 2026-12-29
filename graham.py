"""Benjamin Graham's tests and value, beside the Buffett reading of the same company.

From *The Intelligent Investor* (1973 edition):
    chapter 14  seven tests for the defensive investor: size, financial condition, earnings
                stability, dividend record, earnings growth, a moderate P/E, a moderate price to book
    chapter 15  five looser tests for the enterprising investor, and "net-net" bargains bought
                below two-thirds of net current asset value
    chapter 11  the value formula, revised in 1974: EPS x (8.5 + 2g) x 4.4 / Y, where g is the
                expected growth rate and Y today's yield on Aaa corporate bonds

The recommendation follows the tests: all seven defensive tests passed is Graham's buy for a
defensive investor; otherwise the enterprising tests and the net-net rule are tried, and the
price tests say whether a sound company is simply too expensive. Thresholds live in config.py.
A rule-based reading for learning, not investment advice.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

import config


@dataclass
class Test:
    group: str           # "Defensive" or "Enterprising"
    key: str
    name: str
    rule: str
    value: str
    passed: bool | None  # None = not applicable or not enough data
    note: str = ""


def _f(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return x


def _ok(x) -> bool:
    return x is not None and np.isfinite(_f(x))


def money(v) -> str:
    if not _ok(v):
        return "n/a"
    a, sign = abs(v), "-" if v < 0 else ""
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if a >= div:
            return f"{sign}${a / div:,.1f}{suf}"
    return f"{sign}${a:,.2f}"


def long_term_debt(row: pd.Series) -> float:
    """Long-term debt excluding the part due within a year (Graham compares it with working capital)."""
    nc = _f(row.get("long_term_debt_noncurrent"))
    if np.isfinite(nc):
        return nc
    total = _f(row.get("long_term_debt_total"))
    if np.isfinite(total):
        cur = _f(row.get("debt_current"))
        return total - (cur if np.isfinite(cur) else 0.0)
    return _f(row.get("total_debt"))


def growth_estimate(d: pd.DataFrame) -> float | None:
    """Growth of 3-year average EPS over the record, % a year (Graham's g came from the record too)."""
    eps = d["eps"].dropna()
    if len(eps) < 6:
        return None
    a, b = eps.iloc[:3].mean(), eps.iloc[-3:].mean()
    if a <= 0 or b <= 0:
        return None
    return 100 * ((b / a) ** (1 / (len(eps) - 3)) - 1)


def bond_yield(market_now: pd.DataFrame | None) -> tuple[float | None, str]:
    """Today's Aaa corporate bond yield, or the 10-year Treasury if the Aaa yield is missing."""
    if market_now is None or market_now.empty:
        return None, ""
    m = market_now.iloc[0]
    aaa = _f(m.get("aaa_yield"))
    if np.isfinite(aaa) and aaa > 0:
        return aaa, "Moody's Aaa corporate bond yield"
    t = _f(m.get("treasury_10y"))
    return (t, "10-year Treasury (the Aaa yield was not available)") if np.isfinite(t) and t > 0 else (None, "")


def assess(d: pd.DataFrame, kind: str, price: float, recent: dict | None = None,
           market_now: pd.DataFrame | None = None) -> tuple[list[Test], dict]:
    """Graham's tests, value, and recommendation for one company (d: annual rows, oldest first)."""
    recent = recent or {}
    fin = kind in ("bank", "insurer")
    last = d.iloc[-1]
    tests: list[Test] = []
    add = lambda *a, **k: tests.append(Test(*a, **k))
    n_years = len(d)

    eps_now = _f(recent.get("ttm_eps"))
    eps_now = eps_now if np.isfinite(eps_now) else _f(last["eps"])
    bvps = _f(recent.get("bvps_now"))
    bvps = bvps if np.isfinite(bvps) else _f(last["bvps"])
    tbvps = _f(recent.get("tangible_bvps_now"))
    if not np.isfinite(tbvps) and np.isfinite(_f(last.get("equity"))) and _f(last.get("shares")) > 0 \
            and ("goodwill" in d or "intangibles" in d):
        intang = sum(_f(last.get(c)) for c in ("goodwill", "intangibles") if np.isfinite(_f(last.get(c))))
        tbvps = (_f(last["equity"]) - intang) / _f(last["shares"])
    shares = _f(recent.get("shares_now"))
    shares = shares if np.isfinite(shares) and shares > 0 else _f(last["shares"])

    # --- Defensive investor (chapter 14) ------------------------------------------------
    rev = _f(last.get("revenue"))
    add("Defensive", "size", "1. Adequate size", f"Annual sales of {money(config.GRAHAM_MIN_REVENUE)} or more",
        money(rev) if np.isfinite(rev) else "Not reported",
        None if not np.isfinite(rev) else rev >= config.GRAHAM_MIN_REVENUE,
        "Graham asked for $100 million of sales in 1972 dollars, about $800 million today.")

    cr = _f(last.get("current_ratio"))
    nca = _f(last.get("current_assets")) - _f(last.get("current_liabilities"))
    ltd = long_term_debt(last)
    if fin:
        add("Defensive", "condition", "2. Strong financial condition",
            f"Current ratio {config.GRAHAM_CURRENT_RATIO:.0f} or more; long-term debt no more than working capital",
            "Not applicable", None, "Banks and insurers have no current assets in Graham's sense.")
    elif not np.isfinite(cr):
        add("Defensive", "condition", "2. Strong financial condition",
            f"Current ratio {config.GRAHAM_CURRENT_RATIO:.0f} or more; long-term debt no more than working capital",
            "Not reported", None)
    else:
        if np.isfinite(ltd) and np.isfinite(nca):
            debt_ok = bool(ltd <= max(nca, 0))
            debt_txt = f"long-term debt {money(ltd)} vs. working capital {money(nca)}"
        elif not np.isfinite(ltd):
            debt_ok = True if np.isfinite(nca) and nca > 0 else None
            debt_txt = "long-term debt not reported"
        else:
            debt_ok, debt_txt = None, "working capital not reported"
        add("Defensive", "condition", "2. Strong financial condition",
            f"Current ratio {config.GRAHAM_CURRENT_RATIO:.0f} or more; long-term debt no more than working capital",
            f"Current ratio {cr:.2f}; {debt_txt}",
            False if cr < config.GRAHAM_CURRENT_RATIO else debt_ok)

    ni = d["net_income"].tail(config.GRAHAM_EARNINGS_YEARS).dropna()
    if len(ni) >= 5:
        losses = int((ni <= 0).sum())
        add("Defensive", "stability", "3. Earnings stability",
            f"Positive earnings in each of the past {config.GRAHAM_EARNINGS_YEARS} years",
            f"{len(ni) - losses} of {len(ni)} years profitable", losses == 0,
            "" if len(ni) >= config.GRAHAM_EARNINGS_YEARS else f"Only {len(ni)} years on file.")
    else:
        add("Defensive", "stability", "3. Earnings stability", "Positive earnings for 10 years", "Not enough data", None)

    dv = d["dividends_paid"].tail(11)
    known = dv.notna()
    if known.sum() >= 5:
        paid = int((dv[known] > 0).sum())
        add("Defensive", "dividends", "4. Dividend record",
            f"Uninterrupted dividends for at least {config.GRAHAM_DIVIDEND_YEARS} years",
            f"Paid in {paid} of {int(known.sum())} years on file", paid == int(known.sum()),
            f"The 10-K data covers about {n_years} years, so the test checks every year on file; Graham asked for 20.")
    else:
        add("Defensive", "dividends", "4. Dividend record", f"Dividends for {config.GRAHAM_DIVIDEND_YEARS} years",
            "No dividends reported", False if d["dividends_paid"].notna().sum() == 0 and n_years >= 5 else None,
            "The company reports no dividend payments in its 10-K cash flow statements.")

    eps = d["eps"].dropna().tail(11)
    if len(eps) >= 6:
        a, b = eps.iloc[:3].mean(), eps.iloc[-3:].mean()
        g = 100 * (b / a - 1) if a > 0 else float("nan")
        add("Defensive", "growth", "5. Earnings growth",
            f"3-year average EPS up at least one-third over 10 years",
            f"${a:,.2f} to ${b:,.2f} ({g:+.0f}%)" if np.isfinite(g) else f"${a:,.2f} to ${b:,.2f} (no base)",
            bool(np.isfinite(g) and g >= config.GRAHAM_EPS_GROWTH),
            "" if len(eps) >= 11 else f"Over {len(eps) - 3} years (the data on file).")
    else:
        add("Defensive", "growth", "5. Earnings growth", "3-year average EPS up a third", "Not enough data", None)

    eps3 = d["eps"].dropna().tail(3)
    avg3 = float(eps3.mean()) if len(eps3) == 3 else float("nan")
    pe3 = price / avg3 if np.isfinite(avg3) and avg3 > 0 else float("nan")
    add("Defensive", "pe", "6. Moderate price to earnings",
        f"Price at most {config.GRAHAM_PE_MAX:.0f} x average earnings of the past 3 years",
        f"{pe3:.1f} x ${avg3:,.2f}" if np.isfinite(pe3) else ("Losses on average" if np.isfinite(avg3) else "n/a"),
        None if not np.isfinite(avg3) else bool(np.isfinite(pe3) and pe3 <= config.GRAHAM_PE_MAX))
    pb = price / bvps if np.isfinite(bvps) and bvps > 0 else float("nan")
    if np.isfinite(pb):
        prod = pe3 * pb if np.isfinite(pe3) else float("nan")
        ok = pb <= config.GRAHAM_PB_MAX or (np.isfinite(prod) and prod <= config.GRAHAM_PE_PB_MAX)
        add("Defensive", "pb", "7. Moderate price to assets",
            f"Price to book at most {config.GRAHAM_PB_MAX}, or P/E x P/B at most {config.GRAHAM_PE_PB_MAX:g}",
            f"P/B {pb:.2f}" + (f"; P/E x P/B {prod:.1f}" if np.isfinite(prod) else ""), bool(ok))
    else:
        add("Defensive", "pb", "7. Moderate price to assets", f"Price to book at most {config.GRAHAM_PB_MAX}",
            "Negative book value" if np.isfinite(bvps) else "n/a", False if np.isfinite(bvps) else None,
            "Buybacks have pushed shareholders' equity below zero." if np.isfinite(bvps) else "")

    # --- Enterprising investor (chapter 15) ---------------------------------------------
    total_debt = _f(last.get("total_debt"))
    if fin:
        add("Enterprising", "e_condition", "Financial condition",
            f"Current ratio {config.GRAHAM_ENT_CURRENT_RATIO} or more; debt at most 110% of working capital",
            "Not applicable", None, "Banks and insurers have no current assets in Graham's sense.")
    elif np.isfinite(cr):
        debt = total_debt if np.isfinite(total_debt) else ltd
        dok = (not np.isfinite(debt)) or (np.isfinite(nca) and nca > 0 and debt <= config.GRAHAM_ENT_DEBT_TO_NCA * nca)
        add("Enterprising", "e_condition", "Financial condition",
            f"Current ratio {config.GRAHAM_ENT_CURRENT_RATIO} or more; debt at most 110% of working capital",
            f"Current ratio {cr:.2f}; debt {money(debt)} vs. working capital {money(nca)}",
            bool(cr >= config.GRAHAM_ENT_CURRENT_RATIO and dok))
    else:
        add("Enterprising", "e_condition", "Financial condition", "Current ratio 1.5 or more", "Not reported", None)
    ni5 = d["net_income"].tail(config.GRAHAM_ENT_EARNINGS_YEARS).dropna()
    add("Enterprising", "e_stability", "Earnings stability", f"No loss in the past {config.GRAHAM_ENT_EARNINGS_YEARS} years",
        f"{int((ni5 > 0).sum())} of {len(ni5)} years profitable" if len(ni5) else "n/a",
        bool((ni5 > 0).all()) if len(ni5) >= 3 else None)
    dlast = _f(last.get("dividends_paid"))
    add("Enterprising", "e_dividend", "Dividend record", "Some current dividend",
        f"{money(dlast)} paid last year" if np.isfinite(dlast) and dlast > 0 else "None reported",
        bool(np.isfinite(dlast) and dlast > 0))
    if len(eps) >= 6:
        then = eps.iloc[-6]
        add("Enterprising", "e_growth", "Earnings growth", "Last year's EPS above that of 5 years earlier",
            f"${eps.iloc[-1]:,.2f} vs. ${then:,.2f}", bool(eps.iloc[-1] > then))
    else:
        add("Enterprising", "e_growth", "Earnings growth", "EPS above 5 years earlier", "Not enough data", None)
    if np.isfinite(tbvps) and tbvps > 0:
        ptb = price / tbvps
        add("Enterprising", "e_price", "Price", f"Under {config.GRAHAM_ENT_PRICE_TO_TANGIBLE:.0%} of net tangible assets per share",
            f"{ptb:.2f} x tangible book of ${tbvps:,.2f}", bool(ptb <= config.GRAHAM_ENT_PRICE_TO_TANGIBLE))
    else:
        add("Enterprising", "e_price", "Price", "Under 120% of net tangible assets per share",
            "Tangible book is negative" if np.isfinite(tbvps) else "n/a",
            False if np.isfinite(tbvps) else None,
            "Goodwill and other intangible assets exceed shareholders' equity." if np.isfinite(tbvps) else "")

    # --- Value -----------------------------------------------------------------------------
    y, y_basis = bond_yield(market_now)
    g = growth_estimate(d)
    g_used = float(np.clip(g, 0.0, config.GRAHAM_GROWTH_CAP)) if g is not None else 0.0
    value = (eps_now * (config.GRAHAM_BASE_PE + 2 * g_used) * config.GRAHAM_AAA_1962 / y
             if np.isfinite(eps_now) and eps_now > 0 and y else float("nan"))
    number = (math.sqrt(config.GRAHAM_MULTIPLE * eps_now * bvps)
              if np.isfinite(eps_now) and np.isfinite(bvps) and eps_now > 0 and bvps > 0 else float("nan"))
    ncav = float("nan")
    if not fin:
        ca, ta, eq = _f(last.get("current_assets")), _f(last.get("total_assets")), _f(last.get("equity"))
        if np.isfinite(ca) and np.isfinite(ta) and np.isfinite(eq) and shares > 0:
            ncav = (ca - (ta - eq)) / shares

    # --- Recommendation --------------------------------------------------------------------
    defn = [t for t in tests if t.group == "Defensive"]
    ent = [t for t in tests if t.group == "Enterprising"]
    d_app = [t for t in defn if t.passed is not None]
    e_app = [t for t in ent if t.passed is not None]
    d_pass = sum(bool(t.passed) for t in d_app)
    e_pass = sum(bool(t.passed) for t in e_app)
    price_tests = [t for t in defn if t.key in ("pe", "pb") and t.passed is not None]
    quality_tests = [t for t in d_app if t.key not in ("pe", "pb")]
    price_ok = bool(price_tests) and all(t.passed for t in price_tests)
    quality_ok = bool(quality_tests) and all(t.passed for t in quality_tests)
    net_net = np.isfinite(ncav) and ncav > 0 and price <= config.GRAHAM_NET_NET * ncav
    buy_below = value * (1 - config.GRAHAM_MOS / 100) if np.isfinite(value) else float("nan")
    if len(d_app) < 5:
        verdict, tone = "Not enough data", "gray"
    elif d_pass == len(d_app) and len(price_tests) == 2:
        verdict, tone = "Buy for the defensive investor: passes all of Graham's tests", "blue"
    elif net_net:
        verdict, tone = "Net-net bargain: priced below two-thirds of working capital", "blue"
    elif e_app and e_pass == len(e_app) and any(t.key == "e_price" for t in e_app):
        verdict, tone = "Bargain for the enterprising investor", "blue"
    elif quality_ok:
        verdict, tone = "Sound company, too expensive for Graham", "gray"
    elif price_ok:
        verdict, tone = "Cheap, but fails Graham's safety tests", "orange"
    else:
        verdict, tone = "Pass: fails Graham's tests and his price limits", "orange"

    row = {"gr_verdict": verdict, "gr_tone": tone, "gr_def_passed": d_pass, "gr_def_total": len(d_app),
           "gr_ent_passed": e_pass, "gr_ent_total": len(e_app), "gr_value": value, "gr_buy_below": buy_below,
           "gr_upside_pct": 100 * (value / price - 1) if np.isfinite(value) and price > 0 else float("nan"),
           "gr_number": number, "gr_pe3": pe3, "gr_pb": pb, "gr_ncav_ps": ncav, "gr_growth": g_used,
           "gr_growth_hist": g if g is not None else float("nan"), "gr_eps": eps_now, "gr_yield": y if y else float("nan"),
           "gr_yield_basis": y_basis}
    return tests, row


def summary(row: dict | pd.Series, price: float) -> str:
    """One paragraph in plain words."""
    p = f"Passes {int(row['gr_def_passed'])} of {int(row['gr_def_total'])} of Graham's defensive tests"
    p += f" and {int(row['gr_ent_passed'])} of {int(row['gr_ent_total'])} of his enterprising tests."
    if _ok(row.get("gr_value")):
        rel = row["gr_upside_pct"]
        p += (f" His formula puts the value at ${row['gr_value']:,.2f}, {abs(rel):.0f}% "
              f"{'above' if rel > 0 else 'below'} the ${price:,.2f} price; with his one-third margin of safety "
              f"he would buy below ${row['gr_buy_below']:,.2f}.")
    else:
        p += " Without positive earnings his value formula gives no value."
    return p
