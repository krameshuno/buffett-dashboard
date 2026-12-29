"""Berkshire Hathaway's 13F portfolio: parsing, amendments, splits, trims (no network)."""

import pandas as pd
import pytest

import berkshire
import collect_berkshire
import config
from tests.test_pipeline import WATCH, run_all, setup  # noqa: F401  (reuse the pipeline fixture)

NS = 'xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable"'


def info_table(rows):
    """rows: (issuer, class, cusip, value, shares, manager) -> 13F information table XML."""
    body = "".join(f"""<infoTable><nameOfIssuer>{i}</nameOfIssuer><titleOfClass>{c}</titleOfClass><cusip>{u}</cusip>
      <value>{v}</value><shrsOrPrnAmt><sshPrnamt>{s}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
      <investmentDiscretion>DFND</investmentDiscretion><otherManager>{m}</otherManager></infoTable>"""
                   for i, c, u, v, s, m in rows)
    return f'<?xml version="1.0"?><informationTable {NS}>{body}</informationTable>'


PRIMARY = '<edgarSubmission><coverPage><amendmentInfo><amendmentType>{}</amendmentType></amendmentInfo></coverPage></edgarSubmission>'

# Four quarters. KO never changes; AAPL splits 4-for-1 in Q3 and is trimmed 10% in Q4; BAC is
# sold out in Q4; CB is kept confidential in the Q2 original and disclosed by amendment.
# Values before 2023 are in thousands of dollars.
FILINGS = [
    # accession, form, period, filed, amendment type, rows
    ("A1", "13F-HR", "2022-03-31", "2022-05-16", "", [
        ("COCA COLA CO", "COM", "191216100", 24800000, 400000000, "4"),
        ("APPLE INC", "COM", "037833100", 2000000, 10000000, "4"),
        ("APPLE INC", "COM", "037833100", 1000000, 5000000, "5"),            # second subsidiary, same stock
        ("BANK OF AMERICA CORP", "COM", "060505104", 4000000, 100000000, "4")]),
    ("A2", "13F-HR", "2022-06-30", "2022-08-15", "", [
        ("COCA COLA CO", "COM", "191216100", 25000000, 400000000, "4"),
        ("APPLE INC", "COM", "037833100", 3300000, 15000000, "4"),
        ("BANK OF AMERICA CORP", "COM", "060505104", 3900000, 100000000, "4")]),
    ("A2A", "13F-HR/A", "2022-06-30", "2022-11-14", "NEW HOLDINGS", [
        ("CHUBB LIMITED", "COM", "H1467J104", 500000, 2500000, "4")]),
    ("A3", "13F-HR", "2022-09-30", "2022-11-14", "", [
        ("COCA COLA CO", "COM", "191216100", 22000000, 400000000, "4"),
        ("APPLE INC", "COM", "037833100", 3300000, 60000000, "4"),           # 4-for-1 split, price / 4
        ("BANK OF AMERICA CORP", "COM", "060505104", 3500000, 100000000, "4"),
        ("CHUBB LIMITED", "COM", "H1467J104", 500000, 2500000, "4")]),
    ("A4", "13F-HR", "2022-12-31", "2023-02-14", "", [                       # whole dollars from 2023
        ("COCA COLA CO", "COM", "191216100", 25000000000, 400000000, "4"),
        ("APPLE INC", "COM", "037833100", 3240000000, 54000000, "4"),
        ("CHUBB LIMITED", "COM", "H1467J104", 600000000, 3000000, "4")]),
]


@pytest.fixture
def fake_sec(monkeypatch):
    subs = {"filings": {"recent": {"form": [f[1] for f in FILINGS][::-1],
                                   "accessionNumber": [f[0] for f in FILINGS][::-1],
                                   "reportDate": [f[2] for f in FILINGS][::-1],
                                   "filingDate": [f[3] for f in FILINGS][::-1]}, "files": []}}
    by_folder = {f[0]: f for f in FILINGS}

    def get_json(url):
        if "submissions" in url:
            return subs
        accn = url.rstrip("/").split("/")[-2]
        return {"directory": {"item": [{"name": "primary_doc.xml"}, {"name": "table.xml"}]}} if accn in by_folder else {}

    def get_text(url):
        accn = url.split("/")[-2]
        f = by_folder[accn]
        return PRIMARY.format(f[4]) if url.endswith("primary_doc.xml") else info_table(f[5])

    monkeypatch.setattr(collect_berkshire, "get_json", get_json)
    monkeypatch.setattr(collect_berkshire, "get_text", get_text)
    monkeypatch.setattr(collect_berkshire, "openfigi_tickers", lambda cusips: {"037833100": "AAPL", "191216100": "KO"})


def test_parse_info_table_handles_namespaces():
    rows = collect_berkshire.parse_info_table(info_table(FILINGS[0][5]))
    assert len(rows) == 4 and rows[0]["cusip"] == "191216100" and rows[0]["shares"] == 400000000


