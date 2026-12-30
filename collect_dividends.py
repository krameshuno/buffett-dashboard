"""Collect dividend schedules (ex-div & pay dates) and payout history for the watchlist.

Primary source:  Nasdaq free dividend API (gives exact pay date, ex-div date, yield, history).
Fallback source: Yahoo Finance chart API events=div (gives full payout history & ex-div dates).

Uses fast timeouts (10s) and a circuit breaker (switches to Yahoo after 2 consecutive Nasdaq
failures) so the whole watchlist finishes quickly and never hangs a workflow.

Writes:
  data/raw/dividends.csv          historical dividend payouts per share
  data/raw/dividends_summary.csv  annualized dividend, yield, ex-date, pay date, last paid date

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
from pipeline_utils import read_csv_or_none, update_metadata, write_csv_if_changed

NASDAQ_DIV_URL = "https://api.nasdaq.com/api/quote/{symbol}/dividends"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
NASDAQ_DOWN_AFTER = 2
REQ_TIMEOUT = 10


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


def _nasdaq_headers() -> dict:
    return {
        **config.BROWSER_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nasdaq.com/",
        "Origin": "https://www.nasdaq.com",
    }


def _yahoo_headers() -> dict:
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }


def fetch_nasdaq(session: requests.Session, ticker: str) -> tuple[dict, pd.DataFrame]:
    r = session.get(
        NASDAQ_DIV_URL.format(symbol=ticker),
        params={"assetclass": "stocks"},
        headers=_nasdaq_headers(),
        timeout=REQ_TIMEOUT,
    )
    r.raise_for_status()
    d = (r.json() or {}).get("data") or {}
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
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    last_paid = ""
    if not hist.empty:
        paid = hist[(hist["pay_date"] != "") & (hist["pay_date"] <= today)]
        if not paid.empty:
            last_paid = str(paid.sort_values("pay_date", ascending=False)["pay_date"].iloc[0])
    pays = bool((ann and ann > 0) or (not hist.empty))
    summary = {
        "ticker": ticker,
        "pays_dividend": pays,
        "annualized_dividend": round(ann, 4) if ann is not None else None,
        "yield_pct": round(yld, 2) if yld is not None else None,
        "ex_date": ex_d or (hist["ex_date"].iloc[0] if not hist.empty else ""),
        "pay_date": pay_d or (hist["pay_date"].iloc[0] if not hist.empty else ""),
        "last_paid_date": last_paid,
        "source": "nasdaq",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    return summary, hist


def fetch_yahoo(session: requests.Session, ticker: str) -> tuple[dict, pd.DataFrame]:
    r = session.get(
        YAHOO_CHART_URL.format(symbol=ticker),
        params={"range": "10y", "interval": "1d", "events": "div"},
        headers=_yahoo_headers(),
        timeout=REQ_TIMEOUT,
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
    last_ex = ""
    if not hist.empty:
        last_ex = str(hist["ex_date"].iloc[0])
        cutoff = (pd.Timestamp.utcnow() - pd.Timedelta(days=370)).strftime("%Y-%m-%d")
        recent = hist[hist["ex_date"] >= cutoff]
        if not recent.empty:
            last_year_amt = round(float(recent["amount"].sum()), 4)
    summary = {
        "ticker": ticker,
        "pays_dividend": bool(not hist.empty),
        "annualized_dividend": last_year_amt,
        "yield_pct": None,
        "ex_date": last_ex,
        "pay_date": "",
        "last_paid_date": last_ex,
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
    nasdaq_fails = 0
    session = requests.Session()

    for t in tickers:
        time.sleep(0.15)
        got = None
        if nasdaq_fails < NASDAQ_DOWN_AFTER:
            try:
                got = fetch_nasdaq(session, t)
                nasdaq_fails = 0
            except Exception as err:
                nasdaq_fails += 1
                print(f"  {t}: Nasdaq failed ({type(err).__name__}); trying Yahoo.", flush=True)
                if nasdaq_fails >= NASDAQ_DOWN_AFTER:
                    print(f"  Nasdaq failed {nasdaq_fails}x in a row; using Yahoo for remaining tickers.", flush=True)
        if got is None:
            try:
                got = fetch_yahoo(session, t)
            except Exception as err2:
                print(f"  {t}: Yahoo failed ({type(err2).__name__}); keeping prior rows.", flush=True)
                if old_sum is not None and not old_sum.empty:
                    prev_s = old_sum[old_sum["ticker"] == t]
                    if not prev_s.empty:
                        summaries.append(prev_s.iloc[0].to_dict())
                if old_hist is not None and not old_hist.empty:
                    prev_h = old_hist[old_hist["ticker"] == t]
                    if not prev_h.empty:
                        histories.append(prev_h)
                continue
        s, h = got
        ok += 1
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

    print(f"Dividends collected: {ok}/{len(tickers)} tickers updated.", flush=True)
    if ok:
        update_metadata("dividends", latest_period=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
