"""Buffett tests, valuation, and the verdict for every company on the watchlist.

Reads annual.csv, the latest prices, and today's Buffett Indicator reading, and writes
    checks.csv      one row per company per test: the rule, the value, pass or fail
    valuation.csv   one row per company: intrinsic value, buy-below price, the verdict

The verdict is a rule-based reading of Buffett's criteria, not a recommendation to buy
or sell. Every threshold lives in config.py and is listed in the dashboard's
"How we decide" tab.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd

import config
from pipeline_utils import read_csv_or_none, write_csv_if_changed

GROUPS = ["Moat", "Financial strength", "Management"]


@dataclass
class Check:
    ticker: str
    group: str
    key: str
    name: str
    rule: str
    value: str
    passed: bool | None      # None = not applicable or not enough data
    note: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _years_meeting(s: pd.Series, test, min_years: int = 5) -> tuple[int, int] | None:
    s = s.dropna()
    if len(s) < min_years:
        return None
    return int(test(s).sum()), len(s)


def _consistent(hit: tuple[int, int] | None) -> bool | None:
    return None if hit is None else hit[0] >= math.ceil(config.CONSISTENCY_SHARE * hit[1])


def _latest(s: pd.Series):
    s = s.dropna()
    return None if s.empty else float(s.iloc[-1])


def cagr(first: float, last: float, years: float) -> float | None:
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return 100 * ((last / first) ** (1 / years) - 1)


def smoothed_growth(s: pd.Series) -> float | None:
    """Growth between the average of the first three and last three years (less noisy than
    comparing two single years)."""
    s = s.dropna()
    if len(s) < 6:
        return None
    return cagr(s.iloc[:3].mean(), s.iloc[-3:].mean(), len(s) - 3)


def money(v: float | None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "n/a"
    a = abs(v)
    sign = "-" if v < 0 else ""
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if a >= div:
            return f"{sign}${a / div:,.1f}{suf}"
    return f"{sign}${a:,.2f}"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def checks_for(ticker: str, d: pd.DataFrame, kind: str) -> list[Check]:
    """d: the company's annual rows, oldest first (up to 11 fiscal years)."""
    out: list[Check] = []
    add = lambda *a, **k: out.append(Check(ticker, *a, **k))
    last10 = d.tail(10)
    fin = kind in ("bank", "insurer")

    # --- Moat ---------------------------------------------------------------
    roe_min = config.FIN_ROE_MIN if fin else config.ROE_MIN
    hit = _years_meeting(last10["roe"], lambda s: s >= roe_min)
    neg = bool(d["negative_equity"].tail(3).any())
    if hit is None and neg:
        add("Moat", "roe", "Return on equity", f"{roe_min:.0f}% or more in 8 of 10 years", "Negative equity",
            None, "Buybacks have pushed shareholders' equity below zero, so return on equity "
                  "is not meaningful. Return on invested capital is used instead.")
    else:
        add("Moat", "roe", "Return on equity", f"{roe_min:.0f}% or more in 8 of 10 years",
            f"{hit[0]} of {hit[1]} years (latest {_latest(last10['roe']):.0f}%)" if hit else "Not enough data",
            _consistent(hit))
    if fin:
        if kind == "bank":
            med = last10["roa"].median()
            add("Moat", "roa", "Return on assets", f"{config.BANK_ROA_MIN:.0f}% or more (10-year median)",
                f"{med:.2f}%" if pd.notna(med) else "n/a", None if pd.isna(med) else med >= config.BANK_ROA_MIN)
    else:
        hit = _years_meeting(last10["roic"], lambda s: s >= config.ROIC_MIN)
        add("Moat", "roic", "Return on invested capital", f"{config.ROIC_MIN:.0f}% or more in 8 of 10 years",
            f"{hit[0]} of {hit[1]} years (latest {_latest(last10['roic']):.0f}%)" if hit else "Not enough data",
            _consistent(hit))
        gm = last10["gross_margin"].dropna()
        add("Moat", "gross_margin", "Gross margin", f"{config.GROSS_MARGIN_MIN:.0f}% or more (10-year median)",
            f"{gm.median():.0f}%" if len(gm) >= 5 else "Not reported",
            gm.median() >= config.GROSS_MARGIN_MIN if len(gm) >= 5 else None,
            "" if len(gm) >= 5 else "The company does not report a cost of revenue line.")
        nm = last10["net_margin"].dropna()
        add("Moat", "net_margin", "Net profit margin", f"{config.NET_MARGIN_MIN:.0f}% or more (10-year median)",
            f"{nm.median():.0f}%" if len(nm) >= 5 else "n/a",
            nm.median() >= config.NET_MARGIN_MIN if len(nm) >= 5 else None,
            "20% or more is excellent." if len(nm) >= 5 and nm.median() >= 20 else "")
        cx = last10["capex_to_ni"].dropna()
        add("Moat", "capex", "Capital spending / net income", f"{config.CAPEX_TO_NI_MAX:.0f}% or less (10-year median)",
            f"{cx.median():.0f}%" if len(cx) >= 5 else "n/a",
            cx.median() <= config.CAPEX_TO_NI_MAX if len(cx) >= 5 else None)
    eps = d["eps"].dropna().tail(11)
    if len(eps) >= 6:
        downs = int((eps.diff().dropna() < 0).sum())
        grew = eps.iloc[-1] > eps.iloc[0]
        add("Moat", "eps", "Earnings consistency",
            f"Earnings per share higher than 10 years ago, down in no more than {config.EPS_DOWN_YEARS_MAX} years",
            f"{'Up' if grew else 'Down'} over {len(eps) - 1} years; fell in {downs}",
            bool(grew and downs <= config.EPS_DOWN_YEARS_MAX))
    else:
        add("Moat", "eps", "Earnings consistency", "Rising earnings per share", "Not enough data", None)

    # --- Financial strength -------------------------------------------------
    if fin:
        bv = d["bvps"].dropna()
        g = cagr(bv.iloc[0], bv.iloc[-1], len(bv) - 1) if len(bv) >= 6 else None
        add("Financial strength", "book_growth", "Book value per share growth",
            f"{config.BOOK_GROWTH_MIN:.0f}% a year or more", f"{g:.1f}% a year" if g is not None else "n/a",
            None if g is None else g >= config.BOOK_GROWTH_MIN,
            "For banks and insurers, debt and margin tests do not apply: borrowing is their raw material.")
    else:
        latest_row = d.iloc[-1]
        ni = latest_row["net_income"]
        dy = latest_row["debt_years"]
        if pd.notna(ni) and ni <= 0:
            add("Financial strength", "debt_years", "Years of earnings to repay debt",
                f"{config.DEBT_YEARS_MAX:.0f} years or fewer", "Loss in the latest year", False)
        else:
            add("Financial strength", "debt_years", "Years of earnings to repay debt",
                f"{config.DEBT_YEARS_MAX:.0f} years or fewer", f"{dy:.1f} years" if pd.notna(dy) else "n/a",
                None if pd.isna(dy) else dy <= config.DEBT_YEARS_MAX)
        de = latest_row["debt_to_equity"]
        if bool(latest_row["negative_equity"]):
            add("Financial strength", "debt_to_equity", "Debt / equity", f"{config.DEBT_TO_EQUITY_MAX} or less",
                "Negative equity", False, "Liabilities exceed assets on the balance sheet, usually after large buybacks funded with debt.")
        else:
            add("Financial strength", "debt_to_equity", "Debt / equity", f"{config.DEBT_TO_EQUITY_MAX} or less",
                f"{de:.2f}" if pd.notna(de) else "n/a", None if pd.isna(de) else de <= config.DEBT_TO_EQUITY_MAX)
        ic = latest_row["interest_cover"]
        if pd.isna(ic) and pd.notna(dy) and dy < 1:
            add("Financial strength", "interest_cover", "Interest coverage",
                f"Operating income {config.INTEREST_COVER_MIN:.0f}x interest or more", "Little debt", True,
                "Interest expense is not reported separately and debt is under one year of earnings.")
        else:
            add("Financial strength", "interest_cover", "Interest coverage",
                f"Operating income {config.INTEREST_COVER_MIN:.0f}x interest or more",
                f"{ic:.1f}x" if pd.notna(ic) else "Not reported",
                None if pd.isna(ic) else ic >= config.INTEREST_COVER_MIN)
        cr = latest_row["current_ratio"]
        add("Financial strength", "current_ratio", "Current ratio", f"{config.CURRENT_RATIO_MIN:.1f} or more",
            f"{cr:.2f}" if pd.notna(cr) else "n/a", None if pd.isna(cr) else cr >= config.CURRENT_RATIO_MIN)

    # --- Management -----------------------------------------------------------
    sh = d["shares"].dropna()
    if bool(d["shares_estimated"].any()) or len(sh) < 6:
        add("Management", "shares", "Share count", "Flat or falling over 10 years", "Not reported", None,
            "The company reports share counts only by share class.")
    else:
        chg = 100 * (sh.iloc[-1] / sh.iloc[0] - 1)
        add("Management", "shares", "Share count", "Flat or falling over 10 years",
            f"{chg:+.0f}% over {len(sh) - 1} years", chg <= config.SHARE_GROWTH_MAX,
            "Falling means buybacks; rising means owners are being diluted.")
    last6 = d.tail(6)
    retained = (last6["net_income"] - last6["dividends_paid"].fillna(0)).iloc[1:].sum()
    mc = last6["market_cap"]
    if len(last6) == 6 and pd.notna(mc.iloc[0]) and pd.notna(mc.iloc[-1]) and retained > 0:
        gain = mc.iloc[-1] - mc.iloc[0]
        add("Management", "dollar_test", "The $1 test (5 years)",
            "Each $1 kept in the business added at least $1 of market value",
            f"${gain / retained:.2f} of market value per $1 retained", gain >= retained,
            f"Kept {money(retained)}, market value changed {money(gain)}.")
    else:
        add("Management", "dollar_test", "The $1 test (5 years)", "Each $1 retained adds $1 of market value",
            "n/a", None, "Needs five years of prices and earnings kept in the business.")
    re_eps = last6["retained_eps"].iloc[1:].sum() if len(last6) == 6 else np.nan
    if len(last6) == 6 and pd.notna(re_eps) and re_eps > 0 and last6["eps"].notna().iloc[[0, -1]].all():
        ret = 100 * (last6["eps"].iloc[-1] - last6["eps"].iloc[0]) / re_eps
        add("Management", "retained_return", "Return on retained earnings",
            f"{config.RETAINED_RETURN_MIN:.0f}% or more over 5 years", f"{ret:.0f}%",
            ret >= config.RETAINED_RETURN_MIN, "Growth in earnings per share per dollar of earnings kept.")
    else:
        add("Management", "retained_return", "Return on retained earnings", "12% or more", "n/a", None)
    return out


