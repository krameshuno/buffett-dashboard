# Buffett Stock Dashboard

A Streamlit dashboard that reads each company's 10-K filings and asks Warren Buffett's
four questions:

1. **Is it a good business?** Does it have a durable competitive advantage (a "moat")?
2. **Is it conservatively financed?**
3. **Is management treating owners well?**
4. **Is the price sensible?** What is the business worth, and does today's price leave a
   margin of safety?

It answers in the context of the whole market's valuation, the **Buffett Indicator**
(market value of U.S. corporate equities / GDP): the more expensive the market, the bigger
the discount the dashboard asks for before calling a price good.

Live dashboard: https://buffett-value-check.streamlit.app

> A rule-based reading of Buffett's published principles, built for learning. It is not
> investment advice, and a verdict is not a recommendation to buy or sell.

## Search any company

The search box at the top of the page lists every ticker that files with the SEC (about 10,000). The
34 watchlist companies come first and update every weekday from the stored data. Pick any
other company and the dashboard reads its 10-K figures from the SEC and its prices from
Nasdaq on the spot (a few seconds), then runs exactly the same tests and valuation
(`live.py`). Results are kept for six hours. Foreign companies that file 20-F reports,
funds, and ETFs are not covered: the tests need 10-K statements.

On Streamlit Cloud the live search needs the SEC contact as an app secret:
**App settings > Secrets**: `SEC_USER_AGENT = "Your Name you@example.com"`.

## Live search on the fast page (no Streamlit)

