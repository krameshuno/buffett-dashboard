"""Streamlit dashboard: Buffett-style stock analysis.

Reads the CSV files in data/processed (refreshed by GitHub Actions every weekday) and
shows, for each company on the watchlist, whether it passes Buffett's tests for a good
business, what it is worth, and whether today's price leaves a margin of safety, in the
context of the whole market's valuation (the Buffett Indicator).

Run locally:  streamlit run app.py
"""

from __future__ import annotations

import hashlib
import importlib
import json

import numpy as np
import pandas as pd
import streamlit as st

import berkshire
import buffett
import config
import graham
import damodaran
import d3charts as d3
import collect_prices
import live
import os
import process
import sec

# Streamlit Cloud reruns app.py after each push but can keep older copies of the project's
# own modules in memory; reloading them keeps rules and charts in step with app.py.
# (Not when build_site.py or the in-browser live search runs it: those set up the modules themselves.)
for _module in ((d3,) if os.environ.get("BUILDING_STATIC_SITE") else
                (config, d3, sec, process, damodaran, graham, berkshire, buffett, collect_prices, live)):
    importlib.reload(_module)
# The SEC asks for a contact on every request; on Streamlit Cloud it comes from the app's secrets.
SECRETS_ERROR = None
try:
    config.SEC_USER_AGENT = st.secrets.get("SEC_USER_AGENT", "") or config.SEC_USER_AGENT
    if st.secrets.get("PUBLIC_API_SECRET_KEY"):                    # live prices for any company
        os.environ.setdefault("PUBLIC_API_SECRET_KEY", st.secrets["PUBLIC_API_SECRET_KEY"])
except Exception as _err:                    # usually a typo in the app's Secrets (TOML) box
    SECRETS_ERROR = type(_err).__name__
config.SEC_USER_AGENT = config.SEC_USER_AGENT or os.environ.get("SEC_USER_AGENT", "")
from d3charts import BLUE, GOLD, MAGENTA, ORANGE, PURPLE  # noqa: E402

st.set_page_config(page_title="Buffett Stock Dashboard", layout="wide")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@st.cache_data
def _read(path: str, mtime: float) -> pd.DataFrame:
    return pd.read_csv(path)


def load(path) -> pd.DataFrame | None:
    return _read(str(path), path.stat().st_mtime).copy() if path.exists() else None


annual = load(config.ANNUAL_FILE)
checks = load(config.CHECKS_FILE)
valuation = load(config.VALUATION_FILE)
market = load(config.MARKET_FILE)
market_now = load(config.MARKET_NOW_FILE)
weekly = load(config.PRICES_RAW_FILE)
companies = load(config.COMPANIES_FILE)
listing = load(config.SEC_TICKERS_FILE)
bh = load(config.BERKSHIRE_HOLDINGS_FILE)
bch = load(config.BERKSHIRE_CHANGES_FILE)
bcur = load(config.BERKSHIRE_CURRENT_FILE)
meta = json.loads(config.METADATA_FILE.read_text()) if config.METADATA_FILE.exists() else {}

st.title("Buffett Stock Dashboard")
if not os.environ.get("BUILDING_STATIC_SITE"):
    @st.cache_data(ttl=300, show_spinner=False)
    def _last_update():
        """Time of the last successful data update (GitHub Actions), cached five minutes."""
        import requests
        try:
            r = requests.get("https://api.github.com/repos/krameshuno/buffett-dashboard/actions/workflows/update_data.yml/runs"
                             "?per_page=1&status=success", timeout=8)
            return r.json()["workflow_runs"][0]["updated_at"]
        except Exception:
            return None
    _lu = _last_update()
    if _lu:
        _t = pd.Timestamp(_lu).tz_convert("America/New_York")
        _now = pd.Timestamp.now(tz="America/New_York")
        _allow = 2
        _ok = (_now - _t) < pd.Timedelta(hours=_allow)
        _nx = _now.floor('min').replace(minute=50) + (pd.Timedelta(hours=1) if _now.minute >= 50 else pd.Timedelta(0))
        _next = _nx.strftime('%-I:%M %p')
        st.markdown(f'<p style="margin:-8px 0 8px;color:#A8A8A8;font-size:0.85rem">'
                    f'<span style="color:{"#24a148" if _ok else "#6f6f6f"};margin-right:6px">●</span>'
                    f'Prices and data last checked {_t.strftime("%b %-d, %-I:%M %p")} · next check about {_next} (every hour)</p>',
                    unsafe_allow_html=True)
st.caption("Does the company pass Warren Buffett's tests for a wonderful business, what is it worth, and does "
           "today's price leave a margin of safety? Figures come from each company's 10-K filings with the "
           "SEC, daily prices, and the Federal Reserve. Blue marks a pass or a favorable reading, orange a fail. "
           "This is a rule-based reading of Buffett's published principles for learning, not investment advice.")

if valuation is None or annual is None or valuation.empty:
    st.info("No data yet. Run the collectors and `python process.py`, or trigger the GitHub Action once.")
    st.stop()

annual["fy_end"] = pd.to_datetime(annual["fy_end"])
weekly["date"] = pd.to_datetime(weekly["date"])
mkt = market_now.iloc[0] if market_now is not None and not market_now.empty else None


def fmt_money(v, digits: int = 2) -> str:
    return "n/a" if v is None or pd.isna(v) else f"${v:,.{digits}f}"


