"""Read annual figures from the SEC's free XBRL APIs.

companyfacts   every figure a company has tagged in its filings, by tag and period
submissions    the company's filings list, name, and industry (SIC) code

Only annual figures from 10-K reports are kept: amounts that cover a full year
(350 to 380 days) and balance-sheet amounts at year end. When a later report restates a
year, the later value wins, so the history reflects the latest numbers.
"""

from __future__ import annotations

import time
from datetime import date

import pandas as pd

import config
from pipeline_utils import request_with_retry

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT"}
REPORT_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A"}
RAW_COLUMNS = ["ticker", "concept", "tag", "rank", "start", "end", "value", "filed", "form"]


def headers() -> dict:
    if not config.SEC_USER_AGENT:
        raise RuntimeError("Set SEC_USER_AGENT to a name and contact email, for example "
                           "'Buffett Dashboard you@example.com'. The SEC rejects requests without one.")
    return {"User-Agent": config.SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}


def get_json(url: str) -> dict:
    response = request_with_retry("GET", url, headers=headers())
    time.sleep(config.SEC_PAUSE)
    return response.json()


def ticker_map(payload: dict) -> dict[str, tuple[int, str]]:
    """company_tickers.json -> {ticker: (cik, SEC company name)}."""
    return {row["ticker"].upper(): (int(row["cik_str"]), row["title"]) for row in payload.values()}


def latest_report(submissions: dict) -> str | None:
    """Accession number of the most recent 10-K or 10-Q, so the latest figures stay current."""
    recent = submissions.get("filings", {}).get("recent", {})
    for form, accn in zip(recent.get("form", []), recent.get("accessionNumber", [])):
        if form in REPORT_FORMS:
            return accn
    return None


def latest_annual_filing(submissions: dict) -> str | None:
    """Accession number of the most recent 10-K, so unchanged companies can be skipped."""
    recent = submissions.get("filings", {}).get("recent", {})
    for form, accn in zip(recent.get("form", []), recent.get("accessionNumber", [])):
        if form in ANNUAL_FORMS:
            return accn
    return None


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def extract_annual(ticker: str, facts: dict, first_year: int) -> pd.DataFrame:
    """Annual 10-K values for every tag the dashboard uses, newest filing per period."""
    gaap = facts.get("facts", {}).get("us-gaap", {})
    dei = facts.get("facts", {}).get("dei", {})
    cutoff = f"{first_year}-01-01"
    rows = []

    def add(concept, tag, rank, entries, duration):
        for e in entries:
            end = e.get("end")
            if not end or end < cutoff or e.get("val") is None:
                continue
            if duration:
                if e.get("form") not in ANNUAL_FORMS or not e.get("start"):
                    continue
                if not 350 <= _days(e["start"], end) <= 380:
                    continue
            elif concept != "shares_outstanding_dei" and e.get("form") not in ANNUAL_FORMS:
                continue
            rows.append({"ticker": ticker, "concept": concept, "tag": tag, "rank": rank,
                         "start": e.get("start", ""), "end": end, "value": float(e["val"]),
                         "filed": e.get("filed", ""), "form": e.get("form", "")})

    for groups, duration in ((config.DURATION_TAGS, True), (config.INSTANT_TAGS, False)):
        for concept, tags in groups.items():
            unit = config.UNITS.get(concept, "USD")
            for rank, tag in enumerate(tags):
                entries = gaap.get(tag, {}).get("units", {}).get(unit)
                if entries:
                    add(concept, tag, rank, entries, duration)
    shares = dei.get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares")
    if shares:
        add("shares_outstanding_dei", "EntityCommonStockSharesOutstanding", 0, shares, False)

    df = pd.DataFrame(rows, columns=RAW_COLUMNS)
    if df.empty:
        return df
    # A restated year appears in several filings: keep the latest one.
    df = df.sort_values("filed").drop_duplicates(["ticker", "tag", "start", "end"], keep="last")
    return df.sort_values(["concept", "rank", "end"]).reset_index(drop=True)


def extract_recent(ticker: str, facts: dict, since: str) -> pd.DataFrame:
    """Figures from 10-Q and 10-K reports ending on or after `since`, any period length (quarter,
    year to date, full year), stored as "q_" concepts. They give the trailing twelve months'
    earnings and the latest balance sheet (see process.recent_figures)."""
    gaap = facts.get("facts", {}).get("us-gaap", {})
    rows = []
    for concept in config.RECENT_CONCEPTS:
        duration = concept in config.DURATION_TAGS
        tags = config.DURATION_TAGS.get(concept) or config.INSTANT_TAGS.get(concept, [])
        unit = config.UNITS.get(concept, "USD")
        for rank, tag in enumerate(tags):
            for e in gaap.get(tag, {}).get("units", {}).get(unit, []) or []:
                end = e.get("end")
                if not end or end < since or e.get("val") is None or e.get("form") not in REPORT_FORMS:
                    continue
                if duration and (not e.get("start") or not 80 <= _days(e["start"], end) <= 380):
                    continue
                rows.append({"ticker": ticker, "concept": f"q_{concept}", "tag": tag, "rank": rank,
                             "start": e.get("start", "") if duration else "", "end": end,
                             "value": float(e["val"]), "filed": e.get("filed", ""), "form": e.get("form", "")})
    df = pd.DataFrame(rows, columns=RAW_COLUMNS)
    if df.empty:
        return df
    df = df.sort_values("filed").drop_duplicates(["ticker", "tag", "start", "end"], keep="last")
    return df.sort_values(["concept", "rank", "end"]).reset_index(drop=True)
