"""End-to-end tests with fake SEC, Nasdaq, and FRED responses (no network)."""

import json
import shutil

import numpy as np
import pandas as pd
import pytest

import buffett
import collect_fundamentals
import collect_market
import collect_prices
import config
import notify
import process
import sec
from tests import fake_data as fake

WATCH = {"GOOD": "Good Co", "WEAK": "Weak Co", "SPLT": "Split Co", "BANK": "Bank Co", "MILS": "Millions Co"}
SIC = {"GOOD": 2080, "WEAK": 3711, "SPLT": 3571, "BANK": 6021, "MILS": 5812}


def facts_for(ticker):
    if ticker == "GOOD":
        return fake.companyfacts(fake.wonderful())
    if ticker == "WEAK":
        return fake.companyfacts(fake.weak())
    if ticker == "SPLT":                        # a 4-for-1 split in 2020, older filings not restated
        return fake.companyfacts(fake.wonderful(), split=(2020, 4.0))
    if ticker == "BANK":
        return fake.companyfacts(fake.bank())
    v = fake.wonderful()                        # share counts tagged in millions by mistake
    v["shares_diluted"] = [s / 1e6 for s in v["shares_diluted"]]
    return fake.companyfacts(v)


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    shutil.rmtree(config.DATA_DIR, ignore_errors=True)
    config.DATA_DIR.mkdir(parents=True)
    monkeypatch.setattr(config, "WATCHLIST", WATCH)
    monkeypatch.setattr(notify, "STATE_FILE", tmp_path / "before.json")
    for k in ("EMAIL_API_URL", "EMAIL_SOURCE", "EMAIL_TO", "SMTP_USERNAME", "SMTP_PASSWORD",
              "GITHUB_STEP_SUMMARY", "NOTIFY_EVERY_RUN"):
        monkeypatch.delenv(k, raising=False)
    calls = {"facts": 0}
    ciks = {1000 + i: t for i, t in enumerate(WATCH)}

    def get_json(url):
        if url == config.SEC_TICKERS_URL:
            return fake.tickers(WATCH)
        cik = int(url.split("CIK")[1].split(".")[0])
        t = ciks[cik]
        if "submissions" in url:
            return fake.submissions(SIC[t])
        calls["facts"] += 1
        return facts_for(t)

    monkeypatch.setattr(collect_fundamentals, "get_json", get_json)
    monkeypatch.setattr(collect_prices, "fetch_history", lambda sym, start: fake.nasdaq(80.0 if sym == "GOOD" else 40.0))
    monkeypatch.setattr(collect_prices, "fetch_market_cap", lambda sym: 1e11)
    monkeypatch.setattr(collect_prices, "fetch_quote", lambda sym: None)
    monkeypatch.setattr(collect_prices.time, "sleep", lambda s: None)
    monkeypatch.setattr(collect_market, "fetch_series", fake.fred)
    monkeypatch.setattr(collect_market.time, "sleep", lambda s: None)
    return calls


def run_all():
    assert collect_fundamentals.main() == 0
    assert collect_prices.main() == 0
    assert collect_market.main() == 0
    assert process.main() == 0


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------
def test_extract_annual_keeps_full_years_and_latest_restatement():
    df = sec.extract_annual("GOOD", fake.companyfacts(fake.wonderful()), 2014)
    ni = df[df["concept"] == "net_income"]
    assert len(ni) == len(fake.YEARS)                       # one row per year: quarter dropped, restatement kept once
    first = ni[ni["end"] == "2015-12-31"].iloc[0]
    assert first["value"] == pytest.approx(fake.wonderful()["net_income"][0] * 1.01)   # restated value wins
    assert set(df["form"]) == {"10-K"}


def test_fundamentals_skip_companies_without_a_new_10k(setup):
    assert collect_fundamentals.main() == 0
    first = setup["facts"]
    assert first == len(WATCH)
    assert collect_fundamentals.main() == 0
    assert setup["facts"] == first                          # nothing downloaded again
    c = pd.read_csv(config.COMPANIES_FILE)
    assert c.set_index("ticker").loc["BANK", "financial_type"] == "bank"