def quality(checks: list[Check], min_tests: int | None = None) -> tuple[int, int, str]:
    applicable = [c for c in checks if c.passed is not None]
    passed = sum(c.passed for c in applicable)
    if len(applicable) < (min_tests or config.MIN_TESTS):
        return passed, len(applicable), "Not enough data"
    pct = 100 * passed / len(applicable)
    grade = "Strong" if pct >= config.QUALITY_STRONG else "Mixed" if pct >= config.QUALITY_MIXED else "Weak"
    return passed, len(applicable), grade


# ---------------------------------------------------------------------------
# Valuation
# ---------------------------------------------------------------------------
def dcf_per_share(base: float, growth: float, discount: float = config.DISCOUNT_RATE,
                  terminal: float = config.TERMINAL_GROWTH, years: int = 10) -> float:
    """Present value of owner earnings per share: `growth` for five years, fading in a
    straight line to `terminal` by year 10, then growing at `terminal` forever."""
    r, gt = discount / 100, terminal / 100
    value, oe = 0.0, base
    for t in range(1, years + 1):
        g = growth if t <= 5 else growth + (terminal - growth) * (t - 5) / 5
        oe *= 1 + g / 100
        value += oe / (1 + r) ** t
    if r <= gt:
        return float("nan")
    return value + oe * (1 + gt) / (r - gt) / (1 + r) ** years


