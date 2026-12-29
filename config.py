"""Settings for the Buffett stock dashboard.

Every ticker, data source, and Buffett rule lives here, so changing the watchlist or a
threshold means editing this file only.
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))   # tests point this at a temp folder
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
METADATA_FILE = DATA_DIR / "metadata.json"

COMPANIES_FILE = RAW_DIR / "companies.csv"          # ticker, SEC CIK, name, industry code
SEC_TICKERS_FILE = RAW_DIR / "sec_tickers.csv"      # every ticker the SEC lists, for the search box
FACTS_RAW_FILE = RAW_DIR / "sec_facts.csv"          # annual 10-K figures, one row per tag per year
PRICES_RAW_FILE = RAW_DIR / "prices_weekly.csv"     # Friday closes, 10 years
LATEST_PRICE_FILE = RAW_DIR / "prices_latest.csv"   # latest daily close per ticker
MARKET_RAW_FILE = RAW_DIR / "market_raw.csv"        # FRED series for the Buffett Indicator and yields

ANNUAL_FILE = PROCESSED_DIR / "annual.csv"           # one row per company per fiscal year
CHECKS_FILE = PROCESSED_DIR / "checks.csv"           # one row per company per Buffett test
VALUATION_FILE = PROCESSED_DIR / "valuation.csv"     # one row per company
MARKET_FILE = PROCESSED_DIR / "market.csv"           # Buffett Indicator history (quarterly)
MARKET_NOW_FILE = PROCESSED_DIR / "market_now.csv"   # today's market reading
RECENT_FILE = PROCESSED_DIR / "recent.csv"           # trailing-12-month EPS and latest book value per company

DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "https://buffett-value-check.streamlit.app")

# ---------------------------------------------------------------------------
# Watchlist: ticker -> display name. Edit freely; the next run picks up new tickers.
# A mix of classic Buffett-style holdings, large technology companies, cyclical and
# troubled businesses (to show what failing looks like), and banks and insurers.
# ---------------------------------------------------------------------------
WATCHLIST = {
    "KO": "Coca-Cola",
    "AAPL": "Apple",
    "AXP": "American Express",
    "MCO": "Moody's",
    "OXY": "Occidental Petroleum",
    "CVX": "Chevron",
    "KHC": "Kraft Heinz",
    "PEP": "PepsiCo",
    "PG": "Procter & Gamble",
    "CL": "Colgate-Palmolive",
    "HSY": "Hershey",
    "JNJ": "Johnson & Johnson",
    "COST": "Costco",
    "WMT": "Walmart",
    "HD": "Home Depot",
    "LOW": "Lowe's",
    "MCD": "McDonald's",
    "NKE": "Nike",
    "V": "Visa",
    "MA": "Mastercard",
    "MSFT": "Microsoft",
    "GOOGL": "Alphabet",
    "AMZN": "Amazon",
    "META": "Meta Platforms",
    "NVDA": "NVIDIA",
    "ORCL": "Oracle",
    "ADBE": "Adobe",
    "TXN": "Texas Instruments",
    "UNP": "Union Pacific",
    "INTC": "Intel",
    "F": "Ford Motor",
    "JPM": "JPMorgan Chase",
    "BAC": "Bank of America",
    "CB": "Chubb",
}

# ---------------------------------------------------------------------------
# Data sources (all free; only the SEC asks requesters to identify themselves)
# ---------------------------------------------------------------------------
# The SEC requires automated requests to declare a name and contact email. The workflow
# reads it from the SEC_USER_AGENT repository variable so the address stays out of the code.
SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "")
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SEC_PAUSE = 0.15                       # stay well under the SEC's 10 requests per second

NASDAQ_HISTORY_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical"
NASDAQ_SUMMARY_URL = "https://api.nasdaq.com/api/quote/{symbol}/summary"   # market cap
NASDAQ_QUOTE_URL = "https://api.nasdaq.com/api/quote/{symbol}/info"         # latest trade (15-min delay)
PRICE_YEARS = 10
BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/130 Safari/537.36",
                   "Accept": "application/json, text/plain, */*"}

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
MARKET_SERIES = {
    "equities": ("NCBEILQ027S", "Market value of U.S. corporate equities ($ millions)"),
    "gdp_nominal": ("GDP", "Nominal GDP ($ billions, annual rate)"),
    "sp500": ("SP500", "S&P 500 index"),
    "treasury_10y": ("DGS10", "10-year Treasury yield (%)"),
    "aaa_yield": ("DAAA", "Moody's Seasoned Aaa corporate bond yield (%), the Y in Graham's formula"),
}
MARKET_HISTORY_START = "1950-01-01"

FISCAL_YEARS = 11          # keep 11 fiscal years so 10 year-over-year changes are available

# ---------------------------------------------------------------------------
# SEC XBRL tags for each figure, in order of preference. Companies label the same
# line differently; the first tag with a value for a given year wins.
# ---------------------------------------------------------------------------
DURATION_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet",
                "RevenuesNetOfInterestExpense"],
    "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold",
                        "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "income_tax": ["IncomeTaxExpenseBenefit"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
    "shares_diluted": ["WeightedAverageNumberOfDilutedSharesOutstanding",
                       "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"],
    "dep_amort": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
                  "DepreciationAndAmortization", "Depreciation"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsForCapitalImprovements"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                         "InterestAndDebtExpense"],
    "rnd": ["ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"],
    "sga": ["SellingGeneralAndAdministrativeExpense"],
    "dividends_paid": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfOrdinaryDividends",
                       "DividendsCommonStockCash", "DividendsCommonStock"],
    "net_interest": ["InterestIncomeExpenseNonoperatingNet", "InterestIncomeExpenseNet"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
}
INSTANT_TAGS = {
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "total_assets": ["Assets"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "long_term_debt_total": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
                             "DebtLongtermAndShorttermCombinedAmount"],
    "long_term_debt_noncurrent": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
                                  "LongTermDebtAndFinanceLeaseObligationsNoncurrent"],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "short_term_borrowings": ["ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings"],
    "shares_outstanding_bs": ["CommonStockSharesOutstanding"],
    "goodwill": ["Goodwill"],                         # Graham's tangible book value leaves these out
    "intangibles": ["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"],
}
UNITS = {"eps_diluted": "USD/shares", "shares_diluted": "shares", "shares_outstanding_bs": "shares"}

# The latest figures from 10-Q reports, so price ratios use the trailing twelve months and the latest
# balance sheet rather than a 10-K that can be up to a year old. Stored in sec_facts.csv as "q_" concepts.
RECENT_CONCEPTS = ["net_income", "eps_diluted", "shares_diluted", "equity", "goodwill", "intangibles"]
RECENT_YEARS = 3               # years of 10-Q figures kept

# SEC Standard Industrial Classification codes treated as banks and insurers, which get
# their own rules (margins, capital spending, and debt mean something different there).
BANK_SIC = range(6000, 6300)
INSURANCE_SIC = range(6300, 6412)

# ---------------------------------------------------------------------------
# Buffett tests. A consistency test passes when the rule holds in at least
# CONSISTENCY_SHARE of the years available (8 of 10).
# ---------------------------------------------------------------------------
CONSISTENCY_SHARE = 0.8
ROE_MIN = 15.0                 # % return on equity
ROIC_MIN = 12.0                # % return on invested capital
GROSS_MARGIN_MIN = 40.0        # % (10-year median)
NET_MARGIN_MIN = 10.0          # % (10-year median); 20% or more is "excellent"
EPS_DOWN_YEARS_MAX = 2         # earnings per share fell in no more than 2 of the last 10 years
CAPEX_TO_NI_MAX = 50.0         # % capital spending / net income (10-year median)
DEBT_YEARS_MAX = 4.0           # total debt / net income
DEBT_TO_EQUITY_MAX = 0.5
INTEREST_COVER_MIN = 8.0       # operating income / interest expense
CURRENT_RATIO_MIN = 1.0
SHARE_GROWTH_MAX = 2.0         # % rise in diluted shares over the period still counts as "not diluting"
RETAINED_RETURN_MIN = 12.0     # % return on retained earnings (Buffettology)
# Banks and insurers
FIN_ROE_MIN = 10.0
BANK_ROA_MIN = 1.0
BOOK_GROWTH_MIN = 6.0          # % a year, book value per share

QUALITY_STRONG = 75            # % of applicable tests passed
QUALITY_MIXED = 50
MIN_TESTS = 6                  # fewer applicable tests than this: "Not enough data"
FIN_MIN_TESTS = 4              # banks and insurers have fewer tests

# ---------------------------------------------------------------------------
# Valuation
# ---------------------------------------------------------------------------
DISCOUNT_RATE = 10.0           # % a year: the return we require
TERMINAL_GROWTH = 3.0          # % a year after year 10
GROWTH_CAP = 12.0              # % a year: the highest growth the base case will assume
GROWTH_FLOOR = -5.0
# Maintenance capital spending (what it costs to stay in place) is not reported. "depreciation"
# counts spending up to the depreciation charge as maintenance and the rest as growth
# investment; "all" treats every dollar of capital spending as maintenance (strictest).
MAINTENANCE_CAPEX = "depreciation"
SCENARIOS = {"Bear": 0.5, "Base": 1.0, "Bull": 1.5}   # multiples of the base growth rate
PE_CAP = 25.0                  # highest P/E the equity-bond method assumes in 10 years
GRAHAM_MULTIPLE = 22.5         # Graham number: sqrt(22.5 x EPS x book value per share)

# ---------------------------------------------------------------------------
# Benjamin Graham (The Intelligent Investor, 1973 edition, chapters 14 and 15)
# ---------------------------------------------------------------------------
# Defensive investor. Graham's size floor was $100 million of annual sales in 1972 dollars, about
# $800 million today with consumer prices up about 8-fold; rounded up to $1 billion here.
GRAHAM_MIN_REVENUE = 1e9
GRAHAM_CURRENT_RATIO = 2.0          # current assets at least twice current liabilities
GRAHAM_EARNINGS_YEARS = 10          # positive earnings in each of the past 10 years
GRAHAM_DIVIDEND_YEARS = 20          # uninterrupted dividends for 20 years (the data holds about 10)
GRAHAM_EPS_GROWTH = 33.3            # % rise in 3-year average EPS over 10 years ("at least one-third")
GRAHAM_PE_MAX = 15.0                # price at most 15 x average earnings of the past 3 years
GRAHAM_PB_MAX = 1.5                 # price at most 1.5 x book value ...
GRAHAM_PE_PB_MAX = 22.5             # ... or P/E x P/B at most 22.5
# Enterprising investor (chapter 15)
GRAHAM_ENT_CURRENT_RATIO = 1.5
GRAHAM_ENT_DEBT_TO_NCA = 1.1        # debt at most 110% of net current assets
GRAHAM_ENT_EARNINGS_YEARS = 5       # no deficit in the past 5 years
GRAHAM_ENT_PRICE_TO_TANGIBLE = 1.2  # price under 120% of net tangible assets per share
# Graham's revised formula (1974): value = EPS x (8.5 + 2g) x 4.4 / Y, Y = today's Aaa bond yield
GRAHAM_BASE_PE = 8.5                # P/E of a company with no growth
GRAHAM_AAA_1962 = 4.4               # the Aaa yield when he wrote the formula
GRAHAM_GROWTH_CAP = 15.0            # % a year, the most growth the formula is given
GRAHAM_MOS = 33.0                   # % margin of safety: buy at two-thirds of value or less
GRAHAM_NET_NET = 2 / 3              # net-net: price at most two-thirds of net current asset value

# Buffett Indicator bands (upper bound in %, verdict, margin of safety required in %).
# The classic cutoffs are often traced to Buffett's 2001 Fortune remarks. The more
# expensive the market, the bigger the discount we ask for before calling a price good.
BUFFETT_BANDS = [
    (50, "Significantly undervalued", 15),
    (75, "Modestly undervalued", 20),
    (90, "Fair value", 25),
    (115, "Modestly overvalued", 30),
    (float("inf"), "Significantly overvalued", 35),
]

# ---------------------------------------------------------------------------
# Berkshire Hathaway's portfolio (quarterly 13F filings)
# ---------------------------------------------------------------------------
BERKSHIRE_CIK = 1067983
BERKSHIRE_FIRST_PERIOD = "2013-06-30"      # 13F filings are machine-readable XML from mid-2013
SEC_SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
SEC_ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/"
OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"     # free CUSIP -> ticker lookup
BERKSHIRE_RAW_FILE = RAW_DIR / "berkshire_13f.csv"
CUSIP_TICKERS_FILE = RAW_DIR / "cusip_tickers.csv"
BERKSHIRE_HOLDINGS_FILE = PROCESSED_DIR / "berkshire_holdings.csv"   # every holding, every quarter
BERKSHIRE_CHANGES_FILE = PROCESSED_DIR / "berkshire_changes.csv"     # buys and sales, quarter by quarter
BERKSHIRE_CURRENT_FILE = PROCESSED_DIR / "berkshire_current.csv"     # latest holdings with their history
BERKSHIRE_NO_CHANGE_PCT = 0.5   # share-count changes smaller than this (%) count as no change
BERKSHIRE_RECENT_QUARTERS = 4   # quarters looked at to say whether Berkshire is trimming or adding
# When Berkshire first bought positions it still holds that predate the 13F XML data (2013Q2).
# Sources: news coverage of Berkshire's holdings (Motley Fool, CNN Money, Bloomberg).
BERKSHIRE_FIRST_BOUGHT = {
    "KO": "1988", "AXP": "1991", "MCO": "2000", "BAC": "2011", "DVA": "2011Q4", "VRSN": "2012Q4",
}

# ---------------------------------------------------------------------------
# Damodaran-style valuation (Aswath Damodaran, NYU Stern)
# ---------------------------------------------------------------------------
DAMODARAN_HOME_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/home.htm"   # monthly implied ERP
DAMODARAN_DATA_URL = "https://pages.stern.nyu.edu/~adamodar/pc/datasets/{name}"
DAMODARAN_RATINGS_URL = "https://pages.stern.nyu.edu/~adamodar/pc/ratings.xls"
# His datasets, by the figure the model takes from each (US files, updated every January).
DAMODARAN_FILES = {
    "betas": ["betas.xls", "betas.xlsx"],        # unlevered beta corrected for cash, by industry
    "margin": ["margin.xls", "margin.xlsx"],     # pre-tax operating margin by industry
    "capex": ["capex.xls", "capex.xlsx"],        # sales / invested capital by industry
    "wacc": ["wacc.xls", "wacc.xlsx"],           # cost of capital by industry (for comparison)
    "indname": ["indname.xlsx", "indname.xls"],  # company -> industry
}
DAMODARAN_ERP_RAW_FILE = RAW_DIR / "damodaran_erp.csv"
DAMODARAN_INDUSTRY_FILE = RAW_DIR / "damodaran_industries.csv"
DAMODARAN_TICKERS_FILE = RAW_DIR / "damodaran_tickers.csv"
DAMODARAN_RATINGS_FILE = RAW_DIR / "damodaran_ratings.csv"
DAMODARAN_REFRESH_DAYS = 30            # industry files change once a year; re-check monthly
DEFAULT_ERP = 4.62                     # his implied ERP on December 1, 2026, used if his page is unreachable
MARGINAL_TAX = 25.0                    # % US federal plus state, the rate taxes converge to by year 10
MATURE_DEBT_SPREAD = 1.0               # % over the risk-free rate for a mature firm's debt (about an A rating)
MATURE_DEBT_WEIGHT = 0.2               # debt share of capital for a mature firm
SIMULATIONS = 1000
# Fallback when his rating table cannot be read: his interest-coverage bands for large
# non-financial firms, with approximate default spreads (%). Used only if the download fails.
FALLBACK_RATINGS = [
    (8.5, "AAA", 0.6), (6.5, "AA", 0.8), (5.5, "A+", 1.0), (4.25, "A", 1.1), (3.0, "A-", 1.2),
    (2.5, "BBB", 1.6), (2.25, "BB+", 2.0), (2.0, "BB", 2.4), (1.75, "B+", 2.8), (1.5, "B", 3.2),
    (1.25, "B-", 3.8), (0.8, "CCC", 6.0), (0.65, "CC", 9.0), (0.2, "C", 13.0), (-1e9, "D", 17.0),
]