def pct(v, digits: int = 0, signed: bool = False) -> str:
    return "n/a" if v is None or pd.isna(v) else (f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%")


def big(v) -> str:
    return buffett.money(v)


TONE = {"blue": "blue", "orange": "orange", "gray": "gray"}

# Sidebar --------------------------------------------------------------------
order = valuation.sort_values(["quality_pct", "upside_pct"], ascending=False)["ticker"].tolist()
labels = {r.ticker: f"{r.ticker} · {r.name}" for r in valuation.itertuples()}


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def all_tickers(stamp: float) -> pd.DataFrame:
    return live.ticker_list(listing)


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def analyze_live(ticker: str, market_stamp: str, code_version: str) -> dict:
    return live.analyze(ticker, market_now, listing)


# Live results are cached for six hours; a change to the analysis code starts a fresh cache.
CODE_VERSION = hashlib.sha256(b"".join((config.ROOT / f).read_bytes() for f in
                                        ("config.py", "sec.py", "process.py", "buffett.py", "graham.py",
                                         "live.py"))).hexdigest()[:12]


try:
    tick_list = all_tickers(config.SEC_TICKERS_FILE.stat().st_mtime if config.SEC_TICKERS_FILE.exists() else 0)
except Exception:
    tick_list = pd.DataFrame(columns=["ticker", "name"])
others = [t for t in tick_list["ticker"] if t not in labels]
search_labels = dict(labels)
search_labels.update({r.ticker: f"{r.ticker} · {r.name.title() if r.name.isupper() else r.name}"
                      for r in tick_list.itertuples() if r.ticker not in labels})

default = order.index("KO") if "KO" in order else 0
_q = str(st.query_params.get("ticker", "")).upper().strip()    # links from the fast pages: ?ticker=XYZ
if _q and _q in (order + others):
    default = (order + others).index(_q)
ticker = st.selectbox("Search any company by ticker or name", order + others, index=default,
                      format_func=lambda t: search_labels.get(t, t),
                      help="Every company that files with the SEC. The watchlist (listed first) updates every "
                           "weekday; any other company is analyzed live from its 10-K filings and Nasdaq prices "
                           "when you pick it, which takes a few seconds.")
st.caption(f"Type a ticker or company name: {len(order)} watchlist companies first, then {len(others):,} more "
           "that file with the SEC. Add a company to the daily watchlist (and its email alerts) in `config.py`.")

with st.sidebar:
    st.subheader("Data status")
    for key, label in (("prices", "Prices"), ("fundamentals", "10-K figures checked"), ("market", "Market data")):
        if key in meta:
            st.caption(f"{label}: {meta[key]['latest_period']}, updated {meta[key]['updated_at']}")
    st.download_button("Download the watchlist summary (CSV)", valuation.to_csv(index=False),
                       "buffett_watchlist.csv", "text/csv")

live_note, live_error = None, None
if ticker not in labels:
    try:
        with st.spinner(f"Reading {ticker}'s 10-K filings from the SEC and its prices..."):
            res = analyze_live(ticker, str(market_now.iloc[0].to_dict()) if market_now is not None else "",
                               CODE_VERSION)
        v = pd.Series(res["valuation"])
        d = res["annual"].copy()
        ck = res["checks"]
        p = res["prices"].sort_values("date")
        recent = res.get("recent")
        live_note = (f"{v['name']} is not on the daily watchlist, so it was analyzed live from its SEC filings and "
                     f"daily prices with the same tests and valuation." +
                     (" The analysis ran in your browser; reload the page for fresh figures."
                      if os.environ.get("BUILDING_STATIC_SITE") else " Results are kept for six hours."))
    except Exception as err:                       # explain, then fall back to a watchlist company
        live_error = (f"Could not analyze {ticker}: {err}" if isinstance(err, live.NotCovered)
                      else f"Could not analyze {ticker} right now ({type(err).__name__}: {str(err)[:160]}). "
                           "Try again shortly.")
        ticker = "KO" if "KO" in order else order[0]
if ticker in labels:
    v = valuation.set_index("ticker").loc[ticker]
    d = annual[annual["ticker"] == ticker].sort_values("fy_end").reset_index(drop=True)
    ck = checks[checks["ticker"] == ticker]
    p = weekly[weekly["ticker"] == ticker].sort_values("date")
    recent = buffett.recent_of(v)
@st.cache_data(ttl=60, show_spinner=False)
def live_quote(symbol: str, minute: str) -> dict | None:
    """The latest trade from Public.com, at most a minute old (None if it cannot be read)."""
    return collect_prices.fetch_quote_public(symbol)


# A fresh price every time a company is opened, watchlist or not: re-run the tests and the
# valuation at today's latest trade (only the price changes; the 10-K figures are the same).
_q = live_quote(ticker, pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d %H:%M"))
if _q and (str(v.get("price_date", ""))[:16] < f"{_q['date']} {_q['time']}"[:16] or abs(_q["price"] - float(v["price"])) > 1e-6):
    try:
        ck_list, row = buffett.assess(ticker, v["name"], v["financial_type"], v.get("sector", ""), d,
                                      _q["price"], f"{_q['date']} {_q['time']}", market_now, recent)
        v = pd.Series(row)
        ck = pd.DataFrame([c.__dict__ for c in ck_list])
    except Exception:
        pass                                   # keep the saved price if the re-check fails

# The same tests and valuation at the share price on the latest 10-K's fiscal year-end, so
# today's reading can be set beside the one the annual report alone would give.
v10, v10_error = None, None
try:
    _fy = pd.to_datetime(d["fy_end"]).iloc[-1]
    _px = d["price"].iloc[-1] if "price" in d and pd.notna(d["price"].iloc[-1]) else None
    if _px is None:            # live companies: the last weekly (or monthly) close on or before year-end
        _pp = p.assign(date=pd.to_datetime(p["date"]))
        _pp = _pp[(_pp["date"] <= _fy) & (_pp["date"] >= _fy - pd.Timedelta(days=45))]
        _px = float(_pp["close"].iloc[-1]) if len(_pp) else None
    if _px is not None:
        v10 = pd.Series(buffett.assess(ticker, v["name"], v["financial_type"], v.get("sector", ""), d,
                                       float(_px), f"{str(_fy)[:10]} (fiscal year-end)", market_now)[1])
except Exception as _e:
    v10, v10_error = None, f"{type(_e).__name__}: {_e}"[:200]

d["fy_end"] = pd.to_datetime(d["fy_end"])
fin = v["financial_type"] in ("bank", "insurer")
# Graham's tests at today's price (the Verdict card and the Graham view use the same reading).
try:
    G_TESTS, G = graham.assess(d, v["financial_type"], float(v["price"]), recent, market_now)
    v = v.copy()
    for _k, _x in G.items():
        v[_k] = _x
except Exception as _e:
    G_TESTS = []
    G = {"gr_verdict": f"Not assessed ({type(_e).__name__})", "gr_tone": "gray", "gr_def_passed": 0, "gr_def_total": 0,
         "gr_ent_passed": 0, "gr_ent_total": 0, "gr_value": np.nan, "gr_buy_below": np.nan, "gr_upside_pct": np.nan,
         "gr_number": np.nan, "gr_pe3": np.nan, "gr_pb": np.nan, "gr_ncav_ps": np.nan, "gr_growth": 0.0,
         "gr_growth_hist": np.nan, "gr_eps": np.nan, "gr_yield": np.nan, "gr_yield_basis": ""}
years = [f"FY{y}" for y in d["fiscal_year"]]


def checks_table(group: str) -> None:
    rows = ck[ck["group"] == group]
    if rows.empty:
        return
    view = pd.DataFrame({
        "Test": rows["name"], "Rule": rows["rule"], "Result": rows["value"],
        "Pass": rows["passed"].map({True: "✓ Pass", False: "✗ Fail"}).fillna("Not applicable"),
        "Note": rows["note"].fillna(""),
    })
    st.dataframe(view, hide_index=True, width="stretch")


def threshold_grid(rows: list[tuple[str, str, float, bool, str]]) -> None:
    """Heat map of fiscal years: each cell is colored by how far the value is from the test's
    threshold (blue above the bar, orange below), and labeled with the value itself."""
    vals, text, tips, names = [], [], [], []
    for label, col, thr, higher_good, unit in rows:
        s = d[col]
        if s.notna().sum() == 0:
            continue
        names.append(label)
        scale = max(abs(thr) * 0.5, 1e-9)
        vals.append([None if pd.isna(x) else ((x - thr) if higher_good else (thr - x)) / scale for x in s])
        text.append(["" if pd.isna(x) else f"{x:.0f}{unit}" if abs(x) >= 10 or unit == "%" else f"{x:.1f}{unit}"
                     for x in s])
        tips.append([None if pd.isna(x) else f"<b>{x:,.1f}{unit}</b><br>Test: {'at least' if higher_good else 'at most'} "
                     f"{thr:g}{unit}<br>{'✓ passes' if (x >= thr if higher_good else x <= thr) else '✗ fails'}"
                     for x in s])
    if names:
        d3.heatmap(names, years, vals, text=text, tips=tips, extremes=False, center=0, low_color=ORANGE,
                   high_color=BLUE, legend_label="Against the test", legend_ticks=["Fails", "At the bar", "Passes"],
                   missing_label="Not reported", row_height=34, show_values="all", clamp_quantile=0.9)


def _q_date(s_: str) -> str:
    try:
        t_ = pd.Timestamp(s_)
        return f"{t_:%b} {t_.day}, {t_.year}"
    except Exception:
        return str(s_)


def brk_text(pos: dict) -> tuple[str, str, str]:
    """(badge, badge color, one or two sentences) for Berkshire's position in a company."""
    q, filed = pos.get("quarter", ""), pos.get("filed", "")
    src = (f"Berkshire's 13F for {q}, filed with the SEC on {_q_date(filed)}" if filed and filed != "nan"
           else f"Berkshire's 13F for {q}")
    st_ = pos["status"]
    if st_ == "No data":
        return "Berkshire data not loaded", "gray", "Berkshire's 13F filings have not been collected yet."
    if st_ == "Never held":
        return ("Not held by Berkshire", "gray",
                f"Berkshire Hathaway has not reported this stock in any 13F since {pos['first_quarter']} ({src}).")
    if st_ == "Sold out":
        cls = pos["classes"]
        c0 = max(cls, key=lambda c_: c_.get("sold_quarter") or "")
        pk = c0["peak_pct"]
        pk_t = "under 0.1%" if pk < 0.05 else f"{pk:.1f}%"
        sh = c0["shares_last"]
        sh_t = f"{sh / 1e6:,.2f}M" if sh >= 1e6 else f"{sh:,.0f}"
        trims = int(c0.get("trims") or 0)
        trim_t = (f" It trimmed the position {trims} time{'s' if trims != 1 else ''} before selling out."
                  if trims else "")
        return ("Sold out by Berkshire", "orange",
                f"Berkshire held it from {c0['first_quarter']} to {c0['last_held']} (peak {pk_t} of its "
                f"stock portfolio, in {c0['peak_quarter']}) and sold its last shares in {c0['sold_quarter']}. "
                f"Its last report showed {sh_t} shares worth {big(c0['value_last'])} at the end of {c0['last_held']}."
                f"{trim_t} It does not hold the stock now ({src}).")
    held = [c_ for c_ in pos["classes"] if c_["held_now"]]
    parts = []
    for c_ in held:
        move = {"Trimmed": f"trimmed {c_['last_change']:+.0f}% in {q}", "Added": f"added {c_['last_change']:+.0f}% in {q}",
                "New position": f"new in {q}"}.get(c_.get("last_action"), f"unchanged in {q}")
        parts.append(f"{c_['name']}: {c_['shares'] / 1e6:,.2f}M shares, {big(c_['value'])}, {c_['pct']:.1f}% of the "
                     f"portfolio, held since {config.BERKSHIRE_FIRST_BOUGHT.get(ticker, c_['held_since'])}, {move}")
    lead = (f"Berkshire Hathaway holds {big(pos['value'])} of it, {pos['pct']:.1f}% of its U.S. stock portfolio "
            f"(its #{pos['rank']} holding). " if len(held) > 1 else
            f"Berkshire Hathaway holds it, its #{pos['rank']} holding. ")
    recent_txt = []
    for c_ in held:
        for r in c_["recent"]:
            if r["action"] == "Trimmed":
                recent_txt.append(f"sold {abs(r['change_pct']):.0f}% of its shares in {r['quarter']}")
            elif r["action"] == "Added":
                recent_txt.append(f"added {r['change_pct']:.0f}% in {r['quarter']}")
            elif r["action"] == "New position":
                recent_txt.append(f"opened a position in {r['quarter']}")
    badge = {"Held, trimming": ("Held by Berkshire, trimming", "orange"),
             "Held, adding": ("Held by Berkshire, adding", "blue"),
             "Held, new position": ("New Berkshire holding", "blue"),
             "Held, buying and selling": ("Held by Berkshire, buying and selling", "gray"),
             "Held, unchanged": ("Held by Berkshire, unchanged", "blue")}[st_]
    nq = config.BERKSHIRE_RECENT_QUARTERS
    tail = (f" In the last {nq} quarters it " + ", ".join(recent_txt) + "." if recent_txt
            else f" No change in its shares in the last {nq} quarters.")
    return badge[0], badge[1], lead + "; ".join(parts) + "." + tail + f" Source: {src}."


def brk_card(ticker_: str, name_: str) -> None:
    pos = berkshire.position(ticker_, name_, bh, bch)
    badge, color, text = brk_text(pos)
    with st.container(border=True):
        st.markdown("**Berkshire Hathaway's position**")
        st.badge(badge, color=color)
        st.markdown(text)


# ---------------------------------------------------------------------------
tabs = st.tabs(["Verdict", "Moat", "Financial strength", "Management", "Valuation", "Graham view",
                "Damodaran view", "Market", "Watchlist", "Berkshire portfolio", "How we decide"])
T_VERDICT, T_MOAT, T_STRENGTH, T_MGMT, T_VALUE, T_GRAHAM, T_DAM, T_MARKET, T_WATCH, T_BRK, T_HOW = tabs

# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------
with T_VERDICT:
    if live_error:
        st.warning(live_error + f" Showing {v['name']} instead." +
                   (" The app's Secrets could not be read; check them for a typo (each line should look "
                    "like NAME = \"value\")." if SECRETS_ERROR or not config.SEC_USER_AGENT else ""))
    if live_note:
        st.info(live_note)
    st.subheader(f"{v['name']} ({ticker})")
    st.caption(f"{v['sector']} · latest annual report: fiscal {int(v['latest_fy'])} · "
               f"price as of {v['price_date']}")
    st.badge(v["verdict"], color=TONE.get(v["verdict_tone"], "gray"))
    st.markdown(v["headline"])
    if isinstance(v.get("notes"), str) and v["notes"]:
        st.caption(v["notes"])
    brk_card(ticker, v["name"])
    if v10 is None and v10_error:
        st.caption(f"The comparison with the 10-K year-end price could not be worked out ({v10_error}).")
    if v10 is not None:
        st.markdown("**Today's price vs. the 10-K's fiscal year-end price**")
        def _pct(x):
            return f"{x:+.0f}%" if pd.notna(x) else "n/a"
        def _num(x, f="{:.1f}"):
            return f.format(x) if pd.notna(x) else "n/a"
        cmp = pd.DataFrame({
            "Measure": ["Share price", "Price as of", "Intrinsic value (base case)", "Intrinsic value vs. price",
                        "Buy-below price", "Price / earnings", "Price / book", "Earnings yield", "Verdict"],
            "At today's price": [fmt_money(v["price"]), str(v["price_date"]), fmt_money(v["iv_base"]),
                                 _pct(v["upside_pct"]),
                                 fmt_money(v["buy_below"]), _num(v["pe_now"]), _num(v["pb_now"]),
                                 _num(v["earnings_yield"], "{:.1f}%"), v["verdict"]],
            "At the 10-K year-end price": [fmt_money(v10["price"]), str(v10["price_date"]), fmt_money(v10["iv_base"]),
                                           _pct(v10["upside_pct"]),
                                           fmt_money(v10["buy_below"]), _num(v10["pe_now"]), _num(v10["pb_now"]),
                                           _num(v10["earnings_yield"], "{:.1f}%"), v10["verdict"]],
        })
        st.dataframe(cmp, hide_index=True, width="stretch")
        st.caption("Intrinsic value and the buy-below price come from the 10-K in both columns, so they match. "
                   f"Today's price ratios use the latest figures ({v.get('eps_basis', 'the 10-K')} earnings, "
                   f"{v.get('book_basis', 'the 10-K')} book value); the year-end column uses the 10-K's. A negative "
                   "\"intrinsic value vs. price\" means the price is above value.")
    t = st.columns(3) + st.columns(3)
    t[0].metric("Share price", fmt_money(v["price"]), help=f"Price as of {v['price_date']} (Eastern). During "
                "trading hours this is the last trade, delayed about 15 minutes; otherwise the closing price.")
    t[1].metric("Intrinsic value (base case)", fmt_money(v["iv_base"]),
                delta=f"{v['upside_pct']:+.0f}% vs. price" if pd.notna(v["upside_pct"]) else None,
                delta_color="blue" if pd.notna(v["upside_pct"]) and v["upside_pct"] > 0 else "orange",
                delta_arrow="off", help=f"Method: {v['method']}. See the Valuation tab.")
    t[2].metric("Buy-below price", fmt_money(v["buy_below"]),
                delta=f"{v['mos']:.0f}% margin of safety", delta_color="gray", delta_arrow="off",
                help="Intrinsic value minus the margin of safety. The margin grows when the whole market "
                     "is expensive (see the Market tab).")
    t[3].metric("Buffett tests passed", f"{int(v['quality_passed'])} of {int(v['quality_total'])}",
                delta=(f"{v['quality_grade']} business" if v["quality_grade"] in ("Strong", "Mixed", "Weak")
                       else v["quality_grade"]), delta_arrow="off",
                delta_color="blue" if v["quality_grade"] == "Strong" else "orange" if v["quality_grade"] == "Weak" else "gray")
    t[4].metric("Price / earnings", f"{v['pe_now']:.1f}" if pd.notna(v["pe_now"]) else "n/a",
                delta=f"10-year median {v['pe_median']:.1f}" if pd.notna(v["pe_median"]) else None,
                delta_color="gray", delta_arrow="off",
                help=f"Price over earnings per share for the {v.get('eps_basis', 'latest fiscal year')} "
                     f"(${v.get('eps_now', v['eps']):,.2f})." if pd.notna(v.get("eps_now", v["eps"])) else None)
    t[5].metric("Price / book", f"{v['pb_now']:.1f}" if pd.notna(v["pb_now"]) else "n/a",
                delta=(f"Justified by ROE: {v['justified_pb']:.1f}" if pd.notna(v["justified_pb"]) else None),
                delta_color="gray", delta_arrow="off",
                help="Book value from the " + str(v.get("book_basis", "latest 10-K")) + ". Justified: the price-to-book "
                     "a company's 5-year average return on equity supports, (ROE - 3%) / (10% - 3%).")

    st.subheader("Price against value")
    st.caption("Weekly closing price over 10 years, with today's base-case intrinsic value and buy-below price.")
    series = [{"label": "Price", "color": BLUE, "values": p["close"]}]
    if pd.notna(v["iv_base"]):
        series.append({"label": "Intrinsic value", "color": PURPLE, "dashed": True, "annotate": False,
                       "values": [v["iv_base"]] * len(p)})
        series.append({"label": "Buy-below price", "color": GOLD, "dashed": True, "annotate": False,
                       "values": [v["buy_below"]] * len(p)})
    d3.line_chart(p["date"], series, y_label="Dollars per share", fmt=",.2f", suffix="", height=360,
                  date_format="%b %Y", tip_date_format="Week ending %b %-d, %Y")

    def card(title: str, status: str, tone: str, lines: list[str]) -> None:
        with st.container(border=True):
            st.markdown(f"**{title}**")
            st.badge(status, color=tone)
            for ln in lines:
                st.markdown(ln)

    def group_card(group: str) -> None:
        rows = ck[ck["group"] == group]
        app = rows[rows["passed"].notna()]
        n_pass = int(app["passed"].astype(bool).sum())
        tone = "blue" if len(app) and n_pass == len(app) else "orange" if len(app) and n_pass < len(app) / 2 else "gray"
        mark = lambda x: "–" if x is None or (isinstance(x, float) and np.isnan(x)) else ("✓" if bool(x) else "✗")
        lines = [f"{mark(r.passed)} {r.name}: **{r.value}**"
                 for r in rows.itertuples()]
        card(group, f"{n_pass} of {len(app)} tests passed", tone, ["  \n".join(lines)])

    left, right = st.columns(2)
    with left:
        group_card("Moat")
        group_card("Management")
    with right:
        group_card("Financial strength")
        lines = [f"Base-case intrinsic value **{fmt_money(v['iv_base'])}** "
                 f"(bear {fmt_money(v['iv_bear'])}, bull {fmt_money(v['iv_bull'])})"]
        if pd.notna(v["earnings_yield"]) and mkt is not None:
            gap = v["earnings_yield"] - mkt["treasury_10y"]
            lines.append(f"Earnings yield **{v['earnings_yield']:.1f}%** vs. 10-year Treasury "
                         f"**{mkt['treasury_10y']:.2f}%** ({'above' if gap > 0 else 'below'} the bond by {abs(gap):.1f} pts)")
        if pd.notna(v["equity_bond_return"]):
            lines.append(f"Expected return from the equity-bond method: **{v['equity_bond_return']:.1f}% a year**")
        if pd.notna(v["graham_number"]):
            lines.append(f"Graham number (Graham's maximum fair price): **{fmt_money(v['graham_number'])}**")
        card("Valuation", v["valuation_grade"],
             "blue" if v["valuation_grade"] == "Below buy-below price" else "gray" if v["valuation_grade"] == "Fair price" else "orange",
             ["  \n".join(lines)])

    # Two schools of value ------------------------------------------------------
    dv, dverdict = v.get("dam_value", np.nan), v.get("dam_verdict", "Not valued")
    if isinstance(dverdict, str):
        b_good = v["valuation_grade"] in ("Below buy-below price", "Fair price")
        d_good = dverdict.startswith(("Undervalued", "Modestly undervalued"))
        if b_good and d_good:
            agree = "Both approaches find the price reasonable: the business passes Buffett's tests and the cash flows Damodaran's story projects are worth more than the price."
        elif not b_good and not d_good:
            agree = "Both approaches say the price is too high today, for different reasons: Buffett's asks for a margin of safety below intrinsic value; Damodaran's finds the market already paying for more than the next decade's cash flows deliver."
        elif b_good:
            agree = "They disagree. Buffett's tests see a sound business at a sensible price; Damodaran's model, which lets competition erode excess returns after year 10, finds less value. The question is how long the company's edge lasts."
        else:
            agree = "They disagree. Damodaran's cash-flow story finds the stock cheap, while Buffett's approach holds back, usually on business quality or the margin of safety the expensive market demands."
        with st.container(border=True):
            st.markdown("**Three schools of value**")
            cols2 = st.columns(3)
            with cols2[0]:
                st.caption("Buffett (quality first, margin of safety)")
                st.badge(v["verdict"], color=TONE.get(v["verdict_tone"], "gray"))
                st.markdown(f"Intrinsic value **{fmt_money(v['iv_base'])}**, buy below **{fmt_money(v['buy_below'])}**")
            with cols2[1]:
                st.caption("Graham (safety tests, a cheap price)")
                st.badge(v.get("gr_verdict", "Not assessed"), color=TONE.get(v.get("gr_tone", "gray"), "gray"))
                if pd.notna(v.get("gr_value", np.nan)):
                    st.markdown(f"Passes **{int(v['gr_def_passed'])} of {int(v['gr_def_total'])}** defensive tests; "
                                f"value **{fmt_money(v['gr_value'])}**, buy below **{fmt_money(v['gr_buy_below'])}**")
                elif pd.notna(v.get("gr_def_total", np.nan)):
                    st.markdown(f"Passes **{int(v['gr_def_passed'])} of {int(v['gr_def_total'])}** defensive tests; "
                                "no formula value without positive earnings")
            with cols2[2]:
                st.caption("Damodaran (story, cash flows, price vs. value)")
                st.badge(dverdict, color=TONE.get(v.get("dam_tone", "gray"), "gray"))
                if pd.notna(dv):
                    st.markdown(f"Value **{fmt_money(dv)}** (range {fmt_money(v.get('dam_p10'))} to {fmt_money(v.get('dam_p90'))})")
            st.markdown(agree + " See the Graham view and Damodaran view tabs for their reasoning.")

# ---------------------------------------------------------------------------
# Moat
# ---------------------------------------------------------------------------
with T_MOAT:
    st.subheader("Does it have a durable competitive advantage?")
    st.caption("Buffett looks for businesses that earn high returns year after year without needing much new "
               "capital. Each cell is one fiscal year: blue clears the test's bar, orange falls short.")
    rows = [("Return on equity", "roe", config.FIN_ROE_MIN if fin else config.ROE_MIN, True, "%")]
    if fin:
        rows.append(("Return on assets", "roa", config.BANK_ROA_MIN, True, "%"))
    else:
        rows += [("Return on invested capital", "roic", config.ROIC_MIN, True, "%"),
                 ("Gross margin", "gross_margin", config.GROSS_MARGIN_MIN, True, "%"),
                 ("Net margin", "net_margin", config.NET_MARGIN_MIN, True, "%"),
                 ("Capital spending / net income", "capex_to_ni", config.CAPEX_TO_NI_MAX, False, "%")]
    threshold_grid(rows)
    left, right = st.columns(2)
    with left:
        st.markdown("**Returns on capital**")
        ser = [{"label": "Return on equity", "color": BLUE, "values": d["roe"]}]
        if not fin:
            ser.append({"label": "Return on invested capital", "color": MAGENTA, "values": d["roic"]})
        d3.line_chart(d["fy_end"], ser, y_label="Percent", fmt=".0f", suffix="%", height=300,
                      ref_line={"value": config.ROE_MIN if not fin else config.FIN_ROE_MIN, "label": "Test"},
                      date_format="FY%Y", tip_date_format="Fiscal year ending %b %-d, %Y")
    with right:
        st.markdown("**Earnings per share**")
        d3.bar_chart([f"FY{y}" for y in d["fiscal_year"]], d["eps"], dates=False, fmt=",.2f", suffix="",
                     y_label="Dollars per share", value_label="Earnings per share", height=300)
    if not fin:
        st.markdown("**Margins**")
        d3.line_chart(d["fy_end"], [{"label": "Gross margin", "color": BLUE, "values": d["gross_margin"]},
                                    {"label": "Operating margin", "color": PURPLE, "values": d["operating_margin"]},
                                    {"label": "Net margin", "color": GOLD, "values": d["net_margin"]}],
                      y_label="Percent of revenue", fmt=".0f", suffix="%", height=300,
                      date_format="FY%Y", tip_date_format="Fiscal year ending %b %-d, %Y")
    checks_table("Moat")

# ---------------------------------------------------------------------------
# Financial strength
# ---------------------------------------------------------------------------
with T_STRENGTH:
    st.subheader("Is it conservatively financed?")
    if fin:
        st.info("For banks and insurers, borrowed money is the raw material of the business, so the debt, "
                "interest, and current-ratio tests do not apply. They are judged on return on equity, return "
                "on assets, and steady growth in book value per share instead.")
        st.markdown("**Book value per share**")
        d3.line_chart(d["fy_end"], [{"label": "Book value per share", "color": BLUE, "values": d["bvps"]}],
                      y_label="Dollars per share", fmt=",.2f", height=300, date_format="FY%Y",
                      tip_date_format="Fiscal year ending %b %-d, %Y")
    else:
        st.caption("Buffett avoids companies that need debt to survive a bad year. The heat map tests each year.")
        threshold_grid([("Years of earnings to repay debt", "debt_years", config.DEBT_YEARS_MAX, False, " yrs"),
                        ("Debt / equity", "debt_to_equity", config.DEBT_TO_EQUITY_MAX, False, ""),
                        ("Interest coverage", "interest_cover", config.INTEREST_COVER_MIN, True, "x"),
                        ("Current ratio", "current_ratio", config.CURRENT_RATIO_MIN, True, "")])
        st.markdown("**Debt and earnings**")
        d3.line_chart(d["fy_end"], [{"label": "Total debt", "color": ORANGE, "values": d["total_debt"] / 1e9},
                                    {"label": "Net income", "color": BLUE, "values": d["net_income"] / 1e9}],
                      y_label="Billions of dollars", fmt=",.1f", suffix="B", height=300, date_format="FY%Y",
                      tip_date_format="Fiscal year ending %b %-d, %Y")
    checks_table("Financial strength")

# ---------------------------------------------------------------------------
# Management
# ---------------------------------------------------------------------------
with T_MGMT:
    st.subheader("Is management treating owners well?")
    st.caption("Good managers shrink the share count when the stock is cheap, pay out what they cannot reinvest "
               "well, and turn every dollar they keep into at least a dollar of market value.")
    left, right = st.columns(2)
    with left:
        st.markdown("**Diluted shares outstanding**")
        d3.line_chart(d["fy_end"], [{"label": "Shares", "color": BLUE, "values": d["shares"] / 1e9}],
                      y_label="Billions of shares (today's split basis)", fmt=",.3f", suffix="B", height=300,
                      date_format="FY%Y", tip_date_format="Fiscal year ending %b %-d, %Y")
    with right:
        st.markdown("**Cash returned to owners**")
        d3.line_chart(d["fy_end"], [{"label": "Buybacks", "color": PURPLE, "values": d["buybacks"] / 1e9},
                                    {"label": "Dividends", "color": GOLD, "values": d["dividends_paid"] / 1e9}],
                      y_label="Billions of dollars", fmt=",.1f", suffix="B", height=300, date_format="FY%Y",
                      tip_date_format="Fiscal year ending %b %-d, %Y")
    # Dividends: next/latest ex-div & pay date + historical payout chart/table
    st.markdown("**Dividends**")
    _div_sum_path = config.RAW_DIR / "dividends_summary.csv"
    _div_hist_path = config.RAW_DIR / "dividends.csv"
    _div_sum = pd.read_csv(_div_sum_path) if _div_sum_path.exists() else pd.DataFrame()
    _div_hist = pd.read_csv(_div_hist_path) if _div_hist_path.exists() else pd.DataFrame()
    _ds = _div_sum[_div_sum["ticker"] == ticker] if not _div_sum.empty and "ticker" in _div_sum else pd.DataFrame()
    _dh = _div_hist[_div_hist["ticker"] == ticker].sort_values("ex_date", ascending=False) if not _div_hist.empty and "ticker" in _div_hist else pd.DataFrame()
    _sec_div = d[["fiscal_year", "dividends_paid", "shares"]].copy()
    _sec_div["dps"] = (_sec_div["dividends_paid"].fillna(0) / _sec_div["shares"].replace(0, float("nan")))
    _has_sec_div = bool((_sec_div["dividends_paid"].fillna(0) > 0).any())
    if not _ds.empty:
        _r = _ds.iloc[0]
        _pays = bool(_r.get("pays_dividend"))
        if _pays:
            _today = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
            _ann = float(_r["annualized_dividend"]) if pd.notna(_r.get("annualized_dividend")) else None
            _price = float(v["price"]) if pd.notna(v.get("price")) and float(v["price"]) > 0 else None
            _yld = float(_r["yield_pct"]) if pd.notna(_r.get("yield_pct")) else (
                round(_ann / _price * 100, 2) if (_ann and _price) else None
            )
            _ex = str(_r.get("ex_date") or "").strip() if pd.notna(_r.get("ex_date")) else ""
            _pay = str(_r.get("pay_date") or "").strip() if pd.notna(_r.get("pay_date")) else ""
            _lp = str(_r.get("last_paid_date") or "").strip() if ("last_paid_date" in _r and pd.notna(_r.get("last_paid_date"))) else ""
            # Last dividend date = most recent date <= today (never duplicates the next date)
            _last_dt = _lp or (_pay if _pay and _pay <= _today else (_ex if _ex and _ex <= _today else ""))
            # Next dividend date = strictly future date (> today), else honestly "Not available"
            _next_dt = (_pay if _pay and _pay > _today else (_ex if _ex and _ex > _today else ""))
            _dk = st.columns(4)
            _dk[0].metric("Annual dividend / share", f"${_ann:,.2f}" if _ann is not None else "—")
            _dk[1].metric("Dividend yield", f"{_yld:.2f}%" if _yld is not None else "—")
            _dk[2].metric("Last dividend date", _last_dt or "Not available")
            _dk[3].metric("Next dividend date", _next_dt or "Not available")
            if str(_r.get("source") or "") == "yahoo":
                st.caption("Annual dividend and ex-dividend history from Yahoo Finance; yield calculated from the latest share price. Future declared dates appear when published by Nasdaq.")
        else:
            st.caption("This company does not currently pay a dividend.")
    elif _has_sec_div:
        _last_dps = float(_sec_div["dps"].dropna().iloc[-1]) if _sec_div["dps"].notna().any() else 0.0
        _dk = st.columns(4)
        _dk[0].metric("Latest FY dividend / share (SEC)", f"${_last_dps:,.2f}" if _last_dps > 0 else "—")
        _dk[1].metric("Latest FY total paid (SEC)", f"${float(_sec_div['dividends_paid'].iloc[-1]) / 1e9:,.2f}B" if pd.notna(_sec_div["dividends_paid"].iloc[-1]) else "—")
        _dk[2].metric("Next ex-div date", "Pending feed")
        _dk[3].metric("Next pay date", "Pending feed")
        st.caption("Exact ex-dividend date, payment date, and quarterly payout history populate automatically on the next data update run (Nasdaq, with Yahoo Finance fallback).")
    else:
        st.caption("No dividend paid in the 10-K history on file.")
    if not _dh.empty:
        _dh_yr = _dh.assign(year=pd.to_datetime(_dh["ex_date"]).dt.year).groupby("year", as_index=False)["amount"].sum().sort_values("year")
        d3.bar_chart(_dh_yr["year"].astype(str).tolist(), _dh_yr["amount"].tolist(), dates=False, fmt=",.2f",
                     y_label="Annual dividend per share ($)", height=260, value_label="Dividends / share ($)")
        _cols_keep = ["ex_date"] + (["pay_date"] if _dh["pay_date"].fillna("").astype(str).str.strip().ne("").any() else []) + ["amount", "type"]
        _show = _dh.head(12)[_cols_keep].rename(
            columns={"ex_date": "Ex-div date", "pay_date": "Pay date", "amount": "Amount / share ($)", "type": "Type"})
        st.dataframe(_show, hide_index=True, width="stretch")
    elif _has_sec_div:
        _sd = _sec_div.dropna(subset=["dps"])
        if not _sd.empty:
            d3.bar_chart([f"FY{int(y)}" for y in _sd["fiscal_year"]], _sd["dps"].round(2).tolist(), dates=False,
                         fmt=",.2f", y_label="Annual dividend per share ($ · SEC 10-K)", height=260,
                         value_label="Dividends / share ($)")
    checks_table("Management")

# ---------------------------------------------------------------------------
# Valuation
# ---------------------------------------------------------------------------
with T_VALUE:
    st.subheader("What is it worth?")
    if fin:
        st.caption("Banks and insurers are valued at the price-to-book their return on equity justifies: "
                   "(ROE - growth) / (required return - growth) x book value per share.")
    else:
        st.caption("Intrinsic value is the present value of future owner earnings per share: net income plus "
                   "depreciation, minus the capital spending needed to maintain the business. Change the "
                   "assumptions below to see how much the answer depends on them.")
    c1, c2, c3, c4 = st.columns(4)
    g_default = float(v["growth_used"]) if pd.notna(v["growth_used"]) else 0.0
    growth = c1.slider("Growth, years 1 to 5 (%)", -10.0, 25.0, round(g_default, 1), 0.5, disabled=fin,
                       help=f"Default: historical growth ({pct(v['growth_hist'], 1)}), capped at {config.GROWTH_CAP:.0f}%.")
    discount = c2.slider("Required return (%)", 6.0, 15.0, float(config.DISCOUNT_RATE), 0.5)
    terminal = c3.slider("Growth after year 10 (%)", 0.0, 5.0, float(config.TERMINAL_GROWTH), 0.5)
    mos = c4.slider("Margin of safety (%)", 0, 60, int(v["mos"]), 5,
                    help="Default comes from the Buffett Indicator (see the Market tab).")
    capex_mode = "depreciation"
    if not fin:
        capex_mode = st.radio("Capital spending counted as maintenance",
                              ["depreciation", "all"], horizontal=True,
                              format_func=lambda m: {"depreciation": "Up to the depreciation charge (default)",
                                                     "all": "All of it (strictest)"}[m])
    kind = v["financial_type"]
    vv = buffett.value_company(d, kind, float(v["price"]), mos, mkt["treasury_10y"] if mkt is not None else None,
                               discount=discount, growth=None if fin else growth, terminal=terminal,
                               capex_mode=capex_mode, recent=recent)
    k = st.columns(4)
    k[0].metric("Share price", fmt_money(vv["price"]))
    k[1].metric("Intrinsic value (base)", fmt_money(vv["iv_base"]),
                delta=f"{vv['upside_pct']:+.0f}% vs. price" if pd.notna(vv["upside_pct"]) else None,
                delta_color="blue" if pd.notna(vv["upside_pct"]) and vv["upside_pct"] > 0 else "orange", delta_arrow="off")
    k[2].metric("Buy-below price", fmt_money(vv["buy_below"]), delta=f"{mos}% margin of safety",
                delta_color="gray", delta_arrow="off")
    k[3].metric("Reading", vv["valuation_grade"])

    labels_v, vals_v = [], []
    for lbl, key in (("Bear case", "iv_bear"), ("Base case", "iv_base"), ("Bull case", "iv_bull"),
                     ("Buy-below price", "buy_below"), ("Graham number", "graham_number")):
        if pd.notna(vv.get(key)):
            labels_v.append(lbl)
            vals_v.append(vv[key])
    if pd.notna(vv.get("justified_pb")) and pd.notna(vv.get("bvps")) and not fin and vv["bvps"] > 0:
        labels_v.append("Justified price-to-book value")
        vals_v.append(max(vv["justified_pb"], 0) * vv["bvps"])
    labels_v.append("Share price today")
    vals_v.append(vv["price"])
    st.markdown("**Value per share by method**")
    d3.hbar_chart(labels_v, vals_v, fmt=",.2f", x_label="Dollars per share", row_height=30, signed=False,
                  prefix="$", highlight=["Share price today"])

    rows_t = [
        ("Owner earnings per share (3-year average)", fmt_money(vv["base_oe_ps"]) if not fin else "Not used"),
        ("Growth assumed, years 1 to 5", pct(vv["growth_used"], 1) if not fin else "Not used"),
        ("Historical growth (owner earnings or EPS, the lower)", pct(vv["growth_hist"], 1) if not fin else "Not used"),
        ("Average return on equity, 5 years", pct(vv["roe5"], 1)),
        (f"Earnings per share ({vv['eps_basis']})", fmt_money(vv["eps_now"])),
        (f"Book value per share ({vv['book_basis']})", fmt_money(vv["bvps_now"])),
        ("Earnings yield (EPS / price)", pct(vv["earnings_yield"], 1)),
        ("10-year Treasury yield", pct(vv["treasury_10y"], 2) if vv["treasury_10y"] is not None else "n/a"),
        ("Equity-bond method: expected return a year", pct(vv["equity_bond_return"], 1)),
        ("Price / earnings (10-year median)", f"{vv['pe_now']:.1f} ({vv['pe_median']:.1f})"
         if pd.notna(vv["pe_now"]) and pd.notna(vv["pe_median"]) else "n/a"),
        ("Price / book (justified by ROE)", f"{vv['pb_now']:.1f} ({vv['justified_pb']:.1f})"
         if pd.notna(vv["pb_now"]) and pd.notna(vv["justified_pb"]) else "n/a"),
    ]
    st.dataframe(pd.DataFrame(rows_t, columns=["Measure", "Value"]), hide_index=True, width="stretch")

    left, right = st.columns(2)
    with left:
        st.markdown("**Price / earnings at each fiscal year end**")
        d3.line_chart(d["fy_end"], [{"label": "P/E", "color": BLUE, "values": d["pe"]}], y_label="Times earnings",
                      fmt=".1f", suffix="x", height=280, date_format="FY%Y", tip_date_format="Fiscal year ending %b %-d, %Y")
    with right:
        st.markdown("**Price / book at each fiscal year end**")
        d3.line_chart(d["fy_end"], [{"label": "P/B", "color": MAGENTA, "values": d["pb"]}], y_label="Times book value",
                      fmt=".1f", suffix="x", height=280, date_format="FY%Y", tip_date_format="Fiscal year ending %b %-d, %Y")
    if not fin:
        st.markdown("**Owner earnings and reported earnings per share**")
        oe_ps = d["owner_earnings"] / d["shares"]
        d3.line_chart(d["fy_end"], [{"label": "Owner earnings per share", "color": BLUE, "values": oe_ps},
                                    {"label": "Earnings per share", "color": GOLD, "values": d["eps"]}],
                      y_label="Dollars per share", fmt=",.2f", height=280, date_format="FY%Y",
                      tip_date_format="Fiscal year ending %b %-d, %Y")

# ---------------------------------------------------------------------------
# Graham view
# ---------------------------------------------------------------------------
with T_GRAHAM:
    st.subheader(f"Benjamin Graham's view of {v['name']} ({ticker}): is it safe, and is it cheap?")
    st.caption("Benjamin Graham, Buffett's teacher, judged a stock by tests anyone can check and bought only at a "
               "price well below value. From *The Intelligent Investor* (1973): seven tests for the defensive "
               "investor, five looser ones for the enterprising investor, and his value formula, revised in 1974.")
    gt, gr = G_TESTS, G
    st.caption(f"{v['name']} ({ticker}) at {fmt_money(v['price'])}, price as of {v['price_date']}; "
               f"latest annual report fiscal {int(v['latest_fy'])}.")
    k = st.columns(4)
    k[0].metric("Graham's value", fmt_money(gr["gr_value"]),
                delta=f"{gr['gr_upside_pct']:+.0f}% vs. price" if pd.notna(gr["gr_upside_pct"]) else None,
                delta_color="blue" if pd.notna(gr["gr_upside_pct"]) and gr["gr_upside_pct"] > 0 else "orange",
                delta_arrow="off", help="EPS x (8.5 + 2 x growth) x 4.4 / today's Aaa bond yield.")
    k[1].metric("Buy below", fmt_money(gr["gr_buy_below"]), delta=f"{config.GRAHAM_MOS:.0f}% margin of safety",
                delta_color="off", delta_arrow="off")
    k[2].metric("Graham number", fmt_money(gr["gr_number"]), help="The most a defensive investor should pay: "
                f"square root of {config.GRAHAM_MULTIPLE} x EPS x book value per share.")
    k[3].metric("Defensive tests", f"{gr['gr_def_passed']} of {gr['gr_def_total']}",
                delta=f"Enterprising {gr['gr_ent_passed']} of {gr['gr_ent_total']}", delta_color="off", delta_arrow="off")
    st.badge(gr["gr_verdict"], color=TONE.get(gr["gr_tone"], "gray"))
    st.markdown(graham.summary(gr, float(v["price"])))

    def g_table(group: str) -> pd.DataFrame:
        return pd.DataFrame([{"Test": t_.name, "Rule": t_.rule, "Result": t_.value,
                              "Pass": {True: "✓ Pass", False: "✗ Fail"}.get(t_.passed, "Not applicable"),
                              "Note": t_.note} for t_ in gt if t_.group == group])
    gl, gr_ = st.columns([3, 2])
    with gl:
        st.markdown("**Defensive investor (chapter 14)**")
        st.dataframe(g_table("Defensive"), hide_index=True, width="stretch", key="t_gr_def")
    with gr_:
        st.markdown("**Enterprising investor (chapter 15)**")
        st.dataframe(g_table("Enterprising"), hide_index=True, width="stretch", key="t_gr_ent")
    g_vals = [("Graham's formula value", gr["gr_value"]), ("Buy below (formula)", gr["gr_buy_below"]),
              ("Graham number", gr["gr_number"]), ("Net current asset value", gr["gr_ncav_ps"]),
              ("Share price today", float(v["price"]))]
    g_vals = [(a, b) for a, b in g_vals if pd.notna(b)]
    st.markdown("**Graham's measures of value per share**")
    d3.hbar_chart([a for a, _ in g_vals], [b for _, b in g_vals], fmt=",.2f", x_label="Dollars per share",
                  row_height=28, signed=True, prefix="$", highlight=["Share price today"])
    st.caption(f"Inputs: EPS ${gr['gr_eps']:,.2f} ({v.get('eps_basis', 'latest fiscal year')}); growth "
               f"{gr['gr_growth']:.1f}% a year (3-year average EPS growth over the record, held between 0% and "
               f"{config.GRAHAM_GROWTH_CAP:.0f}%); bond yield {gr['gr_yield']:.2f}% ({gr['gr_yield_basis']}). "
               "Net current asset value is current assets minus all liabilities, per share: a stock below "
               "two-thirds of it is a Graham \"net-net\".")
    with st.expander("How Graham decides, and how it differs from Buffett"):
        st.markdown(f"""
- **Defensive investor:** buy only companies that pass all seven tests: size (sales of
  {big(config.GRAHAM_MIN_REVENUE)} or more), a current ratio of {config.GRAHAM_CURRENT_RATIO:.0f} with long-term
  debt no more than working capital, ten years of profits, a long dividend record, EPS up a third over ten years,
  a price no more than {config.GRAHAM_PE_MAX:.0f} times three-year average earnings, and a price no more than
  {config.GRAHAM_PB_MAX} times book value (or P/E x P/B no more than {config.GRAHAM_PE_PB_MAX:g}).
- **Enterprising investor:** looser tests (current ratio {config.GRAHAM_ENT_CURRENT_RATIO}, debt at most 110% of
  working capital, no loss in five years, some dividend, higher earnings than five years ago) and a price under
  120% of net tangible assets. Deepest bargains, "net-nets", sell below two-thirds of current assets minus all liabilities.
- **Value formula (1974):** EPS x (8.5 + 2g) x 4.4 / Y, where 8.5 is the P/E of a company with no growth, g the
  expected growth rate, 4.4% the Aaa bond yield of 1962 and Y today's. Buy with a margin of safety of about a third.
- **Recommendation here:** all defensive tests passed is a buy for the defensive investor; otherwise a net-net or a
  company passing every enterprising test is a bargain for the enterprising investor; a company that passes the
  quality tests but not the two price tests is "sound, too expensive"; one that passes only the price tests is
  "cheap, but fails the safety tests"; the rest are a pass.
- **Where it differs from Buffett.** Graham paid little for assets and diversified widely; Buffett, with Munger,
  pays a fair price for a wonderful business and holds it. That is why most of Buffett's favorites fail Graham's
  price tests: they earn high returns on little book value.

The 10-K data covers about ten years, so the dividend test checks every year on file rather than Graham's 20.
A rule-based reading for learning, not investment advice.
""")

# ---------------------------------------------------------------------------
# Damodaran view
# ---------------------------------------------------------------------------
with T_DAM:
    st.subheader("Damodaran's view: what is the story worth?")
    ctx = damodaran.context(mkt["treasury_10y"] if mkt is not None else None)
    st.caption("A Damodaran-style intrinsic valuation, following the approach Aswath Damodaran (NYU Stern) teaches: "
               "tell a story about the business, turn it into revenue growth, margins, reinvestment, and risk, value "
               f"the cash flows, and act on the gap between price and value. Inputs he publishes: his implied equity "
               f"risk premium ({ctx['erp']:.2f}% on {ctx['erp_date']}) and his industry data (betas, margins, "
               "sales-to-capital), with the 10-year Treasury rate as the risk-free rate.")
    base_story = damodaran.story(ticker, d, v["financial_type"], float(v["price"]), ctx)
    s_ = dict(base_story)
    fin_d = v["financial_type"] in damodaran.FIN
    with st.expander("Change the story", expanded=False):
        c = st.columns(4)
        if fin_d:
            s_["roe"] = c[0].slider("Return on equity today (%)", 0.0, 40.0, float(round(base_story["roe"], 1))
                                    if pd.notna(base_story["roe"]) else 10.0, 0.5)
            s_["cost_of_equity"] = c[1].slider("Cost of equity (%)", 4.0, 16.0, float(round(base_story["cost_of_equity"], 2)), 0.25)
            s_["payout"] = c[2].slider("Payout (% of earnings)", 0.0, 100.0, float(round(base_story["payout"], 0)), 5.0)
        else:
            s_["growth"] = c[0].slider("Revenue growth, years 1-5 (%)", -10.0, 40.0, float(round(base_story["growth"], 1)), 0.5)
            s_["margin_target"] = c[1].slider("Target operating margin (%)", -10.0, 70.0,
                                              float(round(base_story["margin_target"], 1)), 0.5,
                                              help=f"Today {base_story['margin_now']:.1f}%; industry "
                                                   f"({base_story['industry']}) {base_story['pretax_margin']:.1f}%.")
            s_["sales_to_capital"] = c[2].slider("Sales to capital", 0.2, 8.0, float(round(base_story["sales_to_capital"], 2)), 0.05,
                                                 help=f"Company {base_story['sales_to_capital_company']:.2f}; industry "
                                                      f"{base_story['sales_to_capital_industry']:.2f}.")
            s_["wacc"] = c[3].slider("Cost of capital, years 1-5 (%)", 4.0, 16.0, float(round(base_story["wacc"], 2)), 0.25)
            roic = base_story.get("roic_company")
            if roic is not None and np.isfinite(roic) and roic > base_story["wacc_mature"]:
                if st.checkbox(f"The edge lasts: keep earning {roic:.0f}% on new capital after year 10 "
                               f"(Damodaran's default: returns fall to the {base_story['wacc_mature']:.1f}% cost of capital)"):
                    s_["roic_terminal"] = roic
    val_d = damodaran.value(s_)
    sims = damodaran.simulate(s_, n=config.SIMULATIONS)
    vd = damodaran.verdict(float(v["price"]), sims, val_d["value_per_share"])
    k = st.columns(4)
    vps = val_d["value_per_share"]
    k[0].metric("Value per share", fmt_money(vps),
                delta=f"{100 * (vps / v['price'] - 1):+.0f}% vs. price" if np.isfinite(vps) and vps > 0 else None,
                delta_color="blue" if np.isfinite(vps) and vps > v["price"] else "orange", delta_arrow="off")
    k[1].metric("Share price", fmt_money(v["price"]))
    k[2].metric("Outcomes worth more than the price", pct(vd["pct_above"]),
                help=f"Share of {config.SIMULATIONS:,} simulations of the story's uncertain inputs "
                     "in which the value per share exceeds today's price.")
    k[3].metric("Cost of capital", pct(s_.get("wacc", s_.get("cost_of_equity")), 2),
                delta=f"Risk premium {ctx['erp']:.2f}%", delta_color="gray", delta_arrow="off")
    st.badge(vd["label"], color=TONE.get(vd["tone"], "gray"))
    for line in damodaran.rationale(s_, val_d, vd):
        st.markdown(line)

    if len(sims) >= 50 and np.isfinite(vps) and vps > 0:
        st.markdown("**Range of values from the simulation**")
        lo, hi = np.percentile(sims, [2, 98])
        edges = np.linspace(lo, hi, 13)
        counts, _ = np.histogram(np.clip(sims, lo, hi), bins=edges)
        labels_h, colors_h = [], []
        for a, b in zip(edges[:-1], edges[1:]):
            labels_h.append(f"${a:,.0f} to ${b:,.0f}")
            colors_h.append(GOLD if a <= v["price"] < b else (BLUE if a >= v["price"] else ORANGE))
        st.caption("Each bar is the share of simulated values in that range. Blue ranges are above today's price "
                   "(the stock would be cheap), orange below it, gold holds the price.")
        d3.hbar_chart(labels_h[::-1], (100 * counts / counts.sum())[::-1], fmt=".0f", suffix="%", signed=False,
                      colors=colors_h[::-1], x_label="Share of simulations", row_height=22)

    tbl = val_d.get("table")
    if isinstance(tbl, pd.DataFrame) and not tbl.empty:
        st.markdown("**Year by year**")
        if fin_d:
            view = pd.DataFrame({"Year": tbl["year"], "Return on equity (%)": tbl["roe"].round(1),
                                 "Book value ($B)": (tbl["book_value"] / 1e9).round(1),
                                 "Excess return ($B)": (tbl["excess_return"] / 1e9).round(2),
                                 "Present value ($B)": (tbl["pv"] / 1e9).round(2)})
        else:
            view = pd.DataFrame({"Year": tbl["year"], "Revenue growth (%)": tbl["growth"].round(1),
                                 "Revenue ($B)": (tbl["revenue"] / 1e9).round(1), "Operating margin (%)": tbl["margin"].round(1),
                                 "After-tax operating income ($B)": (tbl["nopat"] / 1e9).round(2),
                                 "Reinvestment ($B)": (tbl["reinvestment"] / 1e9).round(2),
                                 "Free cash flow ($B)": (tbl["fcff"] / 1e9).round(2),
                                 "Cost of capital (%)": tbl["cost_of_capital"].round(2),
                                 "Present value ($B)": (tbl["pv"] / 1e9).round(2)})
        st.dataframe(view, hide_index=True, width="stretch", key="t_dam_years")
        if not fin_d:
            bridge_l = ["Cash flows, years 1-10", "Terminal value", "Minus debt", "Plus cash", "Equity value"]
            bridge_v = [val_d["pv_years"] / 1e9, val_d["pv_terminal"] / 1e9, -s_["debt"] / 1e9, s_["cash"] / 1e9,
                        val_d["equity"] / 1e9]
            st.markdown("**From cash flows to the value of the shares** (billions of dollars, present value)")
            d3.hbar_chart(bridge_l, bridge_v, fmt=",.1f", suffix="B", prefix="$", signed=False, x_label="Billions of dollars",
                          row_height=28)

    with st.expander("How Damodaran thinks about buying, and how it differs from Buffett"):
        st.markdown(f"""
- **Every valuation starts with a story.** The numbers (growth, margins, reinvestment, risk) have to fit a
  coherent story about the business, and each should be checked against the company's history and its industry.
- **Growth is not free.** A company grows by reinvesting; the sales-to-capital ratio sets the price of growth,
  and growth adds value only when the return on that capital beats the cost of capital.
- **Risk is priced by the market.** Instead of a fixed discount rate, he uses the equity risk premium implied by
  current stock prices ({ctx['erp']:.2f}% now), updated every month, with bottom-up industry betas.
- **Nothing grows faster than the economy forever.** Growth falls to the risk-free rate, and excess returns fade:
  his default assumes a company earns its cost of capital on new investment after year 10.
- **Act on the gap between price and value.** There is no fixed margin of safety; uncertainty is shown as a range
  of values, and he buys when the price is well below value (here, below the 25th percentile of the simulations,
  or below the median for a lean buy).
- **Where it differs from this dashboard's Buffett approach.** Buffett screens for business quality first and
  asks for a margin of safety that grows when the whole market is expensive (the Buffett Indicator). Damodaran
  values any business, good or bad; a mediocre company can be a buy if the price is low enough, and a great one
  a pass if the price assumes too much. The market's mood enters only through the implied risk premium.
- **Be ready to be wrong.** He revisits a valuation when the story changes, not when the price moves.

This is a simplified, rule-based version of his method for learning: it leaves out employee options, minority
interests, cross-holdings, and a probability of failure, and the default story follows the company's own record.
It is not investment advice.
""")

# ---------------------------------------------------------------------------
# Market
# ---------------------------------------------------------------------------
with T_MARKET:
    st.subheader("How expensive is the whole market?")
    if mkt is None:
        st.info("Market data is not loaded yet.")
    else:
        st.caption("The Buffett Indicator divides the market value of U.S. corporate equities by GDP. When it is "
                   "high, bargains are rare, so the dashboard asks for a larger margin of safety.")
        m = st.columns(3)
        m[0].metric("Buffett Indicator", f"{mkt['buffett_pct']:.0f}%", delta=mkt["band"], delta_arrow="off",
                    delta_color="orange" if "over" in mkt["band"].lower() else "blue" if "under" in mkt["band"].lower() else "gray",
                    help=f"Official {mkt['official_quarter']}: {mkt['official_pct']:.0f}%. Today's figure carries "
                         "the latest official quarter forward with the S&P 500.")
        m[1].metric("Margin of safety required", f"{mkt['margin_of_safety']:.0f}%",
                    help="Applied to every company's intrinsic value to set its buy-below price.")
        m[2].metric("10-year Treasury yield", f"{mkt['treasury_10y']:.2f}%",
                    help="The return a buyer can lock in with no risk. Buffett compares a stock's earnings yield with it.")
        st.dataframe(pd.DataFrame([(lbl, f"up to {u:.0f}%" if np.isfinite(u) else "above 115%", f"{mos_:.0f}%")
                                   for u, lbl, mos_ in config.BUFFETT_BANDS],
                                  columns=["Reading", "Indicator", "Margin of safety we ask for"]),
                     hide_index=True)
        if market is not None and not market.empty:
            dates = list(pd.to_datetime(market["date"]))
            main = list(market["ratio"])
            trend = list(market["trend"])
            est = [None] * len(main)
            if mkt["basis"] == "estimate":
                dates.append(pd.Timestamp(mkt["as_of"]))
                main.append(None)
                trend.append(None)
                est = [None] * (len(main) - 2) + [market["ratio"].iloc[-1], mkt["buffett_pct"]]
            ser = [{"label": "Buffett Indicator", "color": BLUE, "values": main},
                   {"label": "Long-run trend", "color": PURPLE, "dashed": True, "annotate": False, "values": trend}]
            if any(x is not None for x in est):
                ser.append({"label": "Estimate today", "color": GOLD, "dashed": True, "values": est})
            d3.line_chart(dates, ser, y_label="Percent of GDP", fmt=".0f", suffix="%", height=360,
                          band={"label": "Fair value (75–90%)", "color": "#8D8D8D",
                                "lower": [75] * len(dates), "upper": [90] * len(dates)},
                          date_format="Q%q %Y", tip_date_format="Q%q %Y")

# ---------------------------------------------------------------------------
# Watchlist
# ---------------------------------------------------------------------------
with T_WATCH:
    st.subheader("The whole watchlist")
    st.caption("Every company against every test. Blue passes, orange fails, hatched does not apply. "
               "Sorted by the share of tests passed.")
    keys = list(dict.fromkeys(checks["key"]))
    names = checks.drop_duplicates("key").set_index("key")["name"].to_dict()
    tick = valuation.sort_values(["quality_pct", "upside_pct"], ascending=False)["ticker"].tolist()
    grid, text = [], []
    for t_ in tick:
        rr = checks[checks["ticker"] == t_].set_index("key")
        row, trow = [], []
        for k_ in keys:
            val = rr["passed"].get(k_) if k_ in rr.index else None
            val = None if val is None or (isinstance(val, float) and np.isnan(val)) else bool(val)
            row.append(None if val is None else (1 if val else -1))
            trow.append("" if val is None else ("✓" if val else "✗"))
        grid.append(row)
        text.append(trow)
    short = {"roe": "ROE", "roic": "ROIC", "gross_margin": "Gross", "net_margin": "Net", "capex": "Capex",
             "eps": "EPS", "debt_years": "Debt", "debt_to_equity": "D/E", "interest_cover": "Interest",
             "current_ratio": "Current", "shares": "Shares", "dollar_test": "$1 test",
             "retained_return": "Retained", "roa": "ROA", "book_growth": "Book"}
    tips = [[f"{names[k_]}: {checks[(checks['ticker'] == t_) & (checks['key'] == k_)]['value'].iloc[0]}"
             if not checks[(checks['ticker'] == t_) & (checks['key'] == k_)].empty else "Not applicable"
             for k_ in keys] for t_ in tick]
    st.caption("Columns: " + ", ".join(f"{short.get(k_, k_)} = {names[k_]}" for k_ in keys) + ".")
    d3.heatmap([labels[t_] for t_ in tick], [short.get(k_, k_) for k_ in keys], grid, text=text, tips=tips, extremes=False,
               low_color=ORANGE, high_color=BLUE, legend_label="Test result", legend_ticks=["Fail", "", "Pass"],
               missing_label="Not applicable", row_height=22, show_values="all")
    table = valuation.sort_values(["quality_pct", "upside_pct"], ascending=False)
    st.dataframe(pd.DataFrame({
        "Ticker": table["ticker"], "Company": table["name"], "Verdict": table["verdict"],
        "Tests passed": table["quality_passed"].astype(int).astype(str) + " of " + table["quality_total"].astype(int).astype(str),
        "Price": table["price"].round(2), "Intrinsic value": table["iv_base"].round(2),
        "Buy-below": table["buy_below"].round(2), "Value vs. price (%)": table["upside_pct"].round(0),
        "P/E": table["pe_now"].round(1), "P/B": table["pb_now"].round(1),
        "Damodaran value": table["dam_value"].round(2) if "dam_value" in table else None,
        "Damodaran verdict": table["dam_verdict"] if "dam_verdict" in table else None,
        "Graham verdict": table["gr_verdict"] if "gr_verdict" in table and table["gr_verdict"].notna().all() else [
            graham.assess(annual[annual["ticker"] == t_].sort_values("fy_end").reset_index(drop=True), k_, float(p_),
                          buffett.recent_of(r_), market_now)[1]["gr_verdict"]
            for t_, k_, p_, r_ in zip(table["ticker"], table["financial_type"], table["price"],
                                      (r__ for _, r__ in table.iterrows()))],
        "Berkshire": [brk_text(berkshire.position(t_, n_, bh, bch))[0].replace(" by Berkshire", "").replace("Berkshire ", "")
                      for t_, n_ in zip(table["ticker"], table["name"])],
    }), hide_index=True, width="stretch", key="t_watch")

# ---------------------------------------------------------------------------
# Berkshire Hathaway's portfolio
# ---------------------------------------------------------------------------
with T_BRK:
    st.subheader("What Buffett's company owns")
    if bh is None or bcur is None or bh.empty:
        st.info("Berkshire's 13F data is not loaded yet. Run the workflow once to collect it.")
    else:
        quarters = sorted(bh["quarter"].unique())
        last_q = quarters[-1]
        period_end = pd.Timestamp(bh["period"].max())
        total = bcur["value"].sum()
        st.caption(f"From Berkshire Hathaway's 13F filings with the SEC, {quarters[0]} to {last_q} (holdings on "
                   f"{period_end:%B} {period_end.day}, {period_end.year}). A 13F lists U.S.-listed stocks at quarter "
                   "end and is filed up to 45 days later, so it shows what Berkshire owned then, not today. It leaves "
                   "out cash, Treasury bills, wholly owned businesses, and stocks listed abroad (such as its Japanese "
                   "trading houses). Values are at quarter-end prices.")
        q_changes = bch[bch["quarter"] == last_q] if bch is not None else pd.DataFrame()
        cnt = q_changes["action"].value_counts() if not q_changes.empty else pd.Series(dtype=int)
        top5 = bcur["pct"].head(5).sum()
        k = st.columns(4)
        k[0].metric(f"Portfolio value, {last_q}", f"${total / 1e9:,.1f}B")
        k[1].metric("Stocks held", f"{len(bcur)}", delta=f"Top 5 are {top5:.0f}% of the portfolio",
                    delta_color="gray", delta_arrow="off")
        k[2].metric(f"Stocks sold / bought in {last_q}",
                    f"{int(cnt.get('Trimmed', 0) + cnt.get('Sold out', 0))} / "
                    f"{int(cnt.get('Added', 0) + cnt.get('New position', 0))}",
                    delta=f"{int(cnt.get('New position', 0))} new, {int(cnt.get('Sold out', 0))} sold out",
                    delta_color="gray", delta_arrow="off")
        steady = bcur[(bcur["trims"] == 0) & (bcur["quarters_held"] >= 12)]
        k[3].metric("Never trimmed (3+ years held)", f"{len(steady)}",
                    delta=", ".join(steady["name"].head(3)) if len(steady) else None, delta_color="gray", delta_arrow="off")

        # Current holdings ------------------------------------------------------
        st.markdown(f"**Holdings at the end of {last_q}**")
        d3.hbar_chart(bcur["name"].head(20), bcur["pct"].head(20), fmt=".1f", suffix="%", signed=False,
                      x_label="Percent of the stock portfolio", row_height=24)
        verdicts = valuation.set_index("ticker")["verdict"].to_dict()

        def last_move(r):
            if r.last_quarter_action == "New position":
                return "New"
            if r.last_quarter_action in ("Trimmed", "Added"):
                return f"{r.last_quarter_action} {r.last_quarter_change:+.0f}%"
            return "No change"
        first_bought = config.BERKSHIRE_FIRST_BOUGHT

        def since(row):
            """Original purchase date for positions older than the 13F data, else the first quarter on file."""
            return first_bought.get(str(row.ticker), row.held_since)
        bcur = bcur.assign(held_since=[since(r) for r in bcur.itertuples()])
        table = pd.DataFrame({
            "Company": bcur["name"], "Ticker": bcur["ticker"].fillna(""),
            "% of portfolio": bcur["pct"].round(1), "Value ($B)": (bcur["value"] / 1e9).round(2),
            "Shares (M)": (bcur["shares"] / 1e6).round(2),
            f"{last_q}": [last_move(r) for r in bcur.itertuples()],
            "Held since": bcur["held_since"], "Times trimmed": bcur["trims"].astype(int),
            "Last trimmed": [f"{r.last_trim} ({r.last_trim_pct:+.0f}%)" if isinstance(r.last_trim, str) and r.last_trim
                             else "Never" for r in bcur.itertuples()],
            "Our verdict": [verdicts.get(t, "Search it above") if t else "" for t in bcur["ticker"].fillna("")],
        })
        st.dataframe(table, hide_index=True, width="stretch", key="t_brk_now")

        # Heat maps -----------------------------------------------------------------
        span = st.radio("Heat map period", ["Last 5 years", f"All quarters since {quarters[0]}"], horizontal=True)
        cols = quarters[-20:] if span == "Last 5 years" else quarters
        win = bh[bh["quarter"].isin(cols)]
        peak = win.groupby("cusip")["pct"].max()

        # Every stock held and sold ------------------------------------------------------
        held_q = bh.pivot_table(index="cusip", columns="quarter", values="pct", aggfunc="sum").reindex(columns=quarters)
        shares_q = bh.pivot_table(index="cusip", columns="quarter", values="shares", aggfunc="sum").reindex(columns=quarters)
        all_names = bh.drop_duplicates("cusip", keep="last").set_index("cusip")["name"]
        in_window = [c for c in held_q.index if held_q.loc[c, cols].notna().any()
                     or any(pd.notna(held_q.loc[c, quarters[i - 1]]) and pd.isna(held_q.loc[c, q])
                            for i, q in enumerate(quarters) if i and q in cols)]
        last_q_all = quarters[-1]
        holding_now = [c for c in in_window if pd.notna(held_q.loc[c, last_q_all])]

        def sold_in(c):
            """The most recent quarter the stock went from held to not held."""
            out = None
            for i, q in enumerate(quarters[1:], start=1):
                if pd.notna(held_q.loc[c, quarters[i - 1]]) and pd.isna(held_q.loc[c, q]):
                    out = q
            return out

        sold_now = sorted([c for c in in_window if c not in holding_now], key=lambda c: (sold_in(c) or ""), reverse=True)
        holding_now.sort(key=lambda c: -held_q.loc[c, last_q_all])
        rows_all = holding_now + sold_now
        tick_of = bh.drop_duplicates("cusip", keep="last").set_index("cusip")["ticker"]
        early = {c: first_bought[tick_of.get(c)] for c in rows_all
                 if isinstance(tick_of.get(c), str) and tick_of.get(c) in first_bought
                 and first_bought[tick_of.get(c)] < quarters[0]}
        labels_all = [(f"{all_names[c]} (holds, since {early[c]})" if c in early else f"{all_names[c]} (holds)")
                      if c in holding_now else f"{all_names[c]} (sold {sold_in(c)})" for c in rows_all]
        g_all, t_all, p_all = [], [], []
        for c in rows_all:
            g_, t_, p_ = [], [], []
            for q in cols:
                i = quarters.index(q)
                x = held_q.loc[c, q]
                was = i > 0 and pd.notna(held_q.loc[c, quarters[i - 1]])
                if pd.notna(x):
                    g_.append(1.0); t_.append(f"{x:.0f}" if x >= 1 else "<1")
                    first = f"; first bought {early[c]}" if c in early else ""
                    p_.append(f"<b>Held</b>: {x:.2f}% of the portfolio, {shares_q.loc[c, q] / 1e6:,.2f}M shares{first}")
                elif was:
                    g_.append(-1.0); t_.append("Sold")
                    p_.append(f"<b>Sold out this quarter</b> (held {shares_q.loc[c, quarters[i - 1]] / 1e6:,.2f}M "
                              f"shares the quarter before)")
                else:
                    g_.append(None); t_.append(""); p_.append(None)
            g_all.append(g_); t_all.append(t_); p_all.append(p_)
        st.markdown(f"**Every stock held and sold ({len(holding_now)} held now, {len(sold_now)} sold)**")
        st.caption("One row for every stock Berkshire held in this period, however small. Blue cells are quarters it "
                   "was held, with its percent of the portfolio inside; an orange \"Sold\" cell is the quarter it "
                   "was sold completely; empty cells are quarters it was not held. Stocks held now come first, by "
                   "size, then sold stocks, most recent sale first. Positions bought before the 13F data begins show the year "
                   f"Berkshire first bought them (Coca-Cola 1988, American Express 1991, Moody's 2000). For example, Domino's Pizza never reached 1% of "
                   "the portfolio, so it appears here but not in the heat maps below.")
        d3.heatmap(labels_all, cols, g_all, text=t_all, tips=p_all, center=0, low_color=ORANGE, high_color=BLUE,
                   legend_label="Held or sold", legend_ticks=["Sold", "", "Held"], missing_label="Not held",
                   row_height=22, show_values="all", extremes=False, clamp_quantile=1.0)
        keep = set(peak[peak >= 1].index) | set(bcur["cusip"])
        order_c = (win[win["cusip"].isin(keep)].groupby("cusip")["pct"]
                   .agg(lambda s_: s_.iloc[-1] if len(s_) else 0))
        cur_pct = bcur.set_index("cusip")["pct"]
        rows_c = sorted(keep, key=lambda c: (-(cur_pct.get(c, 0)), -peak.get(c, 0)))
        names_c = bh.drop_duplicates("cusip", keep="last").set_index("cusip")["name"]
        pct_w = win.pivot_table(index="cusip", columns="quarter", values="pct", aggfunc="sum").reindex(index=rows_c, columns=cols)
        st.markdown("**Share of the portfolio, quarter by quarter**")
        st.caption("Each cell is the stock's percent of Berkshire's 13F portfolio at quarter end. Darker blue is a "
                   "bigger position; empty cells are quarters it was not held. Shares can stay the same while the "
                   "percent moves with the stock price.")
        d3.heatmap([names_c[c] for c in rows_c], cols,
                   [[None if pd.isna(x) else float(x) for x in pct_w.loc[c]] for c in rows_c],
                   text=[["" if pd.isna(x) else (f"{x:.0f}" if x >= 1 else "<1") for x in pct_w.loc[c]] for c in rows_c],
                   tips=[[None if pd.isna(x) else f"<b>{x:.1f}%</b> of the portfolio" for x in pct_w.loc[c]] for c in rows_c],
                   center=0, high_color=BLUE, low_color=BLUE, legend_label="Percent of portfolio",
                   legend_ticks=["0%", "", f"{np.nanmax(pct_w.to_numpy()):.0f}%"], missing_label="Not held",
                   row_height=22, show_values="all", extremes=False, clamp_quantile=0.98)

        if bch is not None and not bch.empty:
            chw = bch[bch["quarter"].isin(cols) & bch["cusip"].isin(rows_c)]
            val_w = chw.pivot_table(index="cusip", columns="quarter", values="change_pct", aggfunc="last").reindex(index=rows_c, columns=cols)
            act_w = chw.pivot_table(index="cusip", columns="quarter", values="action", aggfunc="last").reindex(index=rows_c, columns=cols)
            grid, text, tips = [], [], []
            for c in rows_c:
                g_, t_, p_ = [], [], []
                for q in cols:
                    a, x = act_w.loc[c, q], val_w.loc[c, q]
                    if pd.isna(a):
                        g_.append(None); t_.append(""); p_.append(None)
                    elif a == "New position":
                        g_.append(100.0); t_.append("New"); p_.append("<b>New position</b>")
                    elif a == "Sold out":
                        g_.append(-100.0); t_.append("Out"); p_.append("<b>Sold the whole position</b>")
                    elif a == "No change":
                        g_.append(0.0); t_.append(""); p_.append("No change in shares")
                    else:
                        g_.append(float(np.clip(x, -100, 100))); t_.append(f"{x:+.0f}")
                        p_.append(f"<b>{a} {x:+.1f}%</b> of shares")
                grid.append(g_); text.append(t_); tips.append(p_)
            st.markdown("**Buying and selling, quarter by quarter**")
            st.caption("Change in the number of shares held from the quarter before, in percent (stock splits are not "
                       "counted as purchases). Blue cells are purchases, orange cells are sales; \"New\" is a new "
                       "position and \"Out\" a stock sold completely.")
            d3.heatmap([names_c[c] for c in rows_c], cols, grid, text=text, tips=tips, center=0,
                       low_color=ORANGE, high_color=BLUE, legend_label="Change in shares",
                       legend_ticks=["Sold", "No change", "Bought"], missing_label="Not held", row_height=22,
                       show_values="all", extremes=False, clamp_quantile=0.9)

            # Held steadily ------------------------------------------------------------
            st.markdown("**Held steadily**")
            st.caption("Current holdings by how long the share count has gone without a sale. Coca-Cola and American "
                       f"Express shares have not changed since before {quarters[0]}, the first 13F in this data.")
            hs = bcur.sort_values(["trims", "quarters_held"], ascending=[True, False])
            st.dataframe(pd.DataFrame({
                "Company": hs["name"], "Held since": hs["held_since"], "Quarters held": hs["quarters_held"],
                "Times trimmed": hs["trims"].astype(int), "Times added to": hs["adds"].astype(int),
                "Shares unchanged since": hs["unchanged_since"],
                "Shares sold in total": [f"{x:.0f}%" if x else "None" for x in hs["total_trimmed_pct"]],
            }), hide_index=True, width="stretch", key="t_brk_steady")

            # Trims and sales log ---------------------------------------------------------
            st.markdown("**Every trim and sale**")
            sells = bch[bch["action"].isin(["Trimmed", "Sold out"])].sort_values("period", ascending=False)
            pick = st.selectbox("Company", ["All companies"] + sorted(sells["name"].unique()), key="brk_pick")
            if pick != "All companies":
                sells = sells[sells["name"] == pick]
            st.dataframe(pd.DataFrame({
                "Quarter": sells["quarter"], "Company": sells["name"], "Action": sells["action"],
                "Shares sold (%)": sells["change_pct"].round(1),
                "Shares before (M)": (sells["shares_before"] / 1e6).round(2),
                "Shares after (M)": (sells["shares_after"] / 1e6).round(2),
                "Approx. value sold ($B)": (-sells["est_value"] / 1e9).round(2),
            }), hide_index=True, width="stretch", key="t_brk_sells")
            st.caption("Approximate value sold uses the quarter-end price; the actual sale prices are not reported.")

# ---------------------------------------------------------------------------
# How we decide
# ---------------------------------------------------------------------------
with T_HOW:
    bands = "\n".join(f"| {lbl} | {'up to ' + format(u, '.0f') + '%' if np.isfinite(u) else 'above 115%'} | {m_:.0f}% |"
                      for u, lbl, m_ in config.BUFFETT_BANDS)
    st.markdown(f"""
### The four questions

Buffett asks whether a business is **good** (a durable competitive advantage), **soundly financed**,
**run for its owners**, and **sensibly priced**. The first three become yes-or-no tests on ten years of
10-K figures; the fourth becomes an intrinsic value estimate with a margin of safety.

### Tests for operating companies

| Group | Test | Passes when |
| --- | --- | --- |
| Moat | Return on equity | {config.ROE_MIN:.0f}% or more in 8 of 10 years |
| Moat | Return on invested capital | {config.ROIC_MIN:.0f}% or more in 8 of 10 years (after-tax operating profit / debt plus equity minus cash) |
| Moat | Gross margin | {config.GROSS_MARGIN_MIN:.0f}% or more, 10-year median (a sign of pricing power) |
| Moat | Net profit margin | {config.NET_MARGIN_MIN:.0f}% or more, 10-year median |
| Moat | Capital spending / net income | {config.CAPEX_TO_NI_MAX:.0f}% or less, 10-year median |
| Moat | Earnings consistency | EPS higher than 10 years ago and down in no more than {config.EPS_DOWN_YEARS_MAX} years |
| Financial strength | Years of earnings to repay debt | {config.DEBT_YEARS_MAX:.0f} or fewer |
| Financial strength | Debt / equity | {config.DEBT_TO_EQUITY_MAX} or less (negative equity fails) |
| Financial strength | Interest coverage | Operating income at least {config.INTEREST_COVER_MIN:.0f} times interest |
| Financial strength | Current ratio | {config.CURRENT_RATIO_MIN:.1f} or more |
| Management | Share count | Flat or falling over 10 years (up to {config.SHARE_GROWTH_MAX:.0f}% allowed) |
| Management | The $1 test | Market value rose at least $1 for each $1 of earnings kept over 5 years (1984 letter) |
| Management | Return on retained earnings | EPS growth / retained EPS over 5 years at least {config.RETAINED_RETURN_MIN:.0f}% |

**Banks and insurers** keep return on equity ({config.FIN_ROE_MIN:.0f}% or more), add return on assets
for banks ({config.BANK_ROA_MIN:.0f}% or more) and book value per share growth ({config.BOOK_GROWTH_MIN:.0f}% a
year or more), and drop the margin, capital-spending, and debt tests.

**Quality grade.** Strong: {config.QUALITY_STRONG}% or more of the applicable tests pass. Mixed:
{config.QUALITY_MIXED}% to {config.QUALITY_STRONG}%. Weak: below {config.QUALITY_MIXED}%.

### Intrinsic value

- **Owner earnings** (1986 letter): net income + depreciation and amortization - maintenance capital
  spending. Maintenance spending is not reported; by default spending up to the depreciation charge
  counts as maintenance and the rest as growth investment.
- **Discounted value:** the 3-year average owner earnings per share grows at the historical rate
  (the lower of owner-earnings and EPS growth, between {config.GROWTH_FLOOR:.0f}% and {config.GROWTH_CAP:.0f}%)
  for five years, fades to {config.TERMINAL_GROWTH:.0f}% by year 10, then grows at {config.TERMINAL_GROWTH:.0f}%
  forever, all discounted at {config.DISCOUNT_RATE:.0f}% a year. Bear and bull cases move the growth rate down
  and up by half (at least two points).
- **Banks and insurers:** justified price-to-book, (ROE - {config.TERMINAL_GROWTH:.0f}%) / ({config.DISCOUNT_RATE:.0f}% -
  {config.TERMINAL_GROWTH:.0f}%), times book value per share.
- **Price ratios** (P/E, P/B, earnings yield, Graham number) use the trailing twelve months' earnings and the
  latest balance sheet from the 10-Q reports filed since the 10-K, as quote services do; intrinsic value and the
  tests use the 10-K figures.
- **Cross-checks:** earnings yield against the 10-year Treasury, the Graham number
  (square root of {config.GRAHAM_MULTIPLE} x EPS x book value per share), price-to-book against the level
  return on equity justifies, and the equity-bond method from *Buffettology* (book value grows at ROE x
  share retained for 10 years, priced at the company's median P/E capped at {config.PE_CAP:.0f}).

### Margin of safety and the market

The buy-below price is intrinsic value minus a margin of safety that depends on the Buffett Indicator:

| Market reading | Buffett Indicator | Margin of safety |
| --- | --- | --- |
{bands}

### The verdict

| | Below buy-below price | Fair price | Expensive |
| --- | --- | --- | --- |
| Strong | Wonderful company at a good price | Wonderful company at a fair price | Wonderful company, wait for a better price |
| Mixed | Cheap, but is the moat real? | No clear edge | Pass: mixed quality, full price |
| Weak | Value trap risk | Pass: fails most tests | Pass: fails most tests |

### Benjamin Graham's tests (Graham view tab)

| Investor | Test | Passes when |
| --- | --- | --- |
| Defensive | Size | Annual sales of {big(config.GRAHAM_MIN_REVENUE)} or more |
| Defensive | Financial condition | Current ratio {config.GRAHAM_CURRENT_RATIO:.0f} or more and long-term debt no more than working capital (not for banks and insurers) |
| Defensive | Earnings stability | Profit in each of the last {config.GRAHAM_EARNINGS_YEARS} years |
| Defensive | Dividend record | Dividends paid in every year on file (Graham: {config.GRAHAM_DIVIDEND_YEARS} years) |
| Defensive | Earnings growth | 3-year average EPS up {config.GRAHAM_EPS_GROWTH:.0f}% or more over 10 years |
| Defensive | Price to earnings | Price at most {config.GRAHAM_PE_MAX:.0f} x average EPS of the last 3 years |
| Defensive | Price to assets | P/B at most {config.GRAHAM_PB_MAX}, or P/E x P/B at most {config.GRAHAM_PE_PB_MAX:g} |
| Enterprising | Financial condition | Current ratio {config.GRAHAM_ENT_CURRENT_RATIO} or more, debt at most 110% of working capital |
| Enterprising | Earnings stability | No loss in {config.GRAHAM_ENT_EARNINGS_YEARS} years |
| Enterprising | Dividend | Some current dividend |
| Enterprising | Earnings growth | EPS above 5 years earlier |
| Enterprising | Price | Under {config.GRAHAM_ENT_PRICE_TO_TANGIBLE:.0%} of net tangible assets per share |

**Value:** EPS x ({config.GRAHAM_BASE_PE} + 2g) x {config.GRAHAM_AAA_1962} / Aaa bond yield, buy below it less a
{config.GRAHAM_MOS:.0f}% margin of safety. **Net-net:** price at most two-thirds of current assets minus all liabilities.

### Berkshire Hathaway's position

The Verdict tab shows, for any company searched, what Berkshire's latest 13F filing reports: the shares, value
and percent of its portfolio if it holds the stock, whether it trimmed or added in the last
{config.BERKSHIRE_RECENT_QUARTERS} quarters, or when it sold out. It updates when a new 13F is filed (mid-February,
mid-May, mid-August, mid-November).

### Limits

Figures come from XBRL tags in 10-K filings; companies tag the same line differently, so a test may show
"not reported". One-time charges and buyback-driven negative equity can distort single years, which is
why most tests look at ten years. A verdict summarizes published rules of thumb; it is not advice to buy
or sell, and the thresholds can be changed in `config.py`.
""")

st.divider()
st.caption("Sources: [SEC EDGAR XBRL APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) "
           "(10-K financial statements), Public.com market data and Nasdaq quotes (prices and market value), and "
           "[FRED](https://fred.stlouisfed.org/) (Fed Z.1 corporate equities, GDP, S&P 500, 10-year Treasury). "
           "Charts use the IBM colorblind-safe palette.")


# ---------------------------------------------------------------------------
# Ask AI: a chat window docked at the bottom right (like the AFISE dashboard), answered by an
# NRP-hosted LLM. Skipped when build_site.py renders the static pages (its stand-in st has no popover).
# ---------------------------------------------------------------------------
if not os.environ.get("BUILDING_STATIC_SITE"):
    import html as _html
    import assistant
    st.markdown("""<style>
    /* launcher */
    .st-key-ai_fab { position: fixed; right: 24px; bottom: 22px; z-index: 1000; width: auto !important; }
    .st-key-ai_fab button[data-testid="stPopoverButton"], .st-key-ai_fab > div > div > button {
      border-radius: 999px; padding: 12px 20px; background: #0b57d0; color: #fff; border: 0;
      box-shadow: 0 6px 20px rgba(0,0,0,.45); font-weight: 600; font-size: 15px; }
    /* the window */
    div[data-baseweb="popover"]:has(.st-key-ai_head) { position: fixed !important; inset: auto 24px 84px auto !important;
      transform: none !important; z-index: 1001 !important; }
    div[data-testid="stPopoverBody"]:has(.st-key-ai_head) { width: min(440px, 94vw) !important; max-width: 94vw !important;
      height: min(660px, calc(100vh - 108px)) !important; max-height: none !important; padding: 0 !important;
      border-radius: 18px !important; overflow: hidden !important; display: flex !important; flex-direction: column;
      background: #1b1d22; border: 1px solid #34373e; box-shadow: 0 16px 48px rgba(0,0,0,.55); }
    /* one scroll only: the window is a fixed-height column and the conversation takes the space left */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stLayoutWrapper"] > .st-key-ai_log) { height: 100% !important;
      flex: 1 1 auto; min-height: 0; flex-wrap: nowrap !important; gap: 0 !important; }
    [data-testid="stLayoutWrapper"]:has(> .st-key-ai_log) { flex: 1 1 auto !important; min-height: 0 !important;
      height: auto !important; }
    .st-key-ai_log { height: 100% !important; overscroll-behavior: contain; }
    .st-key-ai_log > * { flex-shrink: 0 !important; }
    /* Streamlit pulls markdown up by 1rem to hide paragraph margins; we remove those margins, so undo it
       or the last line of every bubble is cut off */
    .st-key-ai_log [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important; }
    .st-key-ai_log { overflow-x: hidden !important; }   /* never squeeze messages; scroll instead */
    /* keep every character visible: wrap long words and numbers, let wide tables scroll sideways */
    .st-key-ai_log [data-testid="stChatMessage"], .st-key-ai_log [data-testid="stChatMessageContent"] {
      overflow-wrap: anywhere; word-break: break-word; min-width: 0; }
    .st-key-ai_log [data-testid="stChatMessageContent"] table { display: block; max-width: 100%; overflow-x: auto; }
    .st-key-ai_log [data-testid="stChatMessageContent"] pre { white-space: pre-wrap; }
    .st-key-ai_tools { position: relative; z-index: 2; background: #1b1d22; padding-bottom: 8px !important; }
    [data-testid="stLayoutWrapper"]:has(> .st-key-ai_log) { margin-top: 2px; }
    .st-key-ai_log { padding-top: 14px !important; padding-bottom: 14px !important; }
    /* header */
    .st-key-ai_head { background: #0b57d0; padding: 12px 16px; gap: 2px !important; }
    .st-key-ai_head p { margin: 0; color: #fff; }
    .ai-title { font-size: 16px; font-weight: 700; }
    .ai-sub { font-size: 12px; opacity: .85; }
    .st-key-ai_tools { padding: 8px 12px 0; }
    .st-key-ai_tools [data-baseweb="select"] > div { min-height: 34px; border-radius: 999px; font-size: 13px; }
    .st-key-ai_tools button { border-radius: 999px !important; min-height: 34px !important; font-size: 13px !important; }
    /* conversation */
    .st-key-ai_log { padding: 10px 12px !important; gap: 6px !important; scroll-behavior: smooth; }
    .st-key-ai_log [data-testid="stChatMessage"] { width: fit-content; max-width: 84%; padding: 9px 14px !important;
      border-radius: 20px; margin: 2px 0; line-height: 1.45; font-size: 14.5px; background: transparent; }
    .st-key-ai_log [data-testid="stChatMessage"] > div:first-child { display: none !important; }   /* no avatars */
    .st-key-ai_log [data-testid="stChatMessage"] p { margin: 0 0 6px; }
    .st-key-ai_log [data-testid="stChatMessage"] p:last-child { margin-bottom: 0; }
    .st-key-ai_log [data-testid="stChatMessage"]:has(.u-msg) { margin-left: auto; background: #0b57d0;
      border-bottom-right-radius: 6px; }
    .st-key-ai_log [data-testid="stChatMessage"]:has(.u-msg) * { color: #fff !important; }
    .st-key-ai_log [data-testid="stChatMessage"]:not(:has(.u-msg)) { background: #2d3038; border-bottom-left-radius: 6px; }
    .st-key-ai_log [data-testid="stChatMessage"] table { font-size: 12.5px; }
    .u-msg { display: none; }
    .ai-empty { text-align: center; color: #9aa0a6; padding: 34px 16px 10px; font-size: 13.5px; }
    .ai-empty .big { font-size: 34px; display: block; margin-bottom: 6px; }
    .ai-empty b { color: #e8eaed; font-size: 15px; }
    /* suggestion chips */
    .st-key-ai_hints { flex-direction: row !important; flex-wrap: wrap; gap: 6px !important; padding: 4px 12px 6px; }
    .st-key-ai_hints > div { width: auto !important; flex: 0 0 auto !important; }
    .st-key-ai_hints button { border-radius: 999px !important; font-size: 12.5px !important; padding: 2px 12px !important;
      min-height: 30px !important; background: #23324d !important; color: #c2d7ff !important; border: 1px solid #3b5584 !important; }
    /* composer */
    .st-key-ai_compose { padding: 6px 10px 10px; border-top: 1px solid #2d3038; }
    .st-key-ai_compose [data-testid="stChatInput"] { border-radius: 999px !important; }
    .st-key-ai_foot p { font-size: 11px; color: #80868b; text-align: center; margin: 0; padding: 0 0 8px; }
    </style>""", unsafe_allow_html=True)
    _token = ""
    try:
        _token = (st.secrets.get("NRP_LLM_TOKEN", "") or "").strip()
    except Exception:
        _token = ""
    _nm = str(v.get("name", ticker)) if "v" in dir() else ticker
    HINTS = {"Is it cheap?": f"Is {_nm} cheap or expensive by the dashboard's numbers?",
             "Tests it fails": f"Which Buffett tests does {_nm} fail, and why?",
             "Best quality": "Which watchlist companies pass the most Buffett tests?",
             "Most upside": "Which watchlist companies trade furthest below their base-case value?",
             "Berkshire owns?": f"Does Berkshire Hathaway own {_nm}, and how much?"}
    with st.container(key="ai_fab"):
        with st.popover("💬 Ask AI"):
            with st.container(key="ai_head"):
                st.markdown(f'<p class="ai-title">Buffett dashboard assistant</p><p class="ai-sub">{_html.escape(_nm)}'
                            f' · {_html.escape(str(v.get("price_date", "")))} · Esc to close</p>', unsafe_allow_html=True)
            if not _token:
                st.info("The chat is not set up yet: add NRP_LLM_TOKEN to the app's secrets.")
            else:
                @st.cache_data(ttl=3600, show_spinner="Checking which NRP models are working…")
                def _models(tk: str) -> list[str]:
                    return assistant.list_models(tk)
                try:
                    models = _models(_token)
                except Exception as exc:
                    models = []
                    st.error(f"Could not reach the NRP models ({type(exc).__name__}).")
                if models:
                    st.session_state.setdefault("chat", [])
                    pref = next((m for want in ("gemma4-12b", "gemma4-small", "gemma-small", "gemma", "gpt-oss")
                                 for m in models if m == want), models[0])
                    with st.container(key="ai_tools"):
                        c1, c2 = st.columns([3, 1.2], vertical_alignment="center", gap="small")
                        model = c1.selectbox("Model", models, index=models.index(pref), key="nrp_model",
                                             label_visibility="collapsed", help="NRP-hosted models running now")
                        if c2.button("✎ New chat", key="chat_clear", width="stretch"):
                            st.session_state["chat"] = []
                    try:
                        log = st.container(height=290, key="ai_log", autoscroll=True)
                    except TypeError:
                        log = st.container(height=290, key="ai_log")
                    if not st.session_state["chat"]:
                        log.markdown('<div class="ai-empty"><span class="big">💬</span><b>Hi! Ask me about the '
                                     'dashboard.</b><br>Buffett tests, intrinsic value, verdicts, the watchlist and '
                                     "Berkshire's holdings.<br><br><small>Answers come from NRP-hosted models and "
                                     'can be wrong. Not investment advice.</small></div>', unsafe_allow_html=True)
                    for m in st.session_state["chat"]:
                        log.chat_message(m["role"]).markdown(
                            ('<span class="u-msg"></span>' + _html.escape(m["content"])) if m["role"] == "user"
                            else m["content"], unsafe_allow_html=m["role"] == "user")
                    pending = None
                    if not st.session_state["chat"]:
                        with st.container(key="ai_hints", horizontal=True):
                            for i, h in enumerate(HINTS):
                                if st.button(h, key=f"hint_{i}"):
                                    pending = HINTS[h]
                    with st.container(key="ai_compose"):
                        q = st.chat_input("Message", key="chat_q") or pending
                    if q:
                        st.session_state["chat"].append({"role": "user", "content": q})
                        log.chat_message("user").markdown('<span class="u-msg"></span>' + _html.escape(q),
                                                          unsafe_allow_html=True)
                        ctx = assistant.context(valuation, checks, bcur, focus=ticker, focus_row=v,
                                                focus_checks=None, market_band=str(v.get("market_band", "")))
                        if ticker not in set(valuation["ticker"]) and len(ck):
                            ctx += "\n\nBuffett tests for " + ticker + ":\n" + ck.to_csv(index=False)
                        msgs = [{"role": "system", "content": assistant.SYSTEM + "\n\nDATA\n" + ctx}] + \
                               st.session_state["chat"][-10:]
                        with log.chat_message("assistant"):
                            try:
                                answer = st.write_stream(assistant.stream_chat(_token, model, msgs))
                            except Exception as exc:
                                answer = f"The model did not answer ({type(exc).__name__}). Try again or pick another model."
                                st.error(answer)
                        st.session_state["chat"].append({"role": "assistant", "content": str(answer)})
