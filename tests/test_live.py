"""The search box: any SEC-listed ticker analyzed live (network faked at the requests level)."""

import json

import pandas as pd
import pytest
import requests

import config
import live
from tests import fake_data as fake
from tests.test_pipeline import WATCH, run_all, setup  # noqa: F401  (reuse the pipeline fixture)

EXTRA = {"NEWC": (9001, "NEW COMPANY INC", fake.wonderful()), "FUND": (9002, "SOME ETF TRUST", None)}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status
        self.text = json.dumps(payload)

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def fake_get(url, *args, **kwargs):
    for t, (cik, name, values) in EXTRA.items():
        if f"CIK{cik:010d}" in url:
            if "submissions" in url:
                return FakeResponse(fake.submissions(2080))
            return FakeResponse({"facts": {"us-gaap": {}, "dei": {}}} if values is None else fake.companyfacts(values))
        if f"/quote/{t}/historical" in url:
            return FakeResponse(fake.nasdaq(60.0))
        if f"/quote/{t}/summary" in url:
            return FakeResponse({"data": {"summaryData": {"MarketCap": {"value": "100,000,000,000"}}}})
    return FakeResponse({}, 404)


@pytest.fixture
def network(monkeypatch):
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "request", lambda method, url, **kw: fake_get(url, **kw))
    run_all()
    listing = pd.read_csv(config.SEC_TICKERS_FILE)
    extra = pd.DataFrame([{"ticker": t, "cik": c, "name": n} for t, (c, n, _) in EXTRA.items()])
    pd.concat([listing, extra]).to_csv(config.SEC_TICKERS_FILE, index=False)
    return pd.read_csv(config.SEC_TICKERS_FILE)


def test_live_analysis_matches_the_pipeline(network):
    market_now = pd.read_csv(config.MARKET_NOW_FILE)
    res = live.analyze("newc", market_now, network)
    v = res["valuation"]
    assert v["ticker"] == "NEWC" and v["name"] == "New Company Inc"
    assert v["quality_grade"] == "Strong" and v["mos"] == 35
    assert len(res["checks"]) == 13 and len(res["annual"]) == len(fake.YEARS)
    # Same figures as the identical watchlist company GOOD, apart from price.
    good = pd.read_csv(config.VALUATION_FILE).set_index("ticker").loc["GOOD"]
    assert v["iv_base"] == pytest.approx(good["iv_base"], rel=1e-3)


def test_live_explains_what_it_cannot_cover(network):
    with pytest.raises(live.NotCovered, match="not in the SEC's list"):
        live.analyze("ZZZZ", None, network)
    with pytest.raises(live.NotCovered, match="no annual 10-K figures"):
        live.analyze("FUND", None, network)


def test_dashboard_search(network):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=90).run()
    assert not at.exception, at.exception
    box = at.selectbox[0]
    tickers = [o.split(" · ")[0] for o in box.options]
    assert "NEWC" in tickers and set(tickers[:len(WATCH)]) == set(WATCH)       # watchlist first
    box.set_value("NEWC").run()
    assert not at.exception, at.exception
    assert any("not on the daily watchlist" in i.value for i in at.info)
    assert at.metric[0].label == "Share price"
    at.selectbox[0].set_value("FUND").run()
    assert not at.exception, at.exception
    assert any("Could not analyze FUND" in w.value for w in at.warning)
