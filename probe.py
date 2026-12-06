"""One-off check of which data sources answer from GitHub Actions."""
import requests
UA = {"User-Agent": "buffett-dashboard (github.com/krameshuno/buffett-dashboard) krameshuno@users.noreply.github.com"}
BROWSER = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
tests = [
    ("SEC tickers", "https://www.sec.gov/files/company_tickers.json", UA),
    ("SEC facts", "https://data.sec.gov/api/xbrl/companyfacts/CIK0000021344.json", UA),
    ("Yahoo q1", "https://query1.finance.yahoo.com/v8/finance/chart/KO?range=10y&interval=1wk", BROWSER),
    ("Yahoo q2", "https://query2.finance.yahoo.com/v8/finance/chart/KO?range=10y&interval=1wk", BROWSER),
    ("Stooq", "https://stooq.com/q/d/l/?s=ko.us&i=w", BROWSER),
    ("Nasdaq", "https://api.nasdaq.com/api/quote/KO/historical?assetclass=stocks&fromdate=2016-01-01&limit=9999", BROWSER),
    ("FRED", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd=2026-11-01", UA),
]
for name, url, h in tests:
    try:
        r = requests.get(url, headers=h, timeout=30)
        print(f"{name}: HTTP {r.status_code}, {len(r.content)} bytes, starts {r.text[:120]!r}")
    except Exception as e:
        print(f"{name}: ERROR {e}")
