# Portfolio analysis and optimization

Run commands from the [repository root](../README.md).

## Exposure and optimization code

`src/cli.py` routes commands. `src/inputs.py` validates the portfolio and settings for both Python and the terminal.

| Package | Responsibilities | Tests |
| --- | --- | --- |
| `app.py`, `src/app_pages/` | The entry point owns navigation and portfolio inputs. Each page owns its controls and displays. | `tests/test_app.py` |
| `src/dashboard.py` | Shared charts, downloads, saved report access and the historical funding preview. | `tests/test_app.py` |
| `src/analysis.py` | `analyze_portfolio` combines the dated exposure and trade calculations in a single result. | `tests/test_analysis.py` |
| `src/exposure/` | `filings.py` selects dated holdings and checks coverage. `matrix.py` builds the sparse matrix and calculates company exposure. `commands.py` displays the results. | `tests/exposure/` |
| `src/optimization/` | `optimizer.py` solves purchase and sale plans. `stress.py` models rallies. `universe.py` runs and audits the full universe. `commands.py` displays the results. | `tests/optimization/` |

For Python use, import calculations from the packages directly.

```python
from src.exposure import build_weight_matrix, portfolio_exposure
from src.optimization import optimize_purchases, minimize_sales, compare_rallies, run_universe
```

Run the two suites separately or use the last command for all tests, including the data pipeline and shared CLI.

```powershell
python -m unittest discover -s tests/exposure
python -m unittest discover -s tests/optimization
python -m unittest discover -s tests
```

## Run a complete current analysis

With the local filing history built, run the example portfolio through the shared analysis function.

```powershell
python -m src.cli analyze --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --eligible-tickers SCHM SPMD --company-cap 0.06 --cash-budget 2000
```

The equivalent Python call accepts a mapping of ticker symbols to USD balances, a CSV path, or an open CSV text stream.

```python
from src.analysis import analyze_portfolio

result = analyze_portfolio(
    {"IVV": 10000},
    analysis_date="2025-03-31",
    eligible_tickers=["SCHM", "SPMD"],
    company_cap=0.06,
    cash_budget=2000,
)
print(result.exposures.head(10))
print(result.status, result.minimum_purchases.required_cash_usd)
print(result.minimum_purchases.purchases_usd, result.shortfall_usd)
for option in result.budget_alternatives:
    print(option.cash_ceiling_usd, option.minimum_concentration.max_weight)
    print(option.minimum_sales.total_sales_usd, option.minimum_sales.sales_usd)
    print(option.minimum_sales.purchases_usd)
for warning in result.warnings:
    print(warning)
```

The function reads one validated holdings snapshot for the held and eligible ETFs. It returns a `PortfolioAnalysis` without printing or saving files. Pass `data_dir` to change the data root.

| Result | Meaning |
| --- | --- |
| `portfolio_value_usd`, `exposures` | Invested value excluding the reserve, plus current company dollars and weights sorted by weight. |
| `minimum_purchases` | Minimum new cash, ETF buys and company tables before and after buying. The budget does not constrain this calculation. |
| `status`, `shortfall_usd` | The buy-only result is `feasible`, `insufficient_cash` or `impossible_limit`. An impossible plan has no cash amount. Sales can still be feasible. |
| `budget_alternatives` | Independent plans starting from the original holdings at zero cash and at the supplied positive budget. Each ceiling has a buy-only minimum-concentration plan and a minimum-sales plan with reinvestment. |
| `minimum_sales` | The minimum-sales plan at the requested ceiling. Check its `feasible` flag before using its trades. |
| `warnings`, `forecast` | Warnings about uncertain issuer matches, funding or feasibility, and an optional next-quarter estimate. |

The default ceiling is zero. In Python, passing `cash_budget=None` skips the budget alternatives. Invalid inputs and missing or ineligible filings raise errors before any forecast is requested.

Forecasts are opt-in. The default call requires no forecast files and returns `forecast=None`. To supply an estimate, pass a `forecast_provider` callable that accepts a copy of the current analysis and returns `CashForecast(top_up_usd, positive_probability, reserve_usd)` or `None`. The provider is responsible for matching the portfolio, date and settings. Missing or failed estimates add a warning while preserving the current results. Historical study predictions are never attached automatically.

## Validate a portfolio

The CLI can validate the two-position `examples/inspection-only.csv` portfolio without a filing database.

```powershell
.\.venv\Scripts\python.exe -m src.cli validate --portfolio examples/inspection-only.csv --analysis-date 2025-03-31 --eligible-tickers VTI RSP --company-cap 0.10 --cash-budget 2000
```

