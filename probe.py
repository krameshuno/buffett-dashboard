"""One-off check of which SEC request headers are accepted from GitHub Actions."""
import requests, time
variants = {
    "name+email": {"User-Agent": "BuffettDashboard krameshuno@users.noreply.github.com"},
    "name+email+enc": {"User-Agent": "BuffettDashboard krameshuno@users.noreply.github.com",
                       "Accept-Encoding": "gzip, deflate", "Host": "data.sec.gov"},
    "sample-format": {"User-Agent": "Buffett Dashboard Project admin@buffettdashboard.org",
                      "Accept-Encoding": "gzip, deflate"},
    "person-format": {"User-Agent": "Student Research Project research.contact@gmail.com",
                      "Accept-Encoding": "gzip, deflate"},
}
for name, h in variants.items():
    for url in ("https://data.sec.gov/api/xbrl/companyfacts/CIK0000021344.json",
                "https://data.sec.gov/submissions/CIK0000021344.json"):
        hh = dict(h)
        if "Host" in hh:
            hh["Host"] = url.split("/")[2]
        try:
            r = requests.get(url, headers=hh, timeout=30)
            print(f"{name} {url.split('/')[4]}: HTTP {r.status_code} {len(r.content)} bytes")
        except Exception as e:
            print(f"{name}: ERROR {e}")
        time.sleep(1)
r = requests.get("https://www.sec.gov/files/company_tickers.json",
                 headers={"User-Agent": "BuffettDashboard krameshuno@users.noreply.github.com", "Accept-Encoding": "gzip, deflate"}, timeout=30)
print("tickers:", r.status_code, len(r.content))
r = requests.get("https://api.nasdaq.com/api/quote/KO/historical?assetclass=stocks&fromdate=2016-12-01&limit=9999",
                 headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}, timeout=30)
rows = r.json()["data"]["tradesTable"]["rows"]
print("nasdaq rows:", len(rows), rows[0], rows[-1])