def justified_pb(roe: float, discount: float = config.DISCOUNT_RATE, growth: float = config.TERMINAL_GROWTH) -> float:
    """Price-to-book a company earning `roe` deserves: (ROE - g) / (r - g)."""
    return (roe - growth) / (discount - growth)


def scenario_growth(g: float) -> dict[str, float]:
    spread = max(abs(g) * 0.5, 2.0)
    return {"Bear": max(g - spread, config.GROWTH_FLOOR - 5), "Base": g,
            "Bull": min(g + spread, config.GROWTH_CAP * 1.25)}


def value_company(d: pd.DataFrame, kind: str, price: float, mos: float, treasury: float | None,
                  discount: float = config.DISCOUNT_RATE, growth: float | None = None,
                  terminal: float = config.TERMINAL_GROWTH, capex_mode: str | None = None,
                  recent: dict | None = None) -> dict:
    """All valuation figures for one company. growth=None uses the historical estimate.
    recent: trailing-twelve-month EPS and the latest book value (process.recent_figures); the
    price ratios use them, the 10-K's figures otherwise."""
    fin = kind in ("bank", "insurer")
    last = d.iloc[-1]
    out: dict = {"price": price, "mos": mos, "discount_rate": discount, "terminal_growth": terminal}
    roe5 = d["roe"].tail(5).dropna()
    out["roe5"] = float(roe5.mean()) if len(roe5) else np.nan
    pay5 = d["payout"].tail(5).dropna()
    out["payout5"] = float(pay5.clip(0, 100).mean()) if len(pay5) else 0.0
    eps, bvps = last["eps"], last["bvps"]
    out["eps"], out["bvps"] = eps, bvps
    # Price ratios use the latest twelve months and balance sheet (10-Q), like quote services do.
    recent = recent or {}
    eps_now = recent.get("ttm_eps", np.nan)
    eps_now = eps_now if pd.notna(eps_now) else eps
    bv_now = recent.get("bvps_now", np.nan)
    bv_now = bv_now if pd.notna(bv_now) else bvps
    out["eps_now"], out["bvps_now"] = eps_now, bv_now
    out["eps_basis"] = (f"trailing 12 months to {recent['ttm_end']}" if pd.notna(recent.get("ttm_eps", np.nan))
                        and recent.get("ttm_basis") == "trailing 12 months" else
                        f"fiscal {int(last['fiscal_year'])}")
    out["book_basis"] = (f"balance sheet of {recent['book_end']}" if pd.notna(recent.get("bvps_now", np.nan))
                         else f"fiscal {int(last['fiscal_year'])}")
    out["pe_now"] = price / eps_now if pd.notna(eps_now) and eps_now > 0 else np.nan
    out["pb_now"] = price / bv_now if pd.notna(bv_now) and bv_now > 0 else np.nan
    out["earnings_yield"] = 100 * eps_now / price if pd.notna(eps_now) and price > 0 else np.nan
    out["treasury_10y"] = treasury
    out["graham_number"] = (math.sqrt(config.GRAHAM_MULTIPLE * eps_now * bv_now)
                            if pd.notna(eps_now) and pd.notna(bv_now) and eps_now > 0 and bv_now > 0 else np.nan)
    out["justified_pb"] = justified_pb(out["roe5"], discount) if pd.notna(out["roe5"]) else np.nan

    # Equity-bond method (Buffettology): grow book value at ROE x share retained, earn ROE on
    # it in year 10, price that at the company's own median P/E (capped), add the dividends.
    pe_hist = d["pe"].dropna().tail(10)
    out["pe_median"] = float(pe_hist.median()) if len(pe_hist) else np.nan
    if pd.notna(bvps) and bvps > 0 and pd.notna(out["roe5"]) and out["roe5"] > 0 and price > 0:
        roe = min(out["roe5"], 30.0) / 100
        keep = 1 - out["payout5"] / 100
        bv, divs = bvps, 0.0
        for _ in range(10):
            earned = bv * roe
            divs += earned * (1 - keep)
            bv += earned * keep
        pe10 = min(out["pe_median"] if pd.notna(out["pe_median"]) else 15.0, config.PE_CAP)
        out["equity_bond_price10"] = bv * roe * pe10
        out["equity_bond_return"] = 100 * (((out["equity_bond_price10"] + divs) / price) ** 0.1 - 1)
    else:
        out["equity_bond_price10"] = out["equity_bond_return"] = np.nan

    if fin:
        # Banks and insurers: book value is close to what the business is worth, so value
        # them at the price-to-book their return on equity justifies.
        out["method"] = "Justified price-to-book"
        if pd.notna(out["roe5"]) and pd.notna(bvps) and bvps > 0 and out["roe5"] > terminal:
            for name, delta in (("Bear", -2.0), ("Base", 0.0), ("Bull", 2.0)):
                out[f"iv_{name.lower()}"] = max(justified_pb(out["roe5"] + delta, discount, terminal), 0) * bvps
        out["growth_hist"] = out["growth_used"] = np.nan
        out["base_oe_ps"] = np.nan
    else:
        out["method"] = "Owner earnings (discounted)"
        import process
        maint = process.maintenance_capex(d["capex"], d["dep_amort"], capex_mode)
        oe = (d["net_income"] + d["dep_amort"].fillna(0) - maint) / d["shares"]
        base = oe.tail(3).dropna().mean() if oe.tail(3).notna().any() else np.nan
        out["base_oe_ps"] = base
        g_oe, g_eps = smoothed_growth(oe), smoothed_growth(d["eps"])
        options = [g for g in (g_oe, g_eps) if g is not None]
        g_hist = min(options) if options else 0.0
        out["growth_hist"] = g_hist
        g = float(np.clip(g_hist if growth is None else growth, config.GROWTH_FLOOR, config.GROWTH_CAP)) \
            if growth is None else growth
        out["growth_used"] = g
        if pd.notna(base) and base > 0:
            for name, gg in scenario_growth(g).items():
                out[f"iv_{name.lower()}"] = dcf_per_share(base, gg, discount, terminal)
    iv = out.get("iv_base", np.nan)
    out["iv_base"] = iv
    out.setdefault("iv_bear", np.nan)
    out.setdefault("iv_bull", np.nan)
    out["buy_below"] = iv * (1 - mos / 100) if pd.notna(iv) else np.nan
    out["upside_pct"] = 100 * (iv / price - 1) if pd.notna(iv) and price > 0 else np.nan
    if pd.isna(iv) or iv <= 0:
        out["valuation_grade"] = "Not valued"
    elif price <= out["buy_below"]:
        out["valuation_grade"] = "Below buy-below price"
    elif price <= iv:
        out["valuation_grade"] = "Fair price"
    else:
        out["valuation_grade"] = "Expensive"
    return out


