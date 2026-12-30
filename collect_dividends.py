"""Collect dividend schedules (next/latest ex-div & pay dates) and payout history
for the watchlist from Nasdaq's free dividend API (Yahoo Finance chart API as fallback).

Writes:
  data/raw/dividends.csv          historical dividend payouts per share
  data/raw/dividends_summary.csv  latest annualized dividend, yield, ex-date & pay date

If a ticker fails, its previous rows stay on file.

Run:  python collect_dividends.py
"""

from __future__ import annotations

import re
import sys
import time
from datetime import datetime, timezone

import pandas as pd
import requests

import config
from pipeline_utils import read_csv_or_none, request_with_retry, update_metadata, write_csv_if_changed

NASDAQ_DIV_URL = "https://api.nasdaq.com/api/quote/{symbol}/dividends"
YAHOO_CHART_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"


def _clean_money(text) -> float | None:
    if text is None:
        return None
    m = re.search(r"[\d,]+(?:\.\d+)?", str(text))
    return float(m.group(0).replace(",", "")) if m else None


def _clean_date(text) -> str:
    if not text or str(text).strip().upper() in ("N/A", "NONE", "-", ""):
        return ""
    try:
        return pd.to_datetime(str(text).strip()).strftime("%Y-%m-%d")
    except Exception:
        return ""


def fetch_nasdaq(ticker: str) -> tuple[dict, pd.DataFrame]:
    r = request_with_retry(
        "GET",
        NASDAQ_DIV_URL.format(symbol=ticker),
        attempts=2,
        params={"assetclass": "stocks"},
        headers=config.BROWSER_HEADERS,
    ).json()
    d = (r or {}).get("data") or {}
    ann = _clean_money(d.get("annualizedDividend"))
    yld = _clean_money(d.get("yield"))
    ex_d = _clean_date(d.get("exDividendDate"))
    pay_d = _clean_date(d.get("dividendPaymentDate"))
    raw_rows = ((d.get("dividends") or {}).get("rows")) or []
    records = []
    for row in raw_rows:
        amt = _clean_money(row.get("amount"))
        if amt is None:
            continue
        records.append({
            "ticker": ticker,
            "ex_date": _clean_date(row.get("exOrEffDate")),
            "pay_date": _clean_date(row.get("paymentDate")),
            "declaration_date": _clean_date(row.get("declarationDate")),
            "record_date": _clean_date(row.get("recordDate")),
            "amount": round(amt, 4),
            "type": str(row.get("type") or "").strip(),
        })
    hist = pd.DataFrame(records)
    if not hist.empty:
        hist = hist[hist["ex_date"] != ""].drop_duplicates(["ticker", "ex_date"], keep="first").sort_values("ex_date", ascending=False)
    pays = bool((ann and ann > 0) or (not hist.empty))
    summary = {
        "ticker": ticker,
        "pays_dividend": pays,
        "annualized_dividend": round(ann, 4) if ann is not None else None,
        "yield_pct": round(yld, 2) if yld is not None else None,
        "ex_date": ex_d or (hist["ex_date"].iloc[0] if not hist.empty else ""),
        "pay_date": pay_d or (hist["pay_date"].iloc[0] if not hist.empty else ""),
        "source": "nasdaq",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    return summary, hist


def fetch_yahoo(ticker: str) -> tuple[dict, pd.DataFrame]:
    r = requests.get(
        YAHOO_CHART_URL.format(symbol=ticker),
        params={"range": "10y", "interval": "1d", "events": "div"},
        headers=config.BROWSER_HEADERS,
        timeout=30,
    )
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    divs = (res.get("events") or {}).get("dividends") or {}
    records = []
    for item in divs.values():
        amt = _clean_money(item.get("amount"))
        if amt is None:
            continue
        dt = pd.to_datetime(item["date"], unit="s").strftime("%Y-%m-%d")
        records.append({
            "ticker": ticker,
            "ex_date": dt,
            "pay_date": "",
            "declaration_date": "",
            "record_date": "",
            "amount": round(amt, 4),
            "type": "Cash",
        })
    hist = pd.DataFrame(records)
    if not hist.empty:
        hist = hist.drop_duplicates(["ticker", "ex_date"], keep="first").sort_values("ex_date", ascending=False)
    last_year_amt = None
    if not hist.empty:
        cutoff = (pd.Timestamp.utcnow() - pd.Timedelta(days=370)).strftime("%Y-%m-%d")
        recent = hist[hist["ex_date"] >= cutoff]
        if not recent.empty:
            last_year_amt = round(float(recent["amount"].sum()), 4)
    summary = {
        "ticker": ticker,
        "pays_dividend": bool(not hist.empty),
        "annualized_dividend": last_year_amt,
        "yield_pct": None,
        "ex_date": hist["ex_date"].iloc[0] if not hist.empty else "",
        "pay_date": "",
        "source": "yahoo",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    return summary, hist


def main() -> int:
    tickers = list(config.WATCHLIST.keys())
    old_hist = read_csv_or_none(config.RAW_DIR / "dividends.csv")
    old_sum = read_csv_or_none(config.RAW_DIR / "dividends_summary.csv")
    summaries = []
    histories = []
    ok = 0

    for t in tickers:
        time.sleep(0.35)
        try:
            s, h = fetch_nasdaq(t)
            ok += 1
        except Exception as err:
            try:
                s, h = fetch_yahoo(t)
                ok += 1
            except Exception as err2:
                print(f"  {t}: Nasdaq ({err}) & Yahoo ({err2}) failed; keeping prior rows.")
                if old_sum is not None and not old_sum.empty:
                    prev_s = old_sum[old_sum["ticker"] == t]
                    if not prev_s.empty:
                        summaries.append(prev_s.iloc[0].to_dict())
                if old_hist is not None and not old_hist.empty:
                    prev_h = old_hist[old_hist["ticker"] == t]
                    if not prev_h.empty:
                        histories.append(prev_h)
                continue
        summaries.append(s)
        if not h.empty:
            histories.append(h)

    if summaries:
        sum_df = pd.DataFrame(summaries).sort_values("ticker")
        write_csv_if_changed(sum_df, config.RAW_DIR / "dividends_summary.csv")
    if histories:
        hist_df = pd.concat(histories, ignore_index=True).drop_duplicates(["ticker", "ex_date"], keep="first")
        hist_df = hist_df.sort_values(["ticker", "ex_date"], ascending=[True, False])
        write_csv_if_changed(hist_df, config.RAW_DIR / "dividends.csv")

    print(f"Dividends collected: {ok}/{len(tickers)} tickers updated.")
    if ok:
        update_metadata("dividends", latest_period=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