def test_sec_requires_a_user_agent(monkeypatch):
    monkeypatch.setattr(config, "SEC_USER_AGENT", "")
    with pytest.raises(RuntimeError, match="SEC_USER_AGENT"):
        sec.headers()


def test_nasdaq_prices_parse_and_weekly():
    df = collect_prices.parse_history("GOOD", fake.nasdaq(80.0))
    assert df["date"].is_monotonic_increasing and df["close"].iloc[0] == pytest.approx(80.0, rel=0.01)
    w = collect_prices.weekly(df)
    assert w["date"].dt.dayofweek.max() <= 4 and len(w) < len(df) / 4
    with pytest.raises(RuntimeError):
        collect_prices.parse_history("X", {"data": None})


def test_quote_parsing_and_latest_price():
    q = collect_prices.parse_quote("$95.70", "Dec 7, 2026 12:35 PM ET", "Open")
    assert q == {"price": 95.70, "date": "2026-12-07", "time": "12:35 PM ET", "status": "Open"}
    assert collect_prices.parse_quote("$1,203.50", "Dec 4, 2026", "Closed")["price"] == 1203.50
    assert collect_prices.parse_quote("N/A", "Dec 4, 2026", "Closed") is None
    daily = collect_prices.parse_history("GOOD", fake.nasdaq(80.0, end="2026-12-04"))
    # During the day the last trade is newer than the last close: use it.
    now = collect_prices.latest_price(daily, q)
    assert now["close"] == 95.70 and now["source"] == "last trade" and now["as_of"] == "2026-12-07 12:35 PM ET"
    # When the quote is the same day as the close, the official close wins.
    same = collect_prices.latest_price(daily, collect_prices.parse_quote("$1.00", "Dec 4, 2026", "Closed"))
    assert same["source"] == "close" and same["close"] == pytest.approx(daily["close"].iloc[-1])
    assert collect_prices.latest_price(daily, None)["as_of"] == "2026-12-04 close"


def test_intraday_price_flows_into_the_valuation(monkeypatch):
    monkeypatch.setattr(collect_prices, "fetch_quote",
                        lambda sym: collect_prices.parse_quote("$42.00", "Dec 7, 2026 12:35 PM ET", "Open"))
    run_all()
    v = pd.read_csv(config.VALUATION_FILE).set_index("ticker").loc["GOOD"]
    assert v["price"] == 42.0 and v["price_date"] == "2026-12-07 12:35 PM ET"


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------
def test_splits_and_share_scaling_are_fixed():
    run_all()
    a = pd.read_csv(config.ANNUAL_FILE)
    good = a[a.ticker == "GOOD"].reset_index(drop=True)
    split = a[a.ticker == "SPLT"].reset_index(drop=True)
    # After adjustment the split company matches the unsplit one exactly.
    assert np.allclose(split["shares"], good["shares"], rtol=1e-4)
    assert np.allclose(split["eps"], good["eps"], rtol=1e-4)
    assert split["split_factor"].iloc[0] == 4 and split["split_factor"].iloc[-1] == 1
    mils = a[a.ticker == "MILS"].reset_index(drop=True)
    assert np.allclose(mils["shares"], good["shares"], rtol=1e-4)


def test_ratios():
    run_all()
    g = pd.read_csv(config.ANNUAL_FILE).query("ticker == 'GOOD'").iloc[-1]
    assert g["gross_margin"] == pytest.approx(60.0, rel=1e-3)
    assert g["net_margin"] == pytest.approx(22.0, rel=0.02)
    assert g["interest_cover"] == pytest.approx(30.0, rel=1e-3)
    assert g["debt_years"] == pytest.approx(1.0, rel=0.02)
    assert g["capex_to_ni"] == pytest.approx(100 * 0.03 / 0.22, rel=0.02)


def test_market_reading_sets_margin_of_safety():
    run_all()
    now = pd.read_csv(config.MARKET_NOW_FILE).iloc[0]
    assert now["basis"] == "estimate" and now["buffett_pct"] > 115
    assert now["band"] == "Significantly overvalued" and now["margin_of_safety"] == 35


