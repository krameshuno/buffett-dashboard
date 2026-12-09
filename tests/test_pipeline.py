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
                                          "Damodaran view", "Market", "Watchlist", "Berkshire portfolio",
                                          "How we decide"]
    assert at.metric[0].label == "Share price"
    assert any("Two schools of value" in m.value for m in at.markdown)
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