The Firebase page (`docs/`, built by `build_site.py`) opens watchlist companies instantly. Any other
company is analyzed on the same page: a progress window (`docs/live/run.js`) lists each step with its
time and the elapsed time, then the page updates in place and its address becomes `live.html?t=TICKER`
(which also works as a direct link). The analysis runs the dashboard's own Python in the browser with
[Pyodide](https://pyodide.org) (`web_live.py`): the same tests, Graham and Damodaran views and page layout
as a watchlist company, in about 10 to 30 seconds the first time. Browsers cannot call the SEC or price
services directly, so the page asks a Cloudflare Worker (`worker/`, `buffett-live`), which adds the SEC
contact (Worker secret `SEC_USER_AGENT`), reads prices (Public.com if the Worker has `PUBLIC_API_SECRET`,
then Nasdaq, then Yahoo) and caches the answers. It serves only those read-only paths. The Worker is
deployed by the "Deploy the chat relay" workflow in krameshuno/bsu-enrollment-dashboard, which holds the
Cloudflare token.

## Benjamin Graham's view

The **Graham view** tab applies *The Intelligent Investor* (1973): the seven defensive-investor tests (size,
current ratio of 2 with long-term debt below working capital, 10 years of profits, dividends, EPS up a third,
P/E at most 15 on 3-year average earnings, P/B at most 1.5 or P/E x P/B at most 22.5), the five
enterprising-investor tests, the Graham number, net current asset value ("net-nets"), and his 1974 formula
EPS x (8.5 + 2g) x 4.4 / Y with today's Moody's Aaa yield (FRED `DAAA`) and a one-third margin of safety.
Its recommendation sits beside the Buffett and Damodaran verdicts on the Verdict tab (`graham.py`).

## Latest figures between annual reports

Price ratios (P/E, P/B, earnings yield, Graham number) use the trailing twelve months' earnings and the
latest balance sheet from the 10-Q reports filed since the last 10-K, as quote services do; a new 10-Q
refreshes them. A stock split after the latest 10-K is recognized from the 10-Q share count. The tests and
intrinsic value still use the 10-K years.

## Berkshire Hathaway's portfolio

Every company page (watchlist or searched) shows Berkshire's position on the Verdict tab: shares, value,
percent of the portfolio and rank if it holds the stock, and whether it trimmed or added in the last four
quarters; or when it sold out; or that it never appeared in a 13F since 2013, with the 13F filing date.

The **Berkshire portfolio** tab reads every 13F filing Berkshire Hathaway has made since
mid-2013, when the filings became machine-readable (about 54 quarters). A 13F lists the
U.S.-listed stocks a manager holds at quarter end and is filed up to 45 days later. The tab shows:

- **Current holdings:** shares, value, percent of the portfolio, last quarter's change, how
  long each stock has been held, how often it has been trimmed, and the dashboard's own verdict.
- **Heat map of portfolio weight:** each holding's percent of the portfolio, quarter by quarter
  (last 5 years or all quarters).
- **Heat map of buying and selling:** the percent change in shares each quarter, blue for
  purchases and orange for sales, with new positions and complete sales marked.
- **Held steadily:** holdings ranked by how long the share count has gone without a sale
  (Coca-Cola and American Express have not changed since 2013).
- **Every trim and sale:** quarter, percent of shares sold, shares before and after, and the
  approximate value at the quarter-end price.

How the filings are read (`collect_berkshire.py`, `berkshire.py`):

- Each stock is reported once per Berkshire subsidiary; the rows are added together.
- Values were in thousands of dollars until January 2023 and in dollars after; both become dollars.
- Berkshire sometimes keeps a purchase confidential and discloses it later in an amended
  filing; "new holdings" amendments are merged into their quarter, and restatements replace it.
- A stock split multiplies the share count without a purchase (Apple's 4-for-1 in 2020), so a
  change by a whole split ratio, with the price per share moving the other way, counts as a split.
- Tickers come from OpenFIGI's free CUSIP lookup, with a name match against the SEC's list as a
  fallback.

A new 13F adds a line to the alert email listing what Berkshire bought and sold.

## How it works

```
SEC EDGAR (10-K figures) ──┐
Nasdaq (prices)            ├─> GitHub Action (3x every weekday) ─> collect_*.py ─> process.py ─> buffett.py ─> data/*.csv ─> Streamlit app
FRED (market, Treasury)  ──┘           commits only when something changed; emails alerts
```

| File | What it does |
| --- | --- |
| `config.py` | The watchlist, data sources, XBRL tags, and every Buffett threshold, in one place |
| `sec.py` | Reads the SEC's free XBRL APIs and keeps the annual 10-K figures |
| `collect_fundamentals.py` | Downloads each company's financials, but only after it files a new 10-K |
| `collect_prices.py` | Daily and weekly closing prices and market value from Nasdaq |
| `collect_market.py` | Corporate equity values, GDP, the S&P 500, and the 10-year Treasury yield from FRED |
| `process.py` | Builds one row per company per fiscal year (fixing stock splits and odd share-count units) and the Buffett Indicator |
| `buffett.py` | The tests, the valuation methods, and the verdict |
| `graham.py` | Benjamin Graham's defensive and enterprising tests, his value formula, and his recommendation |
| `web_live.py`, `worker/` | The live search on the Firebase page: the dashboard in the browser (Pyodide) and its Cloudflare Worker |
| `collect_berkshire.py` | Reads Berkshire Hathaway's 13F filings (holdings each quarter since 2013) |
| `berkshire.py` | Holdings by quarter, purchases and sales (splits recognized), and each holding's history |
| `live.py` | Analyzes any searched ticker on demand with the same code path as the daily pipeline |
| `notify.py` | Emails alerts when something worth knowing changes |
| `app.py` | The dashboard (eight tabs) |
| `d3charts.py` | D3.js charts: dark theme, IBM colorblind-safe palette, labeled peaks and lows |
| `tests/` | Tests with fake SEC, Nasdaq, and FRED responses, so they run without network access |

## The tabs

| Tab | Shows |
| --- | --- |
| Verdict | The verdict, a plain-language summary, price vs. intrinsic value and buy-below price, one card per question, and "Two schools of value" (Buffett vs. Damodaran) |
| Moat | Returns on capital, margins, and earnings over 10 years, with a heat map of every year against every test |
| Financial strength | Debt against earnings, interest coverage, current ratio (banks and insurers: book value growth) |
| Management | Share count, buybacks and dividends, the $1 test, and the return on retained earnings |
| Valuation | Interactive intrinsic value (growth, required return, margin of safety, maintenance spending), every method side by side, P/E and P/B history |
| Damodaran view | A Damodaran-style cash-flow valuation: the story as inputs you can change, his rationale, the range of values from 1,000 simulations, the year-by-year cash flows, and the decision |
| Market | The Buffett Indicator since 1950 with its trend, today's estimate, and the margin of safety it sets |
| Watchlist | Every company against every test in one heat map, with intrinsic value, buy-below prices, and the Damodaran value and verdict |
| Berkshire portfolio | Berkshire Hathaway's holdings from its 13F filings: weights and trades by quarter, long-held positions, every trim |
| How we decide | Every rule and threshold |

## The tests

| Group | Test | Passes when |
| --- | --- | --- |
| Moat | Return on equity | 15% or more in 8 of 10 years |
| Moat | Return on invested capital | 12% or more in 8 of 10 years |
| Moat | Gross margin | 40% or more (10-year median) |
| Moat | Net profit margin | 10% or more (10-year median) |
| Moat | Capital spending / net income | 50% or less (10-year median) |
| Moat | Earnings consistency | EPS higher than 10 years ago, down in no more than 2 years |
| Financial strength | Years of earnings to repay debt | 4 or fewer |
| Financial strength | Debt / equity | 0.5 or less |
| Financial strength | Interest coverage | Operating income at least 8x interest |
| Financial strength | Current ratio | 1.0 or more |
| Management | Share count | Flat or falling over 10 years |
| Management | The $1 test | Market value rose $1 or more for each $1 of earnings kept (5 years) |
| Management | Return on retained earnings | 12% or more (5 years) |

Banks and insurers (SEC industry codes 6000 to 6411) keep return on equity (10% or more),
add return on assets for banks (1% or more) and book value per share growth (6% a year),
and skip the margin, capital-spending, and debt tests. A company is **Strong** when it
passes 75% or more of the tests that apply, **Mixed** from 50% to 75%, **Weak** below 50%.

## Valuation

- **Owner earnings** (Buffett, 1986 letter): net income + depreciation and amortization -
  maintenance capital spending. Maintenance spending is not reported, so spending up to
  the depreciation charge counts as maintenance and the rest as growth investment (the
  Valuation tab can switch to the strictest version, all capital spending).
- **Intrinsic value:** the 3-year average owner earnings per share, grown at the company's
  historical rate (the lower of owner-earnings and EPS growth, capped at 12%) for five
  years, fading to 3% by year 10 and 3% after that, discounted at 10% a year. Bear and
  bull cases move the growth rate down and up.
- **Banks and insurers:** justified price-to-book, (ROE - 3%) / (10% - 3%) x book value.
- **Cross-checks:** earnings yield vs. the 10-year Treasury, the Graham number, price-to-book
  vs. the level return on equity justifies, and the equity-bond method from *Buffettology*.
- **Buy-below price** = intrinsic value x (1 - margin of safety). The margin of safety
  follows the Buffett Indicator: 15% when the market is significantly undervalued, 20%,
  25% at fair value, 30%, and 35% when it is significantly overvalued.

## Verdicts

| | Below buy-below price | Fair price | Expensive |
| --- | --- | --- | --- |
| Strong | Wonderful company at a good price | Wonderful company at a fair price | Wonderful company, wait for a better price |
| Mixed | Cheap, but is the moat real? | No clear edge | Pass: mixed quality, full price |
| Weak | Value trap risk | Pass: fails most tests | Pass: fails most tests |

## Damodaran's view

A second, independent opinion on each stock, following the intrinsic valuation approach that
Aswath Damodaran (NYU Stern) teaches. Where the Buffett tabs screen for business quality first
and ask for a margin of safety, Damodaran values any business from a story about it and acts on
the gap between price and value.

- **The story.** Revenue grows at its five-year pace (held between -5% and 25%) for five years,
  then slows to the risk-free rate by year 10. The operating margin moves from today's to its
  five-year median by year 5. Growth costs reinvestment: new revenue divided by the
  sales-to-capital ratio (the company's own last three years, or his industry figure).
- **The risk.** Cost of equity = 10-year Treasury + bottom-up beta (his industry unlevered beta,
  relevered for the company's debt) x his implied equity risk premium, which he updates each
  month. Cost of debt = Treasury + the default spread for a synthetic rating from interest
  coverage. The cost of capital drifts to a mature company's by year 10, and the tax rate to 25%.
- **The end game.** After year 10 the company earns its cost of capital on new investment, so
  growth adds no further value. A checkbox lets the company's current return on capital last
  forever instead (the Buffett view of a durable moat), to show what that disagreement is worth.
- **Banks and insurers.** Book value plus the present value of returns on equity above the cost
  of equity, fading to zero by year 10.
- **The decision.** 1,000 simulations vary the uncertain inputs. Price at or below the 25th
  percentile: "Undervalued: buy"; up to the median: "Modestly undervalued: lean buy"; up to
  the 75th: "Fairly valued: no edge"; above: "Overvalued: pass". A story whose cash flows are
  worth less than the debt reads "Equity worth nothing on this story".

`collect_damodaran.py` reads his implied ERP from his home page and his industry datasets
(betas, margins, sales-to-capital, cost of capital, company-industry list) and synthetic rating
table, refreshing the datasets every 30 days. The daily summary email lists the stocks his
method finds below value. This is a simplified, rule-based version for learning; it leaves out
employee options, minority interests, cross-holdings, and a probability of failure.

## Update schedule

The workflow runs three times every weekday, on New York time (GitHub adjusts for daylight
saving):

| Run | Time (Eastern) | Price used |
| --- | --- | --- |
| After the open | 9:50 a.m. | Last trade, delayed about 15 minutes |
| Midday | 12:35 p.m. | Last trade, delayed about 15 minutes |
| After the close | 4:35 p.m. | The day's closing trade |

The next morning's run replaces the closing trade with Nasdaq's official close. Each run
updates prices, checks the SEC for new annual reports (and downloads a company's
financial statements only when it has filed one), reruns the tests and valuations, and
emails alerts if something changed. Any run can be started by hand from the Actions tab.

### Outside timer and keeping the app awake

GitHub only promises to run scheduled workflows on a best-effort basis: when its servers
are busy it starts them late, sometimes by hours, or skips them. So a free outside timer,
[cron-job.org](https://cron-job.org), starts the workflows on time through GitHub's
"run workflow" API, and the GitHub schedule above stays as a backup. A backup run checks
whether the outside timer has started the workflow in the last 26 hours and stands down if
so; if the timer stops, the GitHub schedule takes over by itself. Runs from the outside
timer show as "(outside timer)" in the Actions tab.

Streamlit Community Cloud puts an app to sleep after 12 hours without a visitor, and the
data commits do not count. The **Keep the dashboard awake** workflow (`keep_awake.py`)
opens the dashboard in a headless browser every 4 hours, which counts as a visit, and
presses the wake-up button if the app is asleep.

Each cron-job.org job sends:

- `POST https://api.github.com/repos/OWNER/REPO/actions/workflows/WORKFLOW.yml/dispatches`, where WORKFLOW is `update_data` or `keep_awake`
- Headers: `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`,
  `Content-Type: application/json`, and `Authorization: Bearer <token>`
- Body: `{"ref": "main", "inputs": {"trigger": "outside-timer"}}`

The token is a fine-grained GitHub personal access token limited to this repository with
the "Actions: Read and write" permission; it lives only in cron-job.org. GitHub answers a
successful request with status 204.


## Email alerts

An email goes out only when something worth knowing happens: a company crosses below (or
back above) its buy-below price, a verdict changes, a new annual report is processed, the
market moves to another Buffett Indicator band, or a step fails. Each email also lists the
strong businesses trading at or below intrinsic value. After the 4:35 p.m. run
every weekday a **daily summary** goes out even when nothing changed: any alerts, the market
reading, strong businesses at or below intrinsic value, those closest to their buy-below
price, and a count of the day's verdicts. Set the repository variable `NOTIFY_DAILY_SUMMARY`
to `false` to stop the summary, or `NOTIFY_EVERY_RUN` to `true` to get an email after every
run. To check delivery, start a run from the Actions tab with "Send a test email" ticked.

Settings live in **Settings > Secrets and variables > Actions** (secrets or variables):

| Name | Value |
| --- | --- |
| `EMAIL_API_URL` | The email web service URL (keep it a secret: it sends without a login) |
| `EMAIL_SOURCE` | The address the service sends from |
| `EMAIL_TO` | Recipients, comma-separated |
| `EMAIL_SENDER_NAME` | Optional sender name (default "Buffett dashboard") |

`SMTP_USERNAME` and `SMTP_PASSWORD` (for example a Gmail app password) work instead of the
web service.

## Setup

1. **SEC contact.** The SEC requires automated requests to name a contact. Add a repository
   variable `SEC_USER_AGENT` with a name and email, for example `Buffett Dashboard you@example.com`.
2. **Run the workflow** once from the Actions tab to load the data.
3. **Deploy** on [Streamlit Community Cloud](https://share.streamlit.io): new app, this
   repository, branch `main`, file `app.py`.

To change the watchlist, edit `WATCHLIST` in `config.py`; the next run adds the new companies.

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export SEC_USER_AGENT="Your Name you@example.com"
python collect_fundamentals.py
python collect_prices.py
python collect_market.py
python process.py
streamlit run app.py
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Limits

- Companies tag the same line differently in XBRL; the dashboard tries several tags per
  figure and shows "not reported" when none fits.
- Companies that report share counts only by share class (Visa, Hershey) use a share count
  estimated from Nasdaq's market value, and the share-count test is skipped for them.
- Buybacks funded with debt can push equity below zero (Apple, McDonald's, Home Depot);
  return on equity is then not meaningful, and return on invested capital carries the moat test.
- One-time charges distort single years, which is why most tests look at ten years.
- Damodaran's default story extrapolates the company's own record; companies with large
  finance arms (Ford) or heavy debt can come out worth nothing until the story is changed.

## Data sources

- Aswath Damodaran, NYU Stern, [Damodaran Online](https://pages.stern.nyu.edu/~adamodar/):
  implied equity risk premium, industry datasets, and synthetic rating table

- U.S. Securities and Exchange Commission, [EDGAR XBRL APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
  (companyfacts and submissions)
- Nasdaq historical quotes and quote summary
- Board of Governors of the Federal Reserve System, [Nonfinancial Corporate Business; Corporate
  Equities; Liability, Level (NCBEILQ027S)](https://fred.stlouisfed.org/series/NCBEILQ027S);
  U.S. Bureau of Economic Analysis, [GDP](https://fred.stlouisfed.org/series/GDP);
  S&P Dow Jones Indices, [S&P 500](https://fred.stlouisfed.org/series/SP500); Board of Governors,
  [10-Year Treasury Constant Maturity (DGS10)](https://fred.stlouisfed.org/series/DGS10); retrieved from FRED
