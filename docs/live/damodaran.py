"""A Damodaran-style intrinsic valuation, following the approach Aswath Damodaran (NYU Stern)
teaches and publishes: turn a story about the business into numbers, value the cash flows,
and act on the gap between price and value.

Operating companies: free cash flow to the firm over 10 years.
    Revenue grows at its recent pace for five years, then slows to the risk-free rate by year 10.
    The operating margin moves from today's level to a target margin by year 5.
    Growth is paid for: reinvestment = change in revenue / sales-to-capital ratio.
    Taxes move from the company's effective rate to the marginal rate (25%) by year 10.
    Cost of capital, bottom up: industry unlevered beta relevered at the company's market
    debt-to-equity, times his implied equity risk premium, plus the 10-year Treasury rate;
    the cost of debt is the Treasury rate plus a default spread for the rating its interest
    coverage implies. It drifts toward a mature company's cost of capital in years 6 to 10.
    After year 10 the company grows at the risk-free rate and earns its cost of capital on new
    investment (no lasting excess returns), so the terminal value rewards growth only if the
    story says the edge lasts.
    Equity value = value of operations - debt + cash, divided by diluted shares.
Banks and insurers: the excess return model, since debt is their raw material.
    Equity value = book value + present value of (ROE - cost of equity) x book value, with ROE
    fading to the cost of equity by year 10.
Decision: no fixed margin of safety. A simulation varies the uncertain inputs and the verdict
depends on where the price falls in the range of values.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
import pandas as pd

import config
from pipeline_utils import read_csv_or_none

FIN = ("bank", "insurer")


# ---------------------------------------------------------------------------
# Inputs he publishes
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _files(stamp: str) -> dict:
    erp = read_csv_or_none(config.DAMODARAN_ERP_RAW_FILE)
    ind = read_csv_or_none(config.DAMODARAN_INDUSTRY_FILE)
    tick = read_csv_or_none(config.DAMODARAN_TICKERS_FILE)
    rat = read_csv_or_none(config.DAMODARAN_RATINGS_FILE)
    return {"erp": erp, "industries": ind, "tickers": tick, "ratings": rat}


def context(treasury_10y: float | None = None) -> dict:
    """Risk premium, risk-free rate, industry table, company-industry map, rating table."""
    stamp = "|".join(str(p.stat().st_mtime) if p.exists() else "-" for p in
                     (config.DAMODARAN_ERP_RAW_FILE, config.DAMODARAN_INDUSTRY_FILE,
                      config.DAMODARAN_TICKERS_FILE, config.DAMODARAN_RATINGS_FILE))
    f = _files(stamp)
    erp_row = f["erp"].iloc[-1] if f["erp"] is not None and not f["erp"].empty else None
    rf = treasury_10y if treasury_10y else (float(erp_row["riskfree"]) if erp_row is not None and
                                            pd.notna(erp_row["riskfree"]) else 4.5)
    return {"erp": float(erp_row["erp"]) if erp_row is not None else config.DEFAULT_ERP,
            "erp_date": str(erp_row["date"]) if erp_row is not None else "default",
            "rf": float(rf), **{k: f[k] for k in ("industries", "tickers", "ratings")}}


def industry_for(ticker: str, kind: str, ctx: dict) -> dict:
    ind, tick = ctx["industries"], ctx["tickers"]
    name = None
    if tick is not None:
        hit = tick[tick["ticker"] == ticker.upper()]
        name = hit["industry"].iloc[0] if not hit.empty else None
    if name is None:                               # not in his list: fall back by type of business
        name = {"bank": "Bank (Money Center)", "insurer": "Insurance (Prop/Cas.)"}.get(
            kind, "Total Market (without financials)")
    if ind is not None:
        row = ind[ind["industry"] == name]
        if row.empty:
            row = ind[ind["industry"].str.startswith(name.split(" (")[0])]
        if row.empty:
            row = ind[ind["industry"] == "Total Market (without financials)"]
        if not row.empty:
            r = row.iloc[0]
            return {"industry": r["industry"], "unlevered_beta": float(r["unlevered_beta"]),
                    "beta": float(r["beta"]), "pretax_margin": float(r["pretax_margin"]),
                    "sales_to_capital": float(r["sales_to_capital"]), "cost_of_capital": float(r["cost_of_capital"])}
    return {"industry": name, "unlevered_beta": 0.9, "beta": 1.0, "pretax_margin": 13.0,
            "sales_to_capital": 1.4, "cost_of_capital": np.nan}


def synthetic_rating(coverage: float, ctx: dict) -> tuple[str, float]:
    """Rating and default spread (%) for an interest coverage ratio (his large-firm table)."""
    tab = ctx.get("ratings")
    if coverage is None or (isinstance(coverage, float) and math.isnan(coverage)):
        coverage = 12.5                            # no interest reported: treat as very safe
    if tab is not None and not tab.empty:
        for r in tab.sort_values("coverage_low", ascending=False).itertuples():
            if coverage > r.coverage_low:
                return r.rating, float(r.spread)
        last = tab.sort_values("coverage_low").iloc[0]
        return last["rating"], float(last["spread"])
    for low, rating, spread in config.FALLBACK_RATINGS:
        if coverage > low:
            return rating, spread
    return "D", config.FALLBACK_RATINGS[-1][2]


# ---------------------------------------------------------------------------
# The story, as numbers
# ---------------------------------------------------------------------------
def story(ticker: str, d: pd.DataFrame, kind: str, price: float, ctx: dict) -> dict:
    """Default inputs: the company's recent record, his industry data, and today's market."""
    last = d.iloc[-1]
    ind = industry_for(ticker, kind, ctx)
    rf, erp, tax_m = ctx["rf"], ctx["erp"], config.MARGINAL_TAX
    shares = float(last["shares"])
    cap = price * shares
    debt = float(last["total_debt"]) if pd.notna(last["total_debt"]) else 0.0
    cash = float(last["cash"]) if pd.notna(last.get("cash")) else 0.0
    out = {"ticker": ticker, "kind": kind, "price": price, "shares": shares, "market_cap": cap,
           "debt": debt, "cash": cash, "rf": rf, "erp": erp, "erp_date": ctx["erp_date"], **ind}
    if kind in FIN:
        roe = d["roe"].tail(5).dropna()
        pay = d["payout"].tail(5).dropna().clip(0, 100)
        out.update({"book_equity": float(last["equity"]) if pd.notna(last["equity"]) else np.nan,
                    "roe": float(roe.mean()) if len(roe) else np.nan,
                    "payout": float(pay.mean()) if len(pay) else 30.0,
                    "beta_levered": ind["beta"]})
        out["cost_of_equity"] = rf + out["beta_levered"] * erp
        return out

    rev = d["revenue"].dropna()
    g = 100 * ((rev.iloc[-1] / rev.iloc[-6]) ** (1 / 5) - 1) if len(rev) >= 6 and rev.iloc[-6] > 0 else \
        (100 * ((rev.iloc[-1] / rev.iloc[0]) ** (1 / max(len(rev) - 1, 1)) - 1) if len(rev) >= 2 and rev.iloc[0] > 0 else 3.0)
    margins = (100 * d["ebit"] / d["revenue"]).dropna()
    margin_now = float(margins.iloc[-1]) if len(margins) else ind["pretax_margin"]
    margin_target = float(margins.tail(5).median()) if len(margins) else ind["pretax_margin"]
    ic = (d["total_debt"].fillna(0) + d["equity"] - d["cash"].fillna(0))
    s2c_company = (d["revenue"] / ic).where(ic > 0).tail(3).median()
    # The company's own record first (as with its margin); his industry ratio if that is unusable.
    if pd.notna(s2c_company) and 0.3 <= s2c_company <= 8:
        s2c, s2c_source = s2c_company, "its own last three years"
    elif ind["sales_to_capital"] and 0.3 <= ind["sales_to_capital"] <= 8:
        s2c, s2c_source = ind["sales_to_capital"], "his industry average"
    else:
        s2c, s2c_source = 1.5, "a typical company's"
    tax_eff = float(d["tax_rate"].tail(3).mean()) if d["tax_rate"].notna().any() else tax_m
    de = debt / cap if cap > 0 else 0.0
    beta_l = ind["unlevered_beta"] * (1 + (1 - tax_m / 100) * de)
    ke = rf + beta_l * erp
    coverage = float(last["interest_cover"]) if pd.notna(last.get("interest_cover")) else np.nan
    rating, spread = synthetic_rating(coverage, ctx)
    kd = rf + spread
    wd = debt / (debt + cap) if debt + cap > 0 else 0.0
    wacc = (1 - wd) * ke + wd * kd * (1 - tax_m / 100)
    w_m = config.MATURE_DEBT_WEIGHT
    wacc_mature = (1 - w_m) * (rf + erp) + w_m * (rf + config.MATURE_DEBT_SPREAD) * (1 - tax_m / 100)
    out.update({
        "revenue": float(rev.iloc[-1]), "growth": float(np.clip(g, -5, 25)), "growth_hist": float(g),
        "margin_now": margin_now, "margin_target": margin_target,
        "sales_to_capital": float(np.clip(s2c, 0.2, 8.0)) if pd.notna(s2c) else 1.5,
        "sales_to_capital_company": float(s2c_company) if pd.notna(s2c_company) else np.nan,
        "sales_to_capital_industry": ind["sales_to_capital"], "sales_to_capital_source": s2c_source,
        "tax_effective": float(np.clip(tax_eff, 0, 35)), "debt_to_equity": de, "beta_levered": beta_l,
        "cost_of_equity": ke, "rating": rating, "spread": spread, "cost_of_debt": kd, "debt_weight": wd,
        "wacc": wacc, "wacc_mature": max(wacc_mature, rf + 1.0), "terminal_growth": rf,
        "roic_terminal": None,                      # None = earns its cost of capital after year 10
        "roic_company": float(d["roic"].tail(3).median()) if d["roic"].notna().any() else np.nan,
    })
    return out


# ---------------------------------------------------------------------------
# Valuation
# ---------------------------------------------------------------------------
def fcff_value(s: dict) -> dict:
    """Free cash flow to the firm, 10 years plus a terminal value; returns the year-by-year table."""
    rows = []
    rev, tax_m = s["revenue"], config.MARGINAL_TAX
    g_t = min(s["terminal_growth"], s["wacc_mature"] - 0.5)
    df_cum, pv_sum = 1.0, 0.0
    for t in range(1, 11):
        g = s["growth"] if t <= 5 else s["growth"] + (g_t - s["growth"]) * (t - 5) / 5
        new_rev = rev * (1 + g / 100)
        m = s["margin_now"] + (s["margin_target"] - s["margin_now"]) * min(t, 5) / 5
        tax = s["tax_effective"] if t <= 5 else s["tax_effective"] + (tax_m - s["tax_effective"]) * (t - 5) / 5
        ebit = new_rev * m / 100
        nopat = ebit * (1 - tax / 100) if ebit > 0 else ebit
        reinv = (new_rev - rev) / s["sales_to_capital"]
        fcff = nopat - reinv
        w = s["wacc"] if t <= 5 else s["wacc"] + (s["wacc_mature"] - s["wacc"]) * (t - 5) / 5
        df_cum /= 1 + w / 100
        pv = fcff * df_cum
        pv_sum += pv
        rows.append({"year": t, "growth": g, "revenue": new_rev, "margin": m, "ebit": ebit, "tax_rate": tax,
                     "nopat": nopat, "reinvestment": reinv, "fcff": fcff, "cost_of_capital": w,
                     "discount_factor": df_cum, "pv": pv})
        rev = new_rev
    roic_t = s["roic_terminal"] if s.get("roic_terminal") else s["wacc_mature"]
    rev11 = rev * (1 + g_t / 100)
    nopat11 = rev11 * s["margin_target"] / 100 * (1 - tax_m / 100)
    reinvest_rate = g_t / roic_t if roic_t > 0 else 0
    fcff11 = nopat11 * (1 - reinvest_rate)
    tv = fcff11 / ((s["wacc_mature"] - g_t) / 100)
    pv_tv = tv * df_cum
    ops = pv_sum + pv_tv
    equity = ops - s["debt"] + s["cash"]
    per_share = equity / s["shares"] if s["shares"] > 0 else np.nan
    return {"table": pd.DataFrame(rows), "pv_years": pv_sum, "terminal_value": tv, "pv_terminal": pv_tv,
            "operations": ops, "equity": equity, "value_per_share": per_share, "terminal_growth_used": g_t,
            "terminal_roic": roic_t, "terminal_share": pv_tv / ops if ops else np.nan}


def excess_return_value(s: dict) -> dict:
    """Banks and insurers: book value plus the present value of returns above the cost of equity."""
    bv, roe0, ke = s["book_equity"], s["roe"], s["cost_of_equity"]
    if any(pd.isna(x) for x in (bv, roe0)) or bv <= 0:
        return {"value_per_share": np.nan, "table": pd.DataFrame()}
    keep = 1 - s["payout"] / 100
    rows, total, b = [], 0.0, bv
    for t in range(1, 11):
        roe = roe0 + (ke - roe0) * t / 10           # fades to the cost of equity by year 10
        excess = (roe - ke) / 100 * b
        pv = excess / (1 + ke / 100) ** t
        total += pv
        rows.append({"year": t, "roe": roe, "book_value": b, "excess_return": excess, "pv": pv})
        b += roe / 100 * b * keep
    equity = bv + total
    return {"table": pd.DataFrame(rows), "pv_excess": total, "book_equity": bv, "equity": equity,
            "value_per_share": equity / s["shares"], "terminal_share": 0.0}


def value(s: dict) -> dict:
    return excess_return_value(s) if s["kind"] in FIN else fcff_value(s)


def simulate(s: dict, n: int = config.SIMULATIONS, seed: int = 7) -> np.ndarray:
    """Values per share from n draws of the uncertain story inputs."""
    rng = np.random.default_rng(seed)
    out = np.empty(n)
    for i in range(n):
        x = dict(s)
        if s["kind"] in FIN:
            x["roe"] = s["roe"] + rng.normal(0, max(2.0, abs(s["roe"]) * 0.2))
            x["cost_of_equity"] = s["cost_of_equity"] + rng.normal(0, 0.75)
        else:
            x["growth"] = s["growth"] + rng.normal(0, max(2.0, abs(s["growth"]) * 0.4))
            x["margin_target"] = s["margin_target"] + rng.normal(0, max(1.5, abs(s["margin_target"]) * 0.2))
            x["sales_to_capital"] = s["sales_to_capital"] * math.exp(rng.normal(0, 0.25))
            x["wacc"] = max(s["wacc"] + rng.normal(0, 0.75), s["rf"] + 1)
        out[i] = value(x)["value_per_share"]
    return out[np.isfinite(out)]


def verdict(price: float, values: np.ndarray, base: float) -> dict:
    if np.isfinite(base) and base <= 0:
        out = {"label": "Equity worth nothing on this story", "tone": "orange", "pct_above": 0.0,
               "p10": np.nan, "p25": np.nan, "p50": np.nan, "p75": np.nan, "p90": np.nan}
        if len(values) >= 50:      # the range still shows how far the story is from the price
            out.update(dict(zip(("p10", "p25", "p50", "p75", "p90"), np.percentile(values, [10, 25, 50, 75, 90]))))
            out["pct_above"] = float((values > price).mean() * 100)
        return out
    if len(values) < 50 or not np.isfinite(base):
        return {"label": "Not valued", "tone": "gray", "pct_above": np.nan, "p10": np.nan, "p25": np.nan,
                "p50": np.nan, "p75": np.nan, "p90": np.nan}
    p10, p25, p50, p75, p90 = np.percentile(values, [10, 25, 50, 75, 90])
    above = float((values > price).mean() * 100)      # share of outcomes worth more than the price
    if price <= p25:
        label, tone = "Undervalued: buy", "blue"
    elif price <= p50:
        label, tone = "Modestly undervalued: lean buy", "blue"
    elif price <= p75:
        label, tone = "Fairly valued: no edge", "gray"
    else:
        label, tone = "Overvalued: pass", "orange"
    return {"label": label, "tone": tone, "pct_above": above, "p10": p10, "p25": p25, "p50": p50,
            "p75": p75, "p90": p90}


def money(v: float) -> str:
    if v is None or not np.isfinite(v):
        return "n/a"
    return f"-${-v:,.2f}" if v < 0 else f"${v:,.2f}"


def rationale(s: dict, val: dict, v: dict) -> list[str]:
    """His reasoning, in plain language, for this company."""
    lines = []
    if s["kind"] in FIN:
        lines.append(f"**The story.** A {s['industry'].lower()} business earning a {s['roe']:.1f}% return on equity "
                     f"against a {s['cost_of_equity']:.1f}% cost of equity (Treasury {s['rf']:.2f}% + beta "
                     f"{s['beta_levered']:.2f} x his implied risk premium of {s['erp']:.2f}%). Debt is a bank's or "
                     "insurer's raw material, so he values the equity directly: book value plus the present value "
                     "of returns above the cost of equity, which fade away by year 10 as competition catches up.")
        lines.append(f"**The value.** Book value of {money(s['book_equity'] / s['shares'])} a share plus "
                     f"{money(val['pv_excess'] / s['shares'])} of excess returns gives {money(val['value_per_share'])}.")
    else:
        mt, mn, im = s["margin_target"], s["margin_now"], s["pretax_margin"]
        lines.append(f"**The story.** Revenue grows {s['growth']:.1f}% a year for five years (its pace over the last "
                     f"five), slowing to {val['terminal_growth_used']:.2f}% (the risk-free rate) by year 10. The "
                     f"operating margin goes from {mn:.1f}% to {mt:.1f}% (its five-year median; his "
                     f"\"{s['industry']}\" industry averages {im:.1f}%). Growth is not free: each $1 of new revenue "
                     f"needs ${1 / s['sales_to_capital']:.2f} of new capital (sales-to-capital of "
                     f"{s['sales_to_capital']:.2f}, {s['sales_to_capital_source']}).")
        lines.append(f"**The risk.** Cost of capital {s['wacc']:.2f}%: cost of equity {s['cost_of_equity']:.2f}% "
                     f"(Treasury {s['rf']:.2f}% + beta {s['beta_levered']:.2f} x implied risk premium "
                     f"{s['erp']:.2f}% as of {s['erp_date']}), cost of debt {s['cost_of_debt']:.2f}% (a synthetic "
                     f"{s['rating']} rating from its interest coverage), {100 * s['debt_weight']:.0f}% debt. It "
                     f"drifts to {s['wacc_mature']:.2f}%, a mature company's, by year 10.")
        lines.append(f"**The end game.** After year 10 the company earns its cost of capital on new investment, so "
                     f"growth adds no value from then on. The terminal value is {100 * val['terminal_share']:.0f}% "
                     "of the value of operations, which is why the story's first ten years matter so much.")
        lines.append(f"**The value.** Operations {money(val['operations'] / s['shares'])} a share, minus debt, plus "
                     f"cash: {money(val['value_per_share'])} a share.")
        roic = s.get("roic_company")
        if s.get("roic_terminal") is None and roic is not None and np.isfinite(roic) and roic > s["wacc_mature"]:
            moat = fcff_value({**s, "roic_terminal": roic})["value_per_share"]
            lines.append(f"**If the moat lasts.** The company earns {roic:.0f}% on its capital today. Letting it keep "
                         f"that return on new investment forever (the Buffett view of a durable moat) raises the value "
                         f"to {money(moat)} a share. Damodaran's default assumes competition eventually brings returns "
                         "down to the cost of capital; how long an edge lasts is the heart of the disagreement.")
        if np.isfinite(val["value_per_share"]) and val["value_per_share"] <= 0:
            lines.append("**Why below zero.** On this story the business's cash flows are worth less than its debt, "
                         "so nothing is left for shareholders. Damodaran would ask what has to change (higher "
                         "margins, less debt, a turnaround) before the shares are worth their price; try those in "
                         "the inputs above. For a company with a lending arm (such as Ford Credit), he values the "
                         "finance business separately, which this simple model does not.")
    if v["label"] != "Not valued":
        varied = ("return on equity and the cost of equity" if s["kind"] in FIN
                  else "growth, margins, reinvestment, and risk")
        lines.append(f"**The decision.** In {config.SIMULATIONS:,} simulations that vary {varied}, values run from {money(v['p10'])} (10th percentile) to "
                     f"{money(v['p90'])} (90th), with a median of {money(v['p50'])}. At {money(s['price'])}, "
                     f"{v['pct_above']:.0f}% of the outcomes are worth more than the price: **{v['label'].lower()}**.")
    return lines


def assess(ticker: str, d: pd.DataFrame, kind: str, price: float, treasury: float | None) -> dict:
    """Summary used by the daily pipeline and the search: value, verdict, key inputs."""
    try:
        ctx = context(treasury)
        s = story(ticker, d, kind, price, ctx)
        val = value(s)
        base = val["value_per_share"]
        sims = simulate(s, n=400) if np.isfinite(base) else np.array([])
        v = verdict(price, sims, base)
    except Exception as err:                         # never let this block the Buffett analysis
        return {"dam_value": np.nan, "dam_verdict": "Not valued", "dam_tone": "gray", "dam_note": str(err)}
    return {"dam_value": base, "dam_verdict": v["label"], "dam_tone": v["tone"], "dam_pct_above": v["pct_above"],
            "dam_p10": v["p10"], "dam_p90": v["p90"], "dam_industry": s["industry"],
            "dam_cost_of_capital": s.get("wacc", s.get("cost_of_equity")), "dam_erp": s["erp"],
            "dam_upside_pct": 100 * (base / price - 1) if np.isfinite(base) and price > 0 else np.nan}