def add_to_listing(rows):
    listing = pd.read_csv(config.SEC_TICKERS_FILE)
    pd.concat([listing, pd.DataFrame(rows, columns=["ticker", "cik", "name"])]).to_csv(config.SEC_TICKERS_FILE, index=False)


def test_collect_and_analyze(fake_sec):
    run_all()                                                # SEC ticker list for the name fallback
    add_to_listing([("BAC", 70858, "BANK OF AMERICA CORP /DE/")])
    assert collect_berkshire.main() == 0
    raw = pd.read_csv(config.BERKSHIRE_RAW_FILE, dtype={"cusip": str})
    q1_apple = raw[(raw.accession == "A1") & (raw.cusip == "037833100")].iloc[0]
    assert q1_apple["shares"] == 15000000 and q1_apple["value"] == 3e9          # subsidiaries added; thousands -> dollars
    assert collect_berkshire.main() == 0                     # second run: nothing new to read
    tick = pd.read_csv(config.CUSIP_TICKERS_FILE, dtype={"cusip": str}).set_index("cusip")["ticker"].to_dict()
    assert tick["037833100"] == "AAPL" and tick["060505104"] == "BAC"           # name fallback found Bank of America
    assert berkshire.main() == 0

    h = pd.read_csv(config.BERKSHIRE_HOLDINGS_FILE, dtype={"cusip": str})
    assert set(h[h.quarter == "2022Q2"]["cusip"]) >= {"H1467J104"}             # confidential position merged in
    assert h[h.quarter == "2022Q4"]["pct"].sum() == pytest.approx(100)

    ch = pd.read_csv(config.BERKSHIRE_CHANGES_FILE, dtype={"cusip": str}).set_index(["quarter", "cusip"])
    split = ch.loc[("2022Q3", "037833100")]
    assert split["split"] == 4 and split["action"] == "No change"              # a split is not a purchase
    trim = ch.loc[("2022Q4", "037833100")]
    assert trim["action"] == "Trimmed" and trim["change_pct"] == pytest.approx(-10.0)
    assert ch.loc[("2022Q4", "060505104")]["action"] == "Sold out"
    assert ch.loc[("2022Q2", "H1467J104")]["action"] == "New position"
    assert ch.loc[("2022Q4", "H1467J104")]["change_pct"] == pytest.approx(20.0)

    cur = pd.read_csv(config.BERKSHIRE_CURRENT_FILE, dtype={"cusip": str}).set_index("cusip")
    ko, aapl = cur.loc["191216100"], cur.loc["037833100"]
    assert ko["trims"] == 0 and ko["held_since"] == "2022Q1 or earlier" and ko["name"] == "Coca Cola Co"
    assert aapl["trims"] == 1 and aapl["last_trim"] == "2022Q4" and aapl["total_trimmed_pct"] == pytest.approx(10.0)
    assert "060505104" not in cur.index                                          # sold out: not a current holding


def test_restatement_replaces_the_quarter():
    raw = pd.DataFrame([
        {"period": "2024-03-31", "accession": "x1", "filed": "2024-05-15", "form": "13F-HR", "amendment_type": "",
         "cusip": "A", "issuer": "A CO", "title_of_class": "COM", "shares": 10, "value": 100},
        {"period": "2024-03-31", "accession": "x2", "filed": "2024-06-01", "form": "13F-HR/A",
         "amendment_type": "RESTATEMENT", "cusip": "B", "issuer": "B CO", "title_of_class": "COM", "shares": 5, "value": 50},
    ])
    assert set(berkshire.apply_amendments(raw)["cusip"]) == {"B"}


def test_alert_line_and_dashboard_tab(fake_sec):
    import notify
    from streamlit.testing.v1 import AppTest
    run_all()
    collect_berkshire.main()
    berkshire.main()
    line = notify.berkshire_summary("2022Q4")
    assert "trimmed Apple Inc (-10%)" in line and "sold out of Bank of America Corp" in line
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=90).run()
    assert not at.exception, at.exception
    assert any(m.label.startswith("Portfolio value") for m in at.metric)


def test_position_for_a_searched_company(fake_sec):
    run_all()
    add_to_listing([("BAC", 70858, "BANK OF AMERICA CORP /DE/")])
    assert collect_berkshire.main() == 0
    assert berkshire.main() == 0
    h = pd.read_csv(config.BERKSHIRE_HOLDINGS_FILE, dtype={"cusip": str})
    ch = pd.read_csv(config.BERKSHIRE_CHANGES_FILE, dtype={"cusip": str})
    apple = berkshire.position("AAPL", "Apple Inc.", h, ch)
    assert apple["status"] == "Held, trimming" and apple["shares"] > 0 and apple["filed"]
    assert apple["classes"][0]["recent"][-1]["action"] == "Trimmed"
    bac = berkshire.position("BAC", "Bank of America Corp", h, ch)
    assert bac["status"] == "Sold out" and bac["sold_quarter"] == "2022Q4"
    assert berkshire.position("ZZZZ", "Nobody Inc", h, ch)["status"] == "Never held"
