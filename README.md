# Dilute

## How much money does it take to diversify without selling?

An investor can own several exchange-traded funds (ETFs) and still have a large share of their money in one company. Dilute looks inside each fund, adds up those overlapping positions and calculates the smallest contribution that brings every company within a limit chosen by the investor.

The investor enters their ETF holdings, the funds they are willing to buy, a concentration limit and a cash budget. Dilute shows which companies account for the most money, how to allocate a new contribution and how much selling would be needed if the budget falls short.

## An example

Suppose a $10,000 portfolio holds $1,200 of one company through an ETF. The investor wants that company to account for at most 10% of the portfolio. If a second ETF has no exposure to the company, investing $2,000 in it brings the weight down from 12% to 10%.

The investor still has $1,200 exposed to the company. Selling part of the original ETF and reinvesting the proceeds could reduce that dollar amount. Dilute shows both the percentage and the dollars so the investor can see the difference. This example assumes unchanged prices and no other limits blocking the purchase.

## Research questions

- How much more cash does it take to limit every company at once than to address only the largest holding?
- Which matters more for diversification, the number of ETFs or the companies they share?
- How does the cash requirement change as markets become more concentrated?
- How much selling can an investor avoid with a given cash budget?
- How quickly do companies exceed the limit again, and can the next contribution be forecast?

## Data and approach

