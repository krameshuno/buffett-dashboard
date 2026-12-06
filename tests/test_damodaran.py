"""Damodaran-style valuation: his published inputs, the cash-flow model, and the decision rule."""

import io

import numpy as np
import pandas as pd
import pytest

import collect_damodaran
import damodaran


def base_story(**kw):
    s = {"kind": "industrial", "revenue": 100e9, "growth": 0.0, "margin_now": 20.0, "margin_target": 20.0,
         "tax_effective": 25.0, "sales_to_capital": 2.0, "wacc": 8.0, "wacc_mature": 8.0, "terminal_growth": 0.0,
         "roic_terminal": None, "debt": 10e9, "cash": 5e9, "shares": 1e9, "price": 100.0}
    s.update(kw)
    return s


def test_parse_erp_reads_his_headline_and_treasury_rate():
    html = ("<p>Implied ERP on <b>December 1, 2026</b>= 4.62% (Trailing 12 month, with adjusted payout); "
            "5.10% (Trailing 12 month cash yield)... (with the US treasury rate at 4.96%)</p>")
    assert collect_damodaran.parse_erp(html) == {"date": "2026-12-01", "erp": 4.62, "riskfree": 4.96}
    assert collect_damodaran.parse_erp("<p>no estimate here</p>") is None


def test_rating_table_accepts_moodys_first_labels(monkeypatch):
    rows = [["If interest coverage ratio is", None, None, None],
            [">", "≤ to", "Rating is", "Spread is"]]
    bands = [(8.5, 100000, "Aaa/AAA", 0.0059), (6.5, 8.5, "Aa2/AA", 0.0070), (5.5, 6.5, "A1/A+", 0.0092),
             (4.25, 5.5, "A2/A", 0.0103), (3, 4.25, "A3/A-", 0.0119), (2.5, 3, "Baa2/BBB", 0.0159),
             (2.25, 2.5, "Ba1/BB+", 0.0226), (2, 2.25, "Ba2/BB", 0.0258), (1.75, 2, "B1/B+", 0.0329),
             (1.5, 1.75, "B2/B", 0.0409), (1.25, 1.5, "B3/B-", 0.0573), (-100000, 1.25, "Caa/CCC", 0.0866)]
    rows += [list(b) for b in bands] + [[None] * 4, ["Smaller firms", None, None, None], [12.5, 100000, "Aaa/AAA", 0.0059]]
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, header=False, index=False)
    monkeypatch.setattr(collect_damodaran, "fetch", lambda url: buf.getvalue())
    tab = collect_damodaran.rating_table()
    assert len(tab) == 12                                   # stops before the small-firm table
    assert tab.iloc[0]["rating"] == "AAA" and tab.iloc[0]["spread"] == pytest.approx(0.59)
    assert damodaran.synthetic_rating(4.0, {"ratings": tab}) == ("A-", pytest.approx(1.19))
    assert damodaran.synthetic_rating(float("nan"), {"ratings": None})[0] == "AAA"   # fallback table


def test_fcff_without_growth_is_a_perpetuity():
    s = base_story()
    v = damodaran.fcff_value(s)
    nopat = 100e9 * 0.20 * 0.75
    assert v["operations"] == pytest.approx(nopat / 0.08, rel=1e-9)
    assert v["value_per_share"] == pytest.approx((nopat / 0.08 - 10e9 + 5e9) / 1e9, rel=1e-9)
    assert (v["table"]["reinvestment"] == 0).all()


def test_growth_costs_reinvestment_and_a_lasting_edge_adds_value():
    s = base_story(growth=8.0, terminal_growth=3.0)
    v = damodaran.fcff_value(s)
    t = v["table"]
    assert t.loc[0, "reinvestment"] == pytest.approx(100e9 * 0.08 / 2.0)
    assert t["growth"].iloc[-1] == pytest.approx(3.0)        # fades to the terminal rate by year 10
    assert v["terminal_roic"] == pytest.approx(8.0)          # default: earns its cost of capital
    moat = damodaran.fcff_value({**s, "roic_terminal": 30.0})
    assert moat["value_per_share"] > v["value_per_share"]


def test_bank_earning_its_cost_of_equity_is_worth_book():
    s = {"kind": "bank", "book_equity": 50e9, "roe": 10.0, "cost_of_equity": 10.0, "payout": 40.0, "shares": 1e9}
    assert damodaran.excess_return_value(s)["value_per_share"] == pytest.approx(50.0)
    assert damodaran.excess_return_value({**s, "roe": 15.0})["value_per_share"] > 50.0


@pytest.mark.parametrize("price, label", [(70, "Undervalued: buy"), (95, "Modestly undervalued: lean buy"),
                                          (110, "Fairly valued: no edge"), (140, "Overvalued: pass")])
def test_decision_rule_uses_the_simulated_range(price, label):
    values = np.linspace(50, 150, 1001)                      # p25 75, p50 100, p75 125
    assert damodaran.verdict(price, values, 100.0)["label"] == label


def test_negative_equity_story_keeps_its_range():
    v = damodaran.verdict(10.0, np.linspace(-20, 5, 500), -3.0)
    assert v["label"] == "Equity worth nothing on this story"
    assert v["pct_above"] == 0 and v["p10"] < 0 < v["p90"]
    assert damodaran.money(-25.774) == "-$25.77"