VERDICTS = {
    ("Strong", "Below buy-below price"): ("Wonderful company at a good price", "blue"),
    ("Strong", "Fair price"): ("Wonderful company at a fair price", "blue"),
    ("Strong", "Expensive"): ("Wonderful company, wait for a better price", "gray"),
    ("Mixed", "Below buy-below price"): ("Cheap, but is the moat real?", "gray"),
    ("Mixed", "Fair price"): ("No clear edge", "gray"),
    ("Mixed", "Expensive"): ("Pass: mixed quality, full price", "orange"),
    ("Weak", "Below buy-below price"): ("Value trap risk", "orange"),
    ("Weak", "Fair price"): ("Pass: fails most tests", "orange"),
    ("Weak", "Expensive"): ("Pass: fails most tests", "orange"),
}


def verdict(grade: str, vgrade: str) -> tuple[str, str]:
    if grade == "Not enough data":
        return "Not enough data", "gray"
    if vgrade == "Not valued":
        return {"Strong": ("Strong business, no reliable value", "gray"),
                "Mixed": ("Mixed business, no reliable value", "gray")}.get(grade, ("Pass: fails most tests", "orange"))
    return VERDICTS[(grade, vgrade)]


def headline(name: str, passed: int, total: int, grade: str, v: dict, market_band: str) -> str:
    q = f"{name} passes {passed} of {total} Buffett tests ({grade.lower()} business)."
    if v["valuation_grade"] == "Not valued":
        return q + " Its earnings do not support a reliable intrinsic value estimate."
    rel = v["upside_pct"]
    where = f"{abs(rel):.0f}% {'below' if rel > 0 else 'above'}"
    return (f"{q} At ${v['price']:,.2f} it trades {where} our base-case intrinsic value of "
            f"${v['iv_base']:,.2f}. With the market {market_band.lower()}, we ask for a {v['mos']:.0f}% "
            f"margin of safety, so the buy-below price is ${v['buy_below']:,.2f}.")