# ---------------------------------------------------------------------------
# Buffett tests, valuation, verdict
# ---------------------------------------------------------------------------
def test_wonderful_weak_and_bank_grades():
    run_all()
    v = pd.read_csv(config.VALUATION_FILE).set_index("ticker")
    c = pd.read_csv(config.CHECKS_FILE)
    assert v.loc["GOOD", "quality_grade"] == "Strong"
    assert v.loc["WEAK", "quality_grade"] == "Weak"
    assert v.loc["BANK", "method"] == "Justified price-to-book"
    bank_keys = set(c[c.ticker == "BANK"]["key"])
    assert {"roa", "book_growth"} <= bank_keys and "gross_margin" not in bank_keys
    weak = c[c.ticker == "WEAK"].set_index("key")
    assert not weak.loc["shares", "passed"] and not weak.loc["debt_to_equity", "passed"]


def test_dcf_matches_closed_form_and_justified_pb():
    # Constant growth equal to the terminal rate: value = base x (1 + g) / (r - g).
    assert buffett.dcf_per_share(1.0, 3.0, 10.0, 3.0) == pytest.approx(1.03 / 0.07, rel=1e-9)
    assert buffett.justified_pb(17.0, 10.0, 3.0) == pytest.approx(2.0)
    assert buffett.dcf_per_share(1.0, 12.0) > buffett.dcf_per_share(1.0, 6.0) > buffett.dcf_per_share(1.0, 0.0)


def test_buy_below_uses_market_margin_of_safety():
    run_all()
    v = pd.read_csv(config.VALUATION_FILE).set_index("ticker").loc["GOOD"]
    assert v["buy_below"] == pytest.approx(v["iv_base"] * 0.65, rel=1e-4)
    assert v["iv_bear"] < v["iv_base"] < v["iv_bull"]


@pytest.mark.parametrize("grade, vgrade, expected", [
    ("Strong", "Below buy-below price", "Wonderful company at a good price"),
    ("Strong", "Expensive", "Wonderful company, wait for a better price"),
    ("Weak", "Below buy-below price", "Value trap risk"),
    ("Not enough data", "Fair price", "Not enough data"),
])
def test_verdict_matrix(grade, vgrade, expected):
    assert buffett.verdict(grade, vgrade)[0] == expected


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
def test_alerts_on_buy_below_cross_and_verdict_change():
    run_all()
    after = notify.current_state()
    before = json.loads(json.dumps(after))
    good = before["companies"]["GOOD"]
    good["price"] = good["buy_below"] * 1.2                 # was above its buy-below price
    good["verdict"] = "Something else"
    after["companies"]["GOOD"]["price"] = after["companies"]["GOOD"]["buy_below"] * 0.9
    lines = notify.describe(before, after)
    assert any("fell below its buy-below price" in l for l in lines)
    assert any("verdict changed" in l for l in lines)
    assert notify.build_alert(after, after, []) is None     # nothing changed: no email
    subject, body = notify.build_alert(before, after, [])
    assert subject == "Buffett dashboard: 2 alerts" and "not investment advice" in body


def test_failed_step_sends_an_email(capsys):
    run_all()
    s = notify.current_state()
    subject, body = notify.build_alert(s, s, ["Nasdaq prices"])
    assert subject == "Buffett dashboard: 1 step failed" and "Nasdaq prices" in body


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
def test_dashboard_renders_every_tab():
    from streamlit.testing.v1 import AppTest
    run_all()
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=90).run()
    assert not at.exception, at.exception
    assert [t.label for t in at.tabs] == ["Verdict", "Moat", "Financial strength", "Management", "Valuation",
                                          "Graham view", "Damodaran view", "Market", "Watchlist",
                                          "Berkshire portfolio", "How we decide"]
    assert at.metric[0].label == "Share price"
    assert any("Three schools of value" in m.value for m in at.markdown)
    assert any("Berkshire Hathaway's position" in m.value for m in at.markdown)
    assert any(m.value.startswith("Passes ") and "defensive tests" in m.value for m in at.markdown)
    assert any(m.value.startswith("**The story.**") for m in at.markdown)
    at.selectbox[0].set_value("BANK").run()
    assert not at.exception, at.exception
    assert any("return on equity and the cost of equity" in m.value for m in at.markdown)


