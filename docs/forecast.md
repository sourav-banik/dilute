# Forecasting and reserve evaluation

Run commands from the [repository root](../README.md).

## Build the quarterly forecast dataset

Start with one reference portfolio or omit the filters to cover all 1,404 portfolio, purchase list and cap combinations per date.

```powershell
python -m src.cli forecast build --portfolio-id broad_market --from-period 2019Q4 --through-period 2021Q4
python -m src.cli forecast build
```

The builder replays the minimum-contribution strategy from the validation reports and DuckDB history. It uses the same starting portfolio, one-time reserve and public information as `research simulate`. Defaults are `--starting-value 10000` and `--cash-budget 2000`. Changing the opening quarter restarts the accounts. The last quarter is inclusive. This step prepares data for later modeling.

### Inputs and outcomes

Each row represents one path immediately after its quarterly decision. `current_weight` is the largest company weight after any trade. `overlap` averages the shared company weights across all pairs of ETFs then held. A single ETF has no pair, so overlap stays blank. Weights, overlap and returns are fractions.

- `latest_return_fraction` and `previous_return_fraction` use the two most recent calendar quarters valued by the review date. Each equals total gains divided by opening invested dollars. `marked_through` and `return_public_date` show how recent the valuation is. Missing history stays blank.
- `prior_contribution_usd` is the preceding review's actual contribution. `prior_contributions_usd` sums all contributions before today's decision. `contribution_usd` and `remaining_cash_usd` capture today's purchase and resulting reserve.
- `next_top_up_usd` is the full cash requirement at the next review before its trades, including when the reserve falls short. The target is zero when already compliant. An impossible purchase plan has `next_infeasible=True` and a blank amount. A missing review, pending returns, solver error or end of the selected window leaves both labels blank. Pairing never skips over a gap.
- `outcome_public_date` records the latest public release of the underlying holdings and return reports needed for that outcome. A breach requires the entire purchase list. `outcome_available_date` is the later decision point at which the quarterly target can be used, including when the final filing arrived earlier. Both dates stay blank for unknown outcomes.

For historical evaluation, the outcome review, public release and availability dates must all be strictly before the prediction date. Use `usable_for_feasibility` for the infeasibility label and `usable_for_amount` for cash targets. Keep the outcome fields, next-quarter labels and usability flags out of model inputs.

### Trace a forecast row

Reports go to `data/results/forecast/<first>-<last>/<portfolio_id>/` or the corresponding `all` folder. In the sample run, follow the June 2020 broad-market row with the universe menu and 5% cap to September. The June row's `next_top_up_usd` should match September's `current_required_usd`. The amounts can differ from the cash actually contributed.

In the saved 2019Q4–2026Q3 simulation, the June 30 review used the March quarter's −19.60% return. A $955.37 purchase of IWN brought the largest company to 5% and left $1,044.63 in reserve. The September review required $1,001.61. The latest relevant filing was public September 29, and the September 30 review established the outcome. A refreshed history or a different allocation among equally cheap funds can change the example.

```powershell
$folder = 'data/results/forecast/2019Q4-2021Q4/broad_market'
$rows = Import-Csv "$folder/dataset.csv"
$now = $rows | Where-Object { $_.row_id -eq '2020Q2/broad_market/universe/0.05' }
$next = $rows | Where-Object { $_.row_id -eq $now.outcome_row_id }
$now, $next | Format-Table review_date, current_weight, overlap, latest_return_fraction, contribution_usd, current_required_usd, next_top_up_usd, outcome_public_date
Import-Csv "$folder/positions.csv" | Where-Object { $_.row_id -eq $now.row_id } | Format-List
Import-Csv "$folder/filings.csv" | Where-Object { $_.review_date -eq $now.review_date -and $_.ticker -eq 'IVV' }
```

`positions.csv` records the balances, purchases, series and class IDs, and monthly return sources behind the snapshot. Match the review date and class IDs to `filings.csv` for holdings dates, accessions, public release dates and complete purchase lists.

## Evaluate next-quarter forecasts

Install the requirements in the active virtual environment. To evaluate the sample built above, select its dataset explicitly.

```powershell
python -m pip install -r requirements.txt
python -m src.cli forecast evaluate --dataset data/results/forecast/2019Q4-2021Q4/broad_market/dataset.csv
```

For the full study, build the all-portfolio dataset once and evaluate it. Skip the first command if that dataset already exists.

```powershell
python -m src.cli forecast build
python -m src.cli forecast evaluate
```

The evaluator prefers a single all-portfolio dataset under `data/results/forecast`. If there is only one dataset of any kind, it uses that file. Use `--dataset PATH` to choose among multiple matching runs. The command prints the source path.

### Chronological evaluation

Each prediction date holds out every portfolio, purchase list and cap on that date. The training set expands over time. By default, predictions begin after four distinct training dates qualify. Change this with `--min-train-dates N`. If any usable label from a date is late, the entire date waits until all its usable outcomes have been reviewed, published and available **strictly before** the prediction date. For example, an outcome established on June 30 cannot train a June 30 prediction.

Each model uses current concentration, the company cap, fund count, overlap, recent returns, contribution history, current funding need, reserve, purchase list and current review status. The evaluator fits imputation, scaling and category encoding separately on each training set. Missing history can remain informative through missing-value indicators.