The study focuses on long-only U.S. equity ETFs. It uses [SEC Form N-PORT holdings](https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets), [fund and share class records](https://www.sec.gov/data-research/sec-markets-data/investment-company-series-class-information) and fund returns. Different share classes of the same company count toward one company limit.

Linear programming finds the least new cash required across eligible ETFs. If no purchase combination can meet the limit, Dilute identifies the constraint and shows what the available budget can achieve.

Historical comparisons measure how often concentration returns after investing. Simulated decisions use only information public at the time. Forecasts of the next contribution are compared with simple estimates based on past contributions.

## What the results mean

The main measure is **new cash required as a percentage of the starting portfolio**. A 20% result means the investor needs $20 of additional investment for every $100 already invested. That cash remains part of the investor’s wealth.

The analysis measures direct company ownership. Company limits alone cannot capture every source of investment risk. Results depend on available funds, disclosure dates and how reliably securities can be matched to companies.

## Run the Streamlit app

From the repository root, use the project environment and the local filing history in `data/`.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Choose **Budget shortfall** under **Holdings source**, then click **Analyze portfolio**. Switch to **Enough cash** and analyze again to see how the budget changes the sale plan. Both scenarios invest $10,000 in IVV, allow purchases of SCHM and SPMD and use a 6% company cap.

For your own portfolio, select **Upload CSV** and supply a UTF-8 file with `ticker` and `value_usd` columns. Enter caps in percent in the app and as fractions in Python and the CLI. For example, 6 in the app corresponds to 0.06 in the CLI.

The ETF list uses the latest complete validation report on or before the selected date. You can also type a ticker and press Enter. The analysis checks all held and selected ETFs against the filing history on the exact analysis date. Changing inputs clears the previous result until you analyze again.

Run `python -m unittest tests.test_app` to check the screen against the Python function using in-memory filings.

### Charts and CSV downloads

The sidebar groups pages into **Portfolio** and **Research**. You can move between them without uploading again or rerunning the optimizer. Results stay in the current Streamlit session. The theme uses Work Sans from Google Fonts and the slate sidebar from the [Streamlit ECharts demo](https://github.com/andfanilo/streamlit-echarts-demo).

- **Overview** shows company exposures, minimum purchases and the source filings for each ETF. Choose an example to download its holdings from the sidebar. You can preview the historical study before running an analysis.
- **Trade plans** compares three alternatives side by side. The **Cash vs. sales** chart shows minimum sales at zero, one-quarter, one-half, three-quarters and all of the budget. Equal ceilings after cent rounding appear once. Blank amounts indicate infeasibility.
- **Stress tests** models separate 20% rallies in up to five of the largest companies. Each bar shows the largest company weight after a rally. Select any modeled company to see losses from a separate 20% decline, including how sales at each cash ceiling change the dollars exposed.

All three portfolio pages use the same dated filings from `analyze_portfolio(..., include_scenarios=True)`. Open **Source filings** for each ETF's holdings date, public release date and accession number.

**Historical funding** reads saved `quarterly.csv` reports under `data/results/research/funding/`. It compares the average cash requirement for all companies and the largest company alone on paired feasible cases. The infeasible share uses all evaluated cases. Generate these reports with `python -m src.cli research funding`.

**Portfolio comparisons** ranks portfolios against IVV, plots ETF count and overlap, and shows savings from expanding purchase lists. Run `python -m src.cli research funding --available-only` to add a separate report using the eligible members of each list. Under **Funding report**, switch between fixed lists and eligible members. The original study remains the default.

**Strategies** shows contributions, sales, cash left, first observed breaches and funding after successful repairs. Generate the reports with `python -m src.cli research compare`.

**Forecasts** reads saved `evaluation` and `reserve` predictions under `data/results/forecast/`. Compare prediction errors, reserve shortfalls and unused cash over all scored dates or restrict the scores to complete purchase lists. Choose a study run, estimate, review date and optionally a portfolio. The table shows the forecast date and target quarter. Early dates can lack training history. Uploaded portfolios have no configured forecast provider, so saved study estimates appear only in the study view.

Select a chart value to inspect its row, then use **Download chart data (CSV)** to export the full chart. Match the row by decision date, cash ceiling or scenario. Columns ending in `_pct` use percentage points, so `8.5` means 8.5%. Chart percentages use four decimals and dollar amounts use cents. Missing values stay blank. The separate exposure and forecast exports preserve source fractions for weights, caps and probabilities.

## Test scenarios

[Examples and expected results](examples/scenarios.csv) lists 11 cases using eight holdings CSVs. The app loads the settings automatically. You can edit them before running the analysis. The scenario table is a reference file. Upload only the individual holdings files.

| Scenario | What to check |
| --- | --- |
| Already diversified | No purchases or sales are required. |
| Budget shortfall and Enough cash | Both require $2,637.99 without sales. Raising the budget from $2,000 to $3,000 reduces minimum sales from $504.82 to zero. |
| Sell with no new cash | Reinvest the sale proceeds with a zero cash ceiling. |
| Shared technology holdings | Inspect how XLK and SMH contribute to the same company exposures. |
| No feasible trades | The available ETFs cannot meet the cap. Cash and sales amounts stay blank. |
| Rally protection | The current plan costs zero. Protecting against the separate rallies requires $1,222.53. |
| Combine repeated lots | IVV and ivv combine into a single $6,000 position. |
| Negative holding, Unknown ticker and Excluded ETF | Check the validation message for each case. |

The expected results use local filings available on **2025-03-31**, with dollar amounts rounded to cents. Changes to historical data or eligibility rules may change these values. For a new installation, follow the [data setup guide](docs/data.md) to prepare the local history.

Run the same **Budget shortfall** case in PowerShell from the repository root.

```powershell
.\.venv\Scripts\python.exe -m src.cli analyze --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --eligible-tickers SCHM SPMD --company-cap 0.06 --cash-budget 2000
```

The automated suite uses small local fixtures and requires no SEC downloads.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

## Command line

From the repository root, run `python -m src.cli` to list commands. Use `python -m src.cli data` for the data pipeline menu. Add `--help` after any command to see its arguments.

| Command after `python -m src.cli` | Purpose |
| --- | --- |
| `data <stage>` | Run a data command such as `data process`, `data history` or `data all`. |
| `validate` | Check a portfolio CSV and the analysis inputs. Use `data validate` to check SEC holdings. |
| `analyze` | Show current company exposures, minimum purchases, budget alternatives, sales and warnings. |
| `exposure` | Inspect company weights in the current portfolio. |
| `optimize` | Find minimum purchases and compare alternatives at a cash ceiling. |
| `stress` | Compare rallies and downside losses across trade plans. |
| `full-universe` | Optimize across all validated ETFs and save the reconciliation report. |
| `research design` | Generate study portfolios and measure quarterly availability for each cap and purchase list. |
| `research funding` | Compare cash requirements, infeasibility and issuer overlap at quarter-end. |
| `research simulate` | Carry ETF positions and cash across quarterly reviews and track the next observed breach. |
| `research compare` | Compare six trading strategies with the same starting holdings and cash reserve. |
| `forecast build` | Pair post-review inputs with minimum top-ups at the next calendar review. |
| `forecast evaluate` | Compare historical benchmarks with ridge and logistic regression on later review dates. |
| `forecast reserve` | Compare historical and gradient-boosted 90th-percentile cash reserves. |

Use `python -m src.cli data` for all data commands. Existing portfolio flags such as `python -m src.cli --optimize` still work.

## Guides

- [Portfolio analysis and optimization](docs/analysis.md)
- [Historical study](docs/research.md)
- [Forecasting and reserve evaluation](docs/forecast.md)
- [Data setup and maintenance](docs/data.md)
