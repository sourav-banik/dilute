# Historical study

Run commands from the [repository root](../README.md).

## Define the historical study

Run the study design for all quarters, or select a single quarter for inspection.

```powershell
python -m src.cli research design
python -m src.cli research design --period 2025Q1
```

The command reads the full `classes.csv` and `summary.csv` reports in `data/processed/validation/`. Run `python -m src.cli data validate` if those reports are missing or the underlying data has changed. Use `--data-dir` for another data root.

### Starting portfolios

| Reference | ETFs | Initial allocation |
| --- | --- | --- |
| Broad market | IVV | 100% |
| Growth | IWF | 100% |
| Technology | XLK | 100% |
| Dividends | DVY | 100% |
| Equal weighting | RSP | 100% |
| Mixed | IVV, IWF, XLK, DVY, RSP | 20% each |

The other 150 portfolios comprise 50 each with 2, 3 and 5 ETFs. Each ETF gets an equal share of its portfolio. The generator uses seed `201904` and samples without replacement within a portfolio. It rejects duplicate fund sets, including permutations and the mixed reference.

`src/research/baseline_2019Q4.csv` fixes the sampling pool to the 332 classes that passed holdings validation on December 31, 2019. It contains the ticker, SEC series ID and class ID from that quarter's validation report. The draw stays fixed across quarters. A renamed class keeps its identity. A different class reusing its ticker cannot replace it. This design tracks the original cohort, so funds launched later can enter the universe purchase list but cannot enter the starting portfolios.

### Purchase lists and caps

| List | Eligible purchases |
| --- | --- |
| `core` | IVV, IJH and IJR |
| `expanded` | Core plus IWF, IWD, XLK, DVY and RSP |
| `universe` | Every ETF passing holdings validation on the decision date |

Each quarter has **156 portfolios × 3 purchase lists × 3 caps (5%, 7.5%, 10%) = 1,404 planned combinations**. Each fixed list requires every named class. A missing portfolio member or required purchase class makes the affected combinations unavailable. A gap in the quarter's data makes all 1,404 combinations unavailable. Future returns play no role in selection.

### Study reports

Results go to `data/results/research/design/all/` or a separate folder such as `data/results/research/design/2025Q1/` for single-quarter runs. Repeating a run refreshes the same reports.

| File | Contents |
| --- | --- |
| `portfolios.csv` | One row per portfolio, including original tickers, series and class IDs, weights and random seed. |
| `menus.csv` | The three dated lists, resolved tickers, missing members and any data gap. |
| `available.csv` | Combinations with complete inputs for optimization. |
| `unavailable.csv` | Combinations excluded from optimization and the reason for each. |
| `summary.csv` | Planned, available and unavailable counts by quarter. |

Multi-fund fields use `|` between entries. Caps and weights are fractions. Availability measures data coverage only.

```powershell
Import-Csv data/results/research/design/all/summary.csv | Format-Table -AutoSize
python -m unittest discover -s tests/research
```

## Compare quarterly funding needs

Run a single quarter for inspection or omit `--period` for the full history. Open the offline chart in a browser to filter by purchase list and cap.

```powershell
python -m src.cli research funding --period 2025Q1
python -m src.cli research funding
Invoke-Item data/results/research/funding/all/quarterly.html
```

The command uses the same portfolio definitions and full validation reports as `research design`. It also needs the current DuckDB history. It rebuilds the combinations in memory and checks each quarter's ETF identities against the public filings. It does not require future returns or a prior design export.

Every portfolio starts each decision quarter-end at **$10,000** with equal ETF balances. Change this for the entire run with `--starting-value 25000`. Each comparison starts fresh, without prior contributions, market returns or sales. The measurement is required new cash divided by the starting value.

- **Initial largest company only** uses the eligible ETF with the smallest weight in that issuer. For a starting weight `w` above the cap and a minimum purchase weight `m` below the cap, the required fraction is `(w − cap) / (cap − m)`. If no eligible ETF is below the cap the single-company problem is infeasible. The first company ID in sorted order breaks a tie for largest.
- **All companies** uses the same portfolio, cap and menu with every modeled issuer constrained, including companies held only in purchase funds. The extra cash fraction is the difference when both plans are feasible.
- **Holdings overlap** averages across all pairs of starting ETFs. For each pair, sum the smaller of the two weights for every company. Weights use direct holdings as a share of fund NAV. A one-fund portfolio has no pair, so its overlap is blank.

### Compare the eligible members of each list

```powershell
python -m src.cli research funding --available-only
```

This optional run uses the members of each purchase list that pass the existing screen on the decision date. For instance, a core list missing IJH and IJR allows only IVV. An empty list, missing initial holding or data gap still makes the case unavailable. The portfolios, class identities, caps and eligibility rules are unchanged. The fixed-list study, simulations and forecasts retain their original definitions.

The additional output goes to `data/results/research/funding/available-all/` or `available-YYYYQn/` with a period filter. In Streamlit choose **Portfolio comparisons** and change **Funding report**. Check the menu sizes before comparing dates. The available members can change each quarter.