| Question | Historical benchmark | Model | Error measure |
| --- | --- | --- | --- |
| How much cash will be required? | Median required amount per $10,000 | Ridge regression with negative predictions clipped to zero | Mean absolute error in dollars per $10,000 invested on the prediction date |
| Will a positive contribution be required? | Fraction of past outcomes above zero | Logistic regression | Brier score, the mean squared difference between predicted probability and the binary outcome |

Both benchmarks first use the same portfolio, purchase list and cap. If that combination has no history, they use the same list and cap across portfolios, then all training rows. A positive contribution counts even when the existing reserve covers it. Both tasks use finite cash outcomes, including genuine zeros. Impossible and unknown outcomes can receive predictions but never enter training or scores. If training contains only one class, the logistic prediction stays blank and the probability comparison omits that date.

### Evaluation reports

The evaluator creates an `evaluation/` folder beside the input dataset. Lower scores are better. Each scored row carries equal weight. A date with no usable outcomes contributes no evaluation date, even if forecasts were issued.

| File | Contents |
| --- | --- |
| `summary.csv` | Pooled errors, scored rows and distinct evaluation dates for each matched comparison. |
| `folds.csv` | One row per prediction date with training counts, latest training dates, status and scores. Check that all populated `latest_train_*` dates precede `prediction_date`. |
| `predictions.csv` | Row IDs, observed amounts, median and ridge estimates in dollars and per $10,000, historical rates and logistic probabilities. |
| `coverage.csv` | Forecast counts, missing outcomes, zeros, positive top-ups and scores grouped by the purchase list available at the outcome review. |

### Check purchase-list coverage

Both forecast comparisons use `src/forecast/backtest.py` to check the next-review links, apply the publication cutoff and pass only current inputs to each predictor. A linked row must match the portfolio, menu, cap, next quarter, status, cash requirement and source release date. The backtest joins outcomes to predictions after each model runs.

The `outcome_menu_coverage` field separates complete, incomplete and unknown purchase lists at the **next** review. An incomplete list can still establish a $0 requirement when the portfolio is within its cap. If the cap is breached, a missing purchase fund prevents calculation of the minimum. As a result, the scored cases with incomplete lists can disproportionately represent zeros. Check the `complete` row alongside the pooled results. The `unknown` group includes predictions beyond the study window.

This breakdown uses the original forecasts. It does not change the training set, pooled scores or reserve selection. The same evaluation date can appear in multiple groups, so their distinct date counts need not add up to the overall count.

## Compare 90th-percentile cash reserves

Use an existing `forecast build` dataset. The first command automatically chooses the full study when there is one all-portfolio dataset. The second selects the short sample explicitly.

```powershell
python -m src.cli forecast reserve
python -m src.cli forecast reserve --dataset data/results/forecast/2019Q4-2021Q4/broad_market/dataset.csv
```

Both methods use the same expanding training window and strict publication cutoff as `forecast evaluate`. The default minimum is four training dates. Change it with `--min-train-dates N`. Each method estimates the 90th percentile of the full next-quarter top-up per $10,000 invested. Both estimates are converted back to dollars using **the same invested balance at the prediction date**. The reserve estimates are hypothetical. They do not change the simulated trades or draw down the account's remaining cash.

- **Historical** uses the linearly interpolated 90th percentile for the same portfolio, menu and cap. When no history exists for that combination, it falls back to the same menu and cap, then all eligible training rows.
- **Boosted** fits a scikit-learn gradient boosting regressor with quantile loss at 0.90, using the same current inputs and training-only preprocessing as the earlier forecasts. Predictions are bounded below by zero.

The target is a reserve that covers about nine out of ten finite outcomes. A reserve equal to the need counts as covered. A shortfall is the uncovered amount. Unused cash is the excess reserve. The average shortfall and average unused cash include zeros across all paired outcomes. `mean_shortfall_when_short_usd` averages only the misses and stays blank if there were none. Missing and impossible outcomes receive no score.

### Method selection

The comparison uses **90th-percentile pinball loss** per $10,000 invested. For each forecast, the loss is 0.90 times shortfall plus 0.10 times unused cash, each expressed per $10,000. This gives a dollar of shortfall nine times the weight of a dollar left unused. Lower loss is better.

The historical method remains the default. Boosting must meet all three study criteria to replace it.

1. At least eight distinct dates have paired observations.
2. Mean loss falls by at least 5% relative to the historical reserve.
3. The approximate one-sided 95% lower bound on the loss reduction is positive.

The last check resamples blocks of four consecutive scored dates, wrapping at the end of the series. All portfolios and both forecasts for a date stay together. The lower bound is the fifth percentile of 5,000 resampled mean improvements using seed 21. These are study choices. A short history limits the strength of the evidence. Selection happens after scoring and never changes earlier predictions.

Reports are saved in `reserve/` beside the input dataset.

| File | Contents |
| --- | --- |
| `summary.csv` | Each method's shortfall frequency, average shortfall, average unused cash, loss, and paired row and date counts. |
| `selection.csv` | Selected method, reason, reduction in loss, uncertainty bound and thresholds. |
| `predictions.csv` | Starting balance, observed need, both reserve estimates, shortfalls and unused dollars for each row. |
| `coverage.csv` | Reserve scores for each method grouped by purchase-list coverage at the outcome review. |
| `folds.csv` | Review dates, training counts, latest publication and availability dates, and scoring coverage. |
