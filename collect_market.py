"""Collect market-wide data from FRED (keyless CSV downloads).

    NCBEILQ027S  market value of U.S. corporate equities (Fed Z.1, quarterly, $ millions)
    GDP          nominal GDP (BEA, quarterly, $ billions at an annual rate)
    SP500        S&P 500 index (daily), carries the latest quarter forward as an estimate
    DGS10        10-year Treasury yield (daily, %), the bond yield stocks compete with
    DAAA         Moody's Aaa corporate bond yield (daily, %), the Y in Graham's value formula

Run:  python collect_market.py
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

import pandas as pd

import config
import fred
from pipeline_utils import read_csv_or_none, update_metadata, upsert, write_csv_if_changed

fetch_series = fred.fetch_series
parse_fred_csv = fred.parse_fred_csv


def main() -> int:
    year = datetime.now(timezone.utc).year
    starts = {"equities": config.MARKET_HISTORY_START, "gdp_nominal": config.MARKET_HISTORY_START,
              "sp500": f"{year - 2}-01-01", "treasury_10y": f"{year - config.PRICE_YEARS}-01-01"}
    frames = []
    for key, (series_id, _) in config.MARKET_SERIES.items():
        try:
            frames.append(parse_fred_csv(fetch_series(series_id, starts.get(key, f"{year - 2}-01-01")), series_id, key))
        except Exception as err:
            if key in ("equities", "gdp_nominal"):       # the Buffett Indicator cannot do without these
                raise
            print(f"Warning: {series_id} could not be read ({err}); keeping the stored values.")
        time.sleep(0.3)
    combined = upsert(read_csv_or_none(config.MARKET_RAW_FILE), pd.concat(frames, ignore_index=True),
                      keys=["series_id", "date"])
    latest = combined.dropna(subset=["value"])["date"].max()
    if write_csv_if_changed(combined[fred.COLUMNS], config.MARKET_RAW_FILE):
        update_metadata("market", latest)
        print(f"Market data updated through {latest}.")
    else:
        print(f"No new market data (latest {latest}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