# ---------------------------------------------------------------------------
def market_terms(market_now: pd.DataFrame | None) -> tuple[float, str, float | None]:
    """Margin of safety, market band, and 10-year Treasury yield from today's market reading."""
    if market_now is None or market_now.empty:
        return 25.0, "Fair value", None
    m = market_now.iloc[0]
    return float(m["margin_of_safety"]), m["band"], float(m["treasury_10y"])


def assess(ticker: str, name: str, kind: str, sector: str, d: pd.DataFrame, price: float, price_date: str,
           market_now: pd.DataFrame | None, recent: dict | None = None) -> tuple[list[Check], dict]:
    """Tests, valuation, and verdict for one company (d: its annual rows, oldest first)."""
    mos, band, treasury = market_terms(market_now)
    checks = checks_for(ticker, d, kind)
    fin = kind in ("bank", "insurer")
    passed, total, grade = quality(checks, config.FIN_MIN_TESTS if fin else config.MIN_TESTS)
    v = value_company(d, kind, price, mos, treasury, recent=recent)
    text, tone = verdict(grade, v["valuation_grade"])
    import damodaran                       # a second, independent valuation of the same stock
    dam = damodaran.assess(ticker, d, kind, price, treasury)
    import graham                          # and Benjamin Graham's tests and value
    _, gr = graham.assess(d, kind, price, recent, market_now)
    rec = {f"recent_{k}": val for k, val in (recent or {}).items()}
    notes = []
    if bool(d["shares_estimated"].any()):
        notes.append("Share count estimated from Nasdaq's market value: the company reports shares only by class.")
    row = {"ticker": ticker, "name": name, "financial_type": kind, "sector": sector,
           "price_date": price_date, "latest_fy": int(d["fiscal_year"].iloc[-1]),
           "quality_passed": passed, "quality_total": total,
           "quality_pct": round(100 * passed / total, 1) if total else np.nan,
           "quality_grade": grade, **v, "verdict": text, "verdict_tone": tone,
           "market_band": band, "headline": headline(name, passed, total, grade, v, band),
           "notes": " ".join(notes), **dam, **gr, **rec}
    return checks, row