The starting portfolio totals **$10,000.00**. The $2,000 cash budget is available for new purchases and is excluded from that total.

- Enter holdings and budget in USD as nonnegative amounts in whole cents, such as `3000.50`. Omit currency symbols and thousands separators.
- At least one holding must have a positive value. Repeated tickers are combined.
- Use `YYYY-MM-DD` for the analysis date and separate eligible purchase tickers with spaces. A purchase ticker can be absent from the portfolio.
- Enter the company cap as a fraction greater than 0 and at most 1. For example, `0.10` means 10%.

## Calculate company exposure

With the filing history built, run the following command for your portfolio and analysis date.

```powershell
.\.venv\Scripts\python.exe -m src.cli exposure --portfolio examples/inspection-only.csv --analysis-date 2025-03-31
```

The command lists each company by dollar exposure, largest first, with its portfolio weight and match status. Every positive holding needs a unique public filing and must pass the stock exposure checks. Use `--data-dir` for a different data root.

For existing holdings only, the report can inspect direct stocks when a fund was excluded for multiple ticker registrations or unmeasured derivatives. It requires one dated series and class confirmed in the public filing, ETF evidence, complete position values and no shorts. The report warns about these funds and omits derivative exposure. A missing or still ambiguous match stops the calculation. Research and optimization continue to require `optimization_eligible=True`.

For the March 31, 2025 example, VOO and VTI each have two directory registrations. Only one class per ticker matches the public December 31, 2024 holdings. Both funds contain swaps, so the report shows direct company holdings with a warning.

`src/exposure/matrix.py` builds a sparse matrix with company IDs as rows and ETF tickers as columns. Each entry is a fraction of the ETF's net assets. Multiplying by the ETF balances gives company dollars. Dividing by the entire starting portfolio gives each company's weight. For example, $6,000 × 10% plus $4,000 × 5% gives **$800**, or **8%** of $10,000.

Cash inside a fund and other excluded instruments remain in the denominator. Direct company weights can therefore sum to less than 100%. The separate cash budget and proposed purchases have no effect on current exposure.

## Minimize new purchases

Run `optimize` with a portfolio, analysis date, eligible purchase tickers and a company cap. Add `--cash-budget` to compare the minimum contribution with the available cash and calculate two alternatives under that ceiling.

```powershell
.\.venv\Scripts\python.exe -m src.cli optimize --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --eligible-tickers SCHM SPMD --company-cap 0.06 --cash-budget 2000
```

The optimizer requires validated holdings and purchase funds for that date. The VTI and VOO example above is for direct stock inspection only. A current holding can receive additional purchases only if its ticker also appears in `--eligible-tickers`.

`src/optimization/optimizer.py` uses SciPy's HiGHS linear solver. It minimizes total new cash while keeping every purchase nonnegative. For each company, its starting dollars plus exposure from all purchases must stay at or below the cap times the final portfolio value. This includes companies held only by the purchase funds.

The result reports the minimum in dollars and as a percentage of the starting portfolio. A compliant portfolio needs zero cash. An infeasible result means no finite combination of the allowed purchases satisfies every cap. A budget shortfall means a solution exists and requires more cash than the supplied budget.

Purchases are continuous dollar amounts, with unchanged prices and no trading costs. Company weights are checked using the full solution. The CLI rounds amounts for display, so cent-rounded trades can differ slightly from the calculated plan.

### Compare concentration and sales at a cash ceiling

With a positive cash budget the command shows both the zero-cash baseline and the supplied ceiling. Use `--cash-budget 0` for just the baseline. Omitting the budget runs only the minimum contribution calculation.

Each alternative starts from the original holdings. Read them as separate plans.

- **Without selling**, `minimize_concentration` minimizes the largest company weight across the portfolio. This can leave money unspent if investing more would increase concentration.
- **With reinvestment**, `minimize_sales` minimizes total ETF dollars sold to meet every company cap. Any held ETF can be sold up to its current balance. Purchases are restricted to the eligible list and must equal sales proceeds plus the new cash used. If no combination can meet the cap, the plan is infeasible.

When several allocations reach the same optimum, both calculations prefer the one using the least new cash. Increasing the ceiling leaves every previously feasible plan available, so minimum required sales cannot increase.

For example, suppose a $10,000 portfolio holds one ETF with 12% in a company. The cap is 10% and the purchase fund has zero exposure to that company. Assuming all other companies stay within the limit, the results are