### Reading the reports

Results go to `data/results/research/funding/all/` or the selected quarter's folder. Each quarter gets equal starting capital per portfolio. Each available portfolio, cap and purchase list combination counts once in the pooled chart. The mix of available cases can change over time.

| File | Contents |
| --- | --- |
| `cases.csv` | All planned combinations, starting exposure, ETF count, overlap, both statuses, dollar requirements, cash fractions and any gap reason. |
| `menus.csv` | Dated eligible members, missing tickers and filing gaps. |
| `portfolio_pairs.csv` | Each portfolio compared with broad market (IVV) at the same date, cap, starting balance and menu. Positive differences mean more funding or higher infeasibility. |
| `menu_pairs.csv` | All three nested menu comparisons for each portfolio, date and cap. Positive differences mean cash saved or reduced infeasibility. |
| `quarterly.csv` | Counts, paired mean cash fractions, mean incremental funding and the two infeasible shares by quarter. |
| `comparisons.csv` | The same comparisons within each quarter, menu and cap, plus Spearman rank correlations of fund count and overlap with funding and infeasibility. |
| `quarterly.html` | Offline chart with a pooled view and nine menu and cap filters. Hover over points for values and sample sizes. |
| `quarterly.svg` | Standalone chart of the pooled quarterly results. |

Both pair reports retain statuses and leave dollar differences blank unless both plans are feasible. A true zero remains zero. Changes in infeasibility use the difference of two binary indicators in percentage points, averaged over pairs where both were evaluated. The dashboard excludes identical lists from expansion statistics. Newly feasible cases are counted separately. Each mean uses its own matched sample. Use the date, cap and menu filters to compare a common setting.

The chart compares mean cash fractions only for cases feasible under both rules. It includes portfolios that already meet the cap at zero cost. An infeasible rule has a blank cash requirement. Its infeasible share uses all evaluated cases, including impossible ones. Unavailable combinations and solver errors count separately and enter neither denominator. A gray band indicates no observations for that measure. A loading or solver failure returns a nonzero exit code after writing the reports.

For the rank comparisons both predictors use the same multi-fund portfolios. Funding uses feasible all-company cases. Infeasibility uses all evaluated cases with a binary indicator. A constant variable or an insufficient sample gives a blank correlation. These are descriptive associations within each group.

## Carry positions across quarterly reviews

Start with one reference portfolio over several quarters. Each portfolio runs independently under all three caps and all three purchase lists. Omit the filters for the full study.

```powershell
python -m src.cli research simulate --portfolio-id broad_market --from-period 2019Q4 --through-period 2021Q4 --starting-value 10000 --cash-budget 2000
python -m src.cli research simulate
```

The simulation uses the full holdings validation reports and the current DuckDB history. It reads the monthly returns directly from public filing versions. Choose at least two consecutive quarter-ends. Include additional reviews after the quarter of interest to allow time for disclosures.

### Review policy

1. At the first review, split $10,000 equally across the starting ETFs and keep a one-time $2,000 reserve outside the portfolio. Both amounts are configurable. A portfolio missing a starting class stays unavailable. There are no later resets or automatic replenishments.
2. At each review, match returns by SEC series ID and class ID, using only reports and amendments released by that date. Compound the three calendar months of total returns for each held class. Advance through consecutive quarters for which every held position has a complete return. A missing, invalid or ambiguous month blocks that quarter. Once recorded, earlier valuations and trades stay fixed.
3. Use the most recent jointly valued balances plus subsequent purchases at cost. Measure company exposure with the holdings public by the review date. The valuation date in `marked_through` can lag the review date. When no new quarter can be valued, flag `pending_returns` and defer the decision. Missing holdings also prevent a trade.
4. Record a breach before trading. If the minimum eligible purchases can restore the cap within the reserve, execute them and deduct that amount. Retain the reserve when cash is insufficient, the limit is infeasible or a required purchase fund is missing. There are no sales, partial repairs, cash interest or trading fees.
5. After the simulation, identify the next observed pre-trade breach following each compliant review. `observed_after_gap` means an intervening review was missing. `censored` and `censored_with_gap` mean the remaining observations contain no breach. An unresolved breach cannot start a new compliant interval.

For example, if January–March returns first become public in May, a March review cannot use them. The June review can recognize those gains. A June purchase first earns returns in July. The lagged balances are estimates based on public reports, which can differ from contemporaneous market values.

### Simulation reports

Reports go to `data/results/research/simulation/<first>-<last>/<portfolio_id>/`. The last folder is `all` for an unrestricted portfolio run. Rerunning a selection refreshes its files.

| File | Contents |
| --- | --- |
| `reviews.csv` | Review and valuation dates, pre-trade breach, excess in percentage points, funding need, actual contribution, remaining reserve, post-trade compliance and subsequent breach. |
| `trades.csv` | Each executed ETF purchase with its date, ticker, SEC identifiers and dollar amount. |
| `ledger.csv` | Opening invested value, portfolio gains, new contributions, close, reconciliation difference and the review when returns became observable. |
| `positions.csv` | Per-class opening balance, compounded return, latest release date, monthly source accessions, gains, purchases and close for verified intervals. |