def test_test_email_is_sent_even_without_changes(monkeypatch):
    run_all()
    s = notify.current_state()
    monkeypatch.setenv("NOTIFY_TEST", "true")
    subject, body = notify.build_alert(s, s, [])
    assert subject == "Buffett dashboard: test email" and "This is a test" in body


def test_daily_summary_after_the_close(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    run_all()
    s = notify.current_state()
    ny = ZoneInfo("America/New_York")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert notify.is_daily_summary_run(datetime(2026, 12, 7, 16, 41, tzinfo=ny))        # Monday, after the close
    assert not notify.is_daily_summary_run(datetime(2026, 12, 7, 12, 40, tzinfo=ny))    # midday run
    assert not notify.is_daily_summary_run(datetime(2026, 12, 5, 16, 41, tzinfo=ny))    # Saturday
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("RUN_TRIGGER", "outside-timer")                                  # cron-job.org
    assert notify.is_daily_summary_run(datetime(2026, 12, 7, 16, 36, tzinfo=ny))
    monkeypatch.setenv("RUN_TRIGGER", "manual")                                         # Run workflow button
    assert not notify.is_daily_summary_run(datetime(2026, 12, 7, 16, 36, tzinfo=ny))
    monkeypatch.setattr(notify, "is_daily_summary_run", lambda now=None: True)
    subject, body = notify.build_alert(s, s, [])
    assert subject.startswith("Buffett dashboard: daily summary") and "No alerts today" in body
    assert "Watchlist verdicts today:" in body
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(notify, "is_daily_summary_run", lambda now=None: False)
    assert notify.build_alert(s, s, []) is None                                         # quiet midday run: no email


# ---------------------------------------------------------------------------
# Latest figures (10-Q), Graham, debt
# ---------------------------------------------------------------------------
def _q_rows(concept, entries):
    return [{"ticker": "X", "concept": f"q_{concept}", "tag": "T", "rank": 0, "start": a, "end": b, "value": v,
             "filed": f, "form": form} for a, b, v, f, form in entries]


def test_trailing_twelve_months_and_latest_book():
    rows = _q_rows("net_income", [
        ("2025-01-01", "2025-12-31", 100.0, "2026-02-10", "10-K"),
        ("2025-01-01", "2025-09-30", 70.0, "2026-10-30", "10-Q"),     # prior year to date (comparative)
        ("2026-01-01", "2026-09-30", 90.0, "2026-10-30", "10-Q"),
        ("2026-07-01", "2026-09-30", 32.0, "2026-10-30", "10-Q")])
    rows += _q_rows("eps_diluted", [
        ("2025-01-01", "2025-12-31", 1.00, "2026-02-10", "10-K"),
        ("2025-01-01", "2025-09-30", 0.70, "2026-10-30", "10-Q"),
        ("2026-01-01", "2026-09-30", 0.92, "2026-10-30", "10-Q")])
    rows += _q_rows("shares_diluted", [("2026-07-01", "2026-09-30", 99.0, "2026-10-30", "10-Q")])
    rows += [{"ticker": "X", "concept": "q_equity", "tag": "StockholdersEquity", "rank": 0, "start": "",
              "end": e, "value": v, "filed": "2026-10-30", "form": "10-Q"} for e, v in
             (("2025-12-31", 500.0), ("2026-09-30", 594.0))]
    rows += [{"ticker": "X", "concept": "q_goodwill", "tag": "Goodwill", "rank": 0, "start": "", "end": "2026-09-30",
              "value": 99.0, "filed": "2026-10-30", "form": "10-Q"}]
    facts = pd.DataFrame(rows)
    assert process.trailing_twelve_months(facts, "net_income")[0] == pytest.approx(120.0)
    d = pd.DataFrame({"fy_end": [pd.Timestamp("2025-12-31")], "fiscal_year": [2025], "shares": [100.0],
                      "shares_estimated": [False], "split_since_annual": [1.0]})
    r = process.recent_figures(facts, d)
    assert r["ttm_eps"] == pytest.approx(1.22)              # 1.00 + 0.92 - 0.70, the sum of reported EPS
    assert r["ttm_end"] == "2026-09-30" and r["ttm_basis"] == "trailing 12 months"
    assert r["bvps_now"] == pytest.approx(6.0) and r["tangible_bvps_now"] == pytest.approx(5.0)


def test_split_after_the_10k_is_found():
    facts = pd.DataFrame(_q_rows("shares_diluted", [("2026-07-01", "2026-09-30", 400.0, "2026-10-30", "10-Q")]))
    ratio, shares = process.split_since_annual(facts, 100.0)
    assert ratio == 4.0 and shares == 400.0
    assert process.split_since_annual(facts, 390.0) == (1.0, 400.0)


def test_price_ratios_use_the_latest_figures():
    run_all()
    annual = pd.read_csv(config.ANNUAL_FILE)
    d = annual[annual["ticker"] == "GOOD"].reset_index(drop=True)
    plain = buffett.value_company(d, "operating", 100.0, 25, 4.5)
    newer = buffett.value_company(d, "operating", 100.0, 25, 4.5,
                                  recent={"ttm_eps": 5.0, "ttm_end": "2026-09-30", "ttm_basis": "trailing 12 months",
                                          "bvps_now": 20.0, "book_end": "2026-09-30"})
    assert newer["pe_now"] == pytest.approx(20.0) and newer["pb_now"] == pytest.approx(5.0)
    assert newer["iv_base"] == pytest.approx(plain["iv_base"])          # value still from the 10-K
    assert "trailing 12 months" in newer["eps_basis"]


def test_graham_tests_and_verdict():
    import graham
    run_all()
    annual = pd.read_csv(config.ANNUAL_FILE)
    good = annual[annual["ticker"] == "GOOD"].reset_index(drop=True)
    mkt = pd.read_csv(config.MARKET_NOW_FILE)
    assert mkt["aaa_yield"].iloc[0] == pytest.approx(5.40)
    tests, row = graham.assess(good, "operating", 1e6, None, mkt)          # absurd price: fails price tests
    keys = {t.key: t.passed for t in tests}
    assert keys["size"] and keys["stability"] and keys["dividends"] and keys["growth"]
    assert keys["pe"] is False and row["gr_def_total"] == 7
    eps = good["eps"].iloc[-1]
    g = row["gr_growth"]
    assert row["gr_value"] == pytest.approx(eps * (8.5 + 2 * g) * 4.4 / 5.40)
    cheap = graham.assess(good, "operating", 0.5 * good["bvps"].iloc[-1], None, mkt)[1]
    assert cheap["gr_verdict"] != row["gr_verdict"]
    weak = annual[annual["ticker"] == "WEAK"].reset_index(drop=True)
    assert graham.assess(weak, "operating", 10.0, None, mkt)[1]["gr_tone"] == "orange"


def test_debt_tags_are_not_counted_twice():
    base = pd.DataFrame({"fy_end": pd.to_datetime(["2024-12-31", "2025-12-31"]), "fiscal_year": [2024, 2025],
                         "net_income": [10.0, 10.0], "eps_diluted": [1.0, 1.0], "shares_diluted": [10.0, 10.0],
                         "long_term_debt_total": [50.0, 50.0],
                         "long_term_debt_total_tag": ["DebtLongtermAndShorttermCombinedAmount"] * 2,
                         "short_term_borrowings": [5.0, 5.0], "interest_expense": [2.0, 2.0],
                         **{c: [np.nan, np.nan] for c in process.BASE_COLUMNS
                            if c not in ("net_income", "eps_diluted", "shares_diluted", "long_term_debt_total",
                                         "short_term_borrowings", "interest_expense")}})
    d = process.derive(base, None)
    assert d["total_debt"].iloc[-1] == pytest.approx(50.0)               # already includes short-term debt
    base["interest_expense"] = [40.0, 40.0]                              # 80% interest: a fragment of the debt
    assert process.derive(base, None)["total_debt"].isna().all()