| Cash ceiling | Lowest maximum weight without sales | Minimum sales to meet cap | Purchases with reinvestment |
| ---: | ---: | ---: | ---: |
| $0 | 12.0000% | $1,666.67 | $1,666.67 |
| $1,000 | 10.9091% | $833.33 | $1,833.33 |
| $2,000 | 10.0000% | $0.00 | $2,000.00 |

## Stress test separate 20% company rallies

Use the same example CSV to compare the cheapest purchases for today's cap with a single purchase plan that meets the cap today and after each rally.

```powershell
.\.venv\Scripts\python.exe -m src.cli stress --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --eligible-tickers SCHM SPMD --company-cap 0.06 --top-companies 5
```

By default Dilute selects the five largest companies by starting portfolio weight. Change the count with `--top-companies`. Both plans use the same selected companies and eligible ETFs. Each scenario starts fresh after purchases, raises one company's price by 20% across all funds and holds everything else fixed. There are no sales or trades after the move. An optional `--cash-budget` shows any shortfall for each plan.

An ETF with weight `q` in the rallying company grows by a factor of `1 + 0.20q`. The company's portfolio weight changes from `w` to `1.20w / (1 + 0.20w)`. All other company weights can only fall. The optimizer therefore sets the starting limit for each selected company to `cap / (1 + 0.20 × (1 − cap))` and keeps the original cap for every other company. `src/optimization/stress.py` checks the result by repricing each ETF and recalculating every company weight.

For a 10% cap the starting limit is **8.474576…%**. In the $10,000 example above, a $2,000 purchase brings the company to 10% today but leaves it at 11.7647% after the rally. Investing $4,160 instead brings it to exactly 10% after the rally ($1,440 of $14,400), assuming the other limits hold.

### Compare downside losses

```powershell
python -m src.cli stress --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --eligible-tickers SCHM SPMD --company-cap 0.06 --cash-budget 2000
```

The CLI also reports a separate 20% decline for each selected company. In **Stress tests**, choose any modeled company, including one introduced by purchases. With other prices fixed, the loss equals 20% of that company's post-trade dollars. The ending invested value equals the starting investment plus external cash used minus that loss. Sale proceeds are reinvested and count only once. Cash outside the portfolio is excluded.

For the same table in Python, call `src.analysis.downside_table(result, company_id)` with an analysis from `analyze_portfolio(..., include_scenarios=True)`. A negative avoided loss indicates increased exposure. The cap check covers all companies immediately after trading. The lowest-concentration plan can still exceed the cap. An infeasible plan has blank loss amounts.

## Optimize across the full eligible universe

Use the example portfolio in `examples/broad-market.csv` to run a buy-only calculation for one decision date.

```powershell
.\.venv\Scripts\python.exe -m src.cli full-universe --portfolio examples/broad-market.csv --analysis-date 2025-03-31 --company-cap 0.06 --cash-budget 2000
```

Dilute selects every ETF class with `optimization_eligible=True` in the dated holdings validation. This includes eligible funds already held. The command selects the purchase menu automatically, so omit `--eligible-tickers`. It uses only filings public by the decision date and requires no subsequent returns. Every positive starting position must also have a validated filing.

| Outcome | Interpretation |
| --- | --- |
| `feasible` | The minimum fits the budget, including when zero purchases are needed. Omitting the budget tests feasibility alone. |
| `insufficient_cash` | A plan exists. The report shows the full contribution needed and how much more cash it requires than the budget. |
| `impossible_limit` | No finite combination of eligible purchases satisfies every company limit. |
| `incomplete_data` | The screen, portfolio or company exposures could not be verified. The report records the reason and skips optimization. |

Each run writes a separate timestamped folder under `data/results/universe/`. With `--data-dir`, reports go under the selected data root.

- `summary.json` records the inputs, outcome, eligible ticker and distinct series counts, exclusions, company count, uncertain matches, matrix density and process peak memory in bytes. Times in seconds separate loading, optimization and reconciliation. Total calculation time excludes report writing.
- `funds.csv` lists the validated ETF classes and dated filings when available. For a finite plan it includes starting balances, unrounded purchases and final balances in USD.
- `companies.csv` records every modeled company for a finite plan, including companies with zero final exposure. Dilute reconstructs final balances from the trades, multiplies each balance by its original company weights and groups the dollars by issuer. It divides by the final portfolio value and checks every weight against the optimizer and the cap with an absolute tolerance of `1e-10` in weight fractions. For a budget shortfall this checks the fully funded plan.
