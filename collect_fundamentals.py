"""Collect annual financial statements for the watchlist from the SEC.

Writes data/raw/companies.csv (ticker, CIK, name, industry code, latest 10-K and 10-Q) and
data/raw/sec_facts.csv (annual figures by tag, plus recent 10-Q figures as "q_" concepts). A
company's financials are downloaded only when it has filed a new 10-K or 10-Q, or when it is new
to the watchlist.

Run:  SEC_USER_AGENT="Your Name you@example.com" python collect_fundamentals.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone

import pandas as pd

import config
import sec
from pipeline_utils import read_csv_or_none, update_metadata, write_csv_if_changed

COMPANY_COLUMNS = ["ticker", "name", "sec_name", "cik", "sic", "sic_description", "fiscal_year_end",
                   "last_10k", "last_report", "financial_type"]

# Module attribute so tests can swap in fake downloads.
get_json = sec.get_json


def financial_type(sic: int | None) -> str:
    if sic in config.BANK_SIC:
        return "bank"
    if sic in config.INSURANCE_SIC:
        return "insurer"
    return "operating"


def tags_version() -> str:
    """Fingerprint of the tag lists: when they change, every company is downloaded again."""
    text = json.dumps([config.DURATION_TAGS, config.INSTANT_TAGS, config.UNITS, config.RECENT_CONCEPTS], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def main() -> int:
    companies = read_csv_or_none(config.COMPANIES_FILE, dtype={"last_10k": str, "last_report": str,
                                                               "fiscal_year_end": str})
    facts = read_csv_or_none(config.FACTS_RAW_FILE)
    known = {} if companies is None else companies.set_index("ticker").to_dict("index")
    have_facts = set() if facts is None else set(facts["ticker"])
    meta = json.loads(config.METADATA_FILE.read_text()) if config.METADATA_FILE.exists() else {}
    if meta.get("fundamentals_tags", {}).get("latest_period") != tags_version():
        have_facts = set()                                # tag lists changed: refresh everyone
    first_year = datetime.now(timezone.utc).year - config.FISCAL_YEARS - 1

    tickers = sec.ticker_map(get_json(config.SEC_TICKERS_URL))
    listing = pd.DataFrame([{"ticker": t, "cik": c, "name": n} for t, (c, n) in tickers.items()])
    write_csv_if_changed(listing.sort_values("ticker"), config.SEC_TICKERS_FILE)
    rows, new_facts, updated, failed = [], [], [], []
    for ticker, name in config.WATCHLIST.items():
        lookup = tickers.get(ticker.upper().replace(".", "-"))
        if lookup is None:
            print(f"Warning: {ticker} is not in the SEC's ticker list; skipped.")
            failed.append(ticker)
            continue
        cik, sec_name = lookup
        try:
            subs = get_json(config.SEC_SUBMISSIONS_URL.format(cik=cik))
            last_10k = sec.latest_annual_filing(subs)
            last_report = sec.latest_report(subs)          # a new 10-Q refreshes the latest figures too
            sic = int(subs["sic"]) if str(subs.get("sic", "")).isdigit() else None
            rows.append({"ticker": ticker, "name": name, "sec_name": sec_name, "cik": cik, "sic": sic,
                         "sic_description": subs.get("sicDescription", ""),
                         "fiscal_year_end": subs.get("fiscalYearEnd", ""), "last_10k": last_10k,
                         "last_report": last_report, "financial_type": financial_type(sic)})
            prev = known.get(ticker, {})
            if ticker in have_facts and prev.get("last_10k") == last_10k and prev.get("last_report") == last_report:
                continue                                   # no new 10-K or 10-Q
            payload = get_json(config.SEC_FACTS_URL.format(cik=cik))
            df = sec.extract_annual(ticker, payload, first_year)
            if not df.empty:
                recent = sec.extract_recent(ticker, payload, f"{first_year + config.FISCAL_YEARS - config.RECENT_YEARS}-01-01")
                df = pd.concat([df, recent], ignore_index=True) if not recent.empty else df
            if df.empty:
                print(f"Warning: no annual figures found for {ticker}.")
                failed.append(ticker)
                continue
            new_facts.append(df)
            updated.append(ticker)
        except Exception as err:                          # one company's failure must not stop the rest
            print(f"Warning: {ticker} failed: {err}")
            failed.append(ticker)

    if not failed:
        update_metadata("fundamentals_tags", tags_version())
    company_df = pd.DataFrame(rows, columns=COMPANY_COLUMNS)
    write_csv_if_changed(company_df, config.COMPANIES_FILE)
    if new_facts:
        fresh = pd.concat(new_facts, ignore_index=True)
        keep = facts[~facts["ticker"].isin(updated)] if facts is not None else None
        combined = pd.concat([keep, fresh], ignore_index=True) if keep is not None else fresh
        combined = combined[combined["ticker"].isin(config.WATCHLIST)]
        combined = combined.sort_values(["ticker", "concept", "rank", "end"]).reset_index(drop=True)
        if write_csv_if_changed(combined[sec.RAW_COLUMNS], config.FACTS_RAW_FILE):
            update_metadata("fundamentals", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        print(f"New annual figures for: {', '.join(updated)}")
    else:
        print("No new annual reports since the last run.")
    if failed:
        print(f"Could not update: {', '.join(failed)}")
    # Fail the step only if nothing could be read at all.
    return 1 if failed and len(failed) == len(config.WATCHLIST) else 0


if __name__ == "__main__":
    sys.exit(main())