def recent_of(row) -> dict | None:
    """A recent.csv row (or valuation row's recent_ columns) as the dict value_company expects."""
    if row is None:
        return None
    r = dict(row)
    if any(k.startswith("recent_") for k in r):
        r = {k[len("recent_"):]: val for k, val in r.items() if k.startswith("recent_")}
    for k in ("ttm_end", "ttm_basis", "book_end"):
        r[k] = "" if r.get(k) is None or (isinstance(r.get(k), float) and np.isnan(r[k])) else str(r[k])
    return r


def run(annual: pd.DataFrame, companies: pd.DataFrame, latest: pd.DataFrame, market_now: pd.DataFrame | None,
        recent: pd.DataFrame | None = None):
    info = companies.set_index("ticker")
    rec = {} if recent is None or recent.empty else {r["ticker"]: r for r in recent.to_dict("records")}
    prices = latest.set_index("ticker")
    all_checks, rows = [], []
    for ticker in config.WATCHLIST:
        d = annual[annual["ticker"] == ticker].sort_values("fy_end").reset_index(drop=True)
        if d.empty or ticker not in prices.index:
            continue
        kind = info.loc[ticker, "financial_type"] if ticker in info.index else "operating"
        sector = info.loc[ticker, "sic_description"] if ticker in info.index else ""
        as_of = prices.loc[ticker, "as_of"] if "as_of" in prices.columns and pd.notna(prices.loc[ticker, "as_of"]) \
            else prices.loc[ticker, "date"]
        checks, row = assess(ticker, config.WATCHLIST[ticker], kind, sector, d,
                             float(prices.loc[ticker, "close"]), str(as_of), market_now, recent_of(rec.get(ticker)))
        all_checks += checks
        rows.append(row)
    checks_df = pd.DataFrame([c.__dict__ for c in all_checks])
    val = pd.DataFrame(rows)
    return checks_df, val


def main() -> int:
    annual = read_csv_or_none(config.ANNUAL_FILE)
    companies = read_csv_or_none(config.COMPANIES_FILE)
    latest = read_csv_or_none(config.LATEST_PRICE_FILE)
    if annual is None or companies is None or latest is None:
        print("Run the collectors and process.py first.")
        return 1
    checks, val = run(annual, companies, latest, read_csv_or_none(config.MARKET_NOW_FILE),
                      read_csv_or_none(config.RECENT_FILE, keep_default_na=True))
    write_csv_if_changed(checks, config.CHECKS_FILE)
    write_csv_if_changed(val.round(4), config.VALUATION_FILE)
    counts = val["verdict"].value_counts().to_dict()
    print(f"valuation.csv: {len(val)} companies; verdicts: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
