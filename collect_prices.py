"""Collect stock prices for the watchlist from Nasdaq's free historical-quotes feed.

Writes data/raw/prices_weekly.csv (the last close of each week, 10 years) and
data/raw/prices_latest.csv (the latest daily close). Prices are split-adjusted by Nasdaq.
If a ticker fails, its previous prices stay on file.

Run:  python collect_prices.py
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

import pandas as pd

import config
from pipeline_utils import read_csv_or_none, request_with_retry, update_metadata, write_csv_if_changed


def fetch_history(symbol: str, start: str) -> dict:
    url = config.NASDAQ_HISTORY_URL.format(symbol=symbol)
    params = {"assetclass": "stocks", "fromdate": start, "limit": 9999}
    return request_with_retry("GET", url, params=params, headers=config.BROWSER_HEADERS).json()


def fetch_market_cap(symbol: str) -> float | None:
    """Market capitalization from Nasdaq's quote summary, e.g. "776,863,866,541"."""
    url = config.NASDAQ_SUMMARY_URL.format(symbol=symbol)
    payload = request_with_retry("GET", url, params={"assetclass": "stocks"}, headers=config.BROWSER_HEADERS).json()
    try:
        raw = payload["data"]["summaryData"]["MarketCap"]["value"]
        return float(str(raw).replace("$", "").replace(",", ""))
    except (KeyError, TypeError, ValueError):
        return None


def parse_history(ticker: str, payload: dict) -> pd.DataFrame:
    """Nasdaq rows look like {"date": "12/04/2026", "close": "$95.72", ...}."""
    try:
        rows = payload["data"]["tradesTable"]["rows"]
    except (KeyError, TypeError):
        raise RuntimeError(f"Unexpected Nasdaq response for {ticker}: {str(payload)[:200]}")
    df = pd.DataFrame(rows or [])
    if df.empty:
        raise RuntimeError(f"Nasdaq returned no prices for {ticker}")
    out = pd.DataFrame({
        "ticker": ticker,
        "date": pd.to_datetime(df["date"], format="%m/%d/%Y"),
        "close": pd.to_numeric(df["close"].astype(str).str.replace(r"[$,]", "", regex=True), errors="coerce"),
    }).dropna().sort_values("date")
    return out


def weekly(daily: pd.DataFrame) -> pd.DataFrame:
    """Last close of each week (weeks end on Friday), dated by the actual trading day."""
    d = daily.copy()
    d["week"] = d["date"].dt.to_period("W-FRI")
    w = d.groupby("week").tail(1)[["ticker", "date", "close"]]
    return w


def main() -> int:
    start = f"{datetime.now(timezone.utc).year - config.PRICE_YEARS}-01-01"
    old_weekly = read_csv_or_none(config.PRICES_RAW_FILE)
    old_latest = read_csv_or_none(config.LATEST_PRICE_FILE)
    weekly_frames, latest_rows, failed = [], [], []
    for ticker in config.WATCHLIST:
        try:
            daily = parse_history(ticker, fetch_history(ticker.replace("-", "."), start))
            weekly_frames.append(weekly(daily))
            last = daily.iloc[-1]
            try:
                cap = fetch_market_cap(ticker.replace("-", "."))
            except Exception:
                cap = None
            latest_rows.append({"ticker": ticker, "date": last["date"], "close": last["close"], "market_cap": cap})
        except Exception as err:
            print(f"Warning: {ticker} prices failed: {err}")
            failed.append(ticker)
            if old_weekly is not None:
                weekly_frames.append(old_weekly[old_weekly["ticker"] == ticker].assign(date=lambda x: pd.to_datetime(x["date"])))
            if old_latest is not None:
                latest_rows += old_latest[old_latest["ticker"] == ticker].to_dict("records")
        time.sleep(0.5)
    if not weekly_frames:
        print("No prices collected.")
        return 1
    w = pd.concat(weekly_frames, ignore_index=True)
    w["date"] = pd.to_datetime(w["date"]).dt.strftime("%Y-%m-%d")
    latest = pd.DataFrame(latest_rows)
    latest["date"] = pd.to_datetime(latest["date"]).dt.strftime("%Y-%m-%d")
    write_csv_if_changed(w.sort_values(["ticker", "date"]), config.PRICES_RAW_FILE)
    if write_csv_if_changed(latest.sort_values("ticker"), config.LATEST_PRICE_FILE):
        update_metadata("prices", latest["date"].max())
    print(f"Prices through {latest['date'].max()} for {len(latest)} tickers.")
    if failed:
        print(f"Could not update: {', '.join(failed)}")
    return 1 if len(failed) == len(config.WATCHLIST) else 0


if __name__ == "__main__":
    sys.exit(main())