The opening review's purchases are included in the first interval's opening balance. Every verified interval must satisfy **opening invested value + portfolio gains + new contributions = closing invested value**. Contributions are transfers from the reserve. The program checks the reserve and continuity between quarters separately. Unobserved gains and closing values stay blank, including at the end of the study when reports are still pending.

```powershell
$folder = 'data/results/research/simulation/2019Q4-2021Q4/broad_market'
Import-Csv "$folder/ledger.csv" | Where-Object { $_.status -eq 'verified' } | Select-Object -First 5
Import-Csv "$folder/trades.csv" | Format-Table -AutoSize
```

## Compare six strategies

Run a single reference portfolio first, or omit the filters for all 156 portfolios, three purchase lists and three caps. Each of the 1,404 combinations has six independent accounts, giving 8,424 paths in a full run.

```powershell
python -m src.cli research compare --portfolio-id broad_market --from-period 2019Q4 --through-period 2021Q4 --starting-value 10000 --cash-budget 2000
python -m src.cli research compare
```

All strategies start with the same equal-weighted ETF balances and one-time external reserve. They use the quarterly disclosure and valuation rules above. Unused cash carries forward. A purchase plan that cannot be fully funded leaves the account unchanged.

| Strategy | Action at a review |
| --- | --- |
| `do_nothing` | Hold the original ETFs and leave the reserve untouched. |
| `equal_purchases` | Find the smallest contribution that meets every cap when split equally across all ETFs on the purchase list. |
| `minimum` | Buy the least expensive allocation that satisfies the cap, as in `research simulate`. |
| `buffer` | Target one percentage point below the cap for every company. At a 10% cap, start buying above 9%. |
| `stress_aware` | Buy enough to meet the cap now and after separate 20% rallies in each of the five largest positive company exposures at the review. |
| `buy_and_sell` | Minimize ETF sales subject to the remaining cash ceiling, then minimize new cash among equally small sales. Reinvest all proceeds. |

### Reading the comparison

Open **Strategies** in Streamlit for the matched summary and first-breach timing. The timing distribution includes only paths with a recorded breach after opening. The repair table follows a selected strategy on its own observable dates. It pairs a successful repair with the next observed breach, even if an unavailable menu prevents a trade. A gap can delay detection. A missing next date means the observation window ended without another recorded breach. A missing funding amount means the calculation was unavailable. The CSV distinguishes the strategy's cash requirement from its funded contribution.


The terminal and `summary.csv` show one row per strategy. Dollar columns average cumulative external contributions, cumulative gross sales and ending cash across matched starting portfolios, menus and caps. These totals include opening trades. Reinvested sale proceeds never count as a contribution. Groups need observable opening holdings and a complete opening menu. A solver error excludes the whole group. Later gaps remain visible in the reports.

All strategies are scored against the original cap. The opening breach is recorded separately. Breach frequency is the fraction of follow-up reviews above the cap **before trading**, pooled across dates observed for all six strategies within each group. A persistent breach counts at each observed review. Time to first breach counts calendar quarters from the start, including any gaps. The table reports the median among paths with an observed breach. Paths without a breach have a blank first-breach time. A missing observation never counts as compliance.

An incomplete purchase list can prevent a trade even when all six strategies can measure concentration. Check the following fields in `summary.csv` to see how often that happened.

| Field | Interpretation |
| --- | --- |
| `paired_reviews_with_menu` | Shared follow-up observations with a complete purchase list. Subtract this count from `paired_reviews` to find observations with a missing fund. |
| `breach_frequency_with_menu` | Fraction of those complete-list observations above the cap. Blank when none qualify. Earlier trading decisions remain unchanged. |
| `blocked_reviews` | Reviews where this strategy reached its trading threshold and a missing purchase fund prevented planning. This count uses the strategy's own observed reviews, including dates other strategies missed. |

Reports are in `data/results/research/strategies/<first>-<last>/<portfolio_id>/`, with `all` for the full portfolio set.

| File | Contents |
| --- | --- |
| `summary.csv` | Six strategy rows with dollar averages, paired breach rates, median times and coverage counts. |
| `comparison.csv` | One row per portfolio, purchase list, cap and strategy. Includes cumulative dollar totals, opening breach, all observed outcomes and `paired_` outcomes for shared review dates. |
| `reviews.csv` | Public valuation dates, cash, observed concentration, trading status and missing data. |
| `trades.csv` | Dated ETF buy and sale orders, amounts and provisional status. |

Sale amounts remain provisional until the trade quarter's returns become public. If losses leave less available to sell than ordered, the simulation limits the sale to the available holding and reduces reinvestment proportionally. Earlier decisions stay fixed. The summary includes provisional sales and shows their amount separately.
