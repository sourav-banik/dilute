# Data setup and maintenance

Run commands from the [repository root](../README.md).

## Project data

All `src.cli data` commands default to the repository's `data/` folder. Pass `--data-dir` to use another root containing the same subfolders. Git ignores local data and generated reports.

Run `python -m src.cli data` from the repository root to list the commands. Add `--help` after a command to see its options.

To rebuild the database and return reports from existing Parquet tables and ETF screens, start at `history`. This skips all downloads.

```powershell
.\.venv\Scripts\python.exe -m src.cli data all --from-stage history
```

To run the entire pipeline, replace the sample SEC contact with your name and email.

```powershell
.\.venv\Scripts\python.exe -m src.cli data all --user-agent "Your Name you@example.com"
```

The pipeline runs `collect`, `process`, `universe`, `history` and `returns` in order. It stops when a stage reports gaps or errors. Use `--from-stage` to resume at that stage. Run `trace` and `companies` separately for individual lookups.

`src/data/commands.py` defines the data commands and runs the pipeline. Use `python -m src.cli data process` for an individual command. SQL files live in `src/data/sql/` and data tests in `tests/data/`. Run `python -m unittest discover -s tests/data` for the data suite.

| Location | Contents |
| --- | --- |
| `data/sec/` | Original archives, class snapshots, download manifest and optional release dates |
| `data/processed/nport/` | Quarterly Parquet tables and processing summaries |
| `data/processed/universe/` | Dated ETF screens and exclusion reports |
| `data/processed/dilute.duckdb` | Filing history and views over the local Parquet files |
| `data/processed/returns/` | Return and coverage reports |
| `data/processed/validation/` | Final eligibility, exposure reconciliation and quarterly counts |

If you already have the processed history, you can query filings, trace holdings, match companies and calculate returns without downloading the archives again. After moving the project or its data, run `python -m src.cli data history` once to update DuckDB's file paths. If you supplied release-date overrides, keep `data/sec/public_releases.csv` with the data before rebuilding. Reprocessing the archives or rerunning the ETF screen requires the original SEC inputs.

## Collect SEC data

From the repository root, replace the sample name and email with your own [SEC user agent identification](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data). Run this command in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m src.cli data collect --user-agent "Your Name you@example.com"
```

The collector reads the [N-PORT](https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets) and [series and class](https://www.sec.gov/data-research/sec-markets-data/investment-company-series-class-information) listings on each run. It streams files to `data\sec` and keeps temporary downloads there too. Allow roughly 12 GB plus room for new releases.

| Path under `data\sec` | Contents |
| --- | --- |
| `nport\` | Quarterly ZIP archives from 2019 Q4 onward, kept compressed |
| `series_class\` | Annual CSV and XML files from 2010 onward |
| `manifest.csv` | Dataset, period, source URL, relative filename, status, gap reason and byte count |

The manifest tracks each format separately through the latest listed period. A missing link points to the SEC listing. If discovery fails, a gap with a blank period indicates that coverage could not be established for that listing.

The command returns 0 when all files are present and 1 when gaps remain. Check the gaps in PowerShell after the run.

```powershell
Import-Csv data\sec\manifest.csv | Where-Object status -eq 'gap' | Format-Table dataset, period, gap_reason -Wrap
```

Rerun the command to retry gaps. The manifest stores the SEC response's `ETag` and `Last-Modified` headers when available. Conditional requests check for revisions at the same URL. Without these headers, a matching URL, filename and byte count allow local reuse. Add `--refresh` to `collect` or `all` to download every listed file again, including cached files from older manifests. This can transfer the full archive. Each replacement must pass the transfer and file-format checks first.

## Process N-PORT filings

Start with one quarterly archive and trace a filing from that quarter.

```powershell
.\.venv\Scripts\python.exe -m src.cli data process --period 2019Q4
.\.venv\Scripts\python.exe -m src.cli data trace --period 2019Q4 --accession 0001752724-19-184321
```

In the [2019 Q4 archive](https://www.sec.gov/files/dera/data/form-n-port-data-sets/2019q4_nport.zip), this accession belongs to the SPDR Portfolio Mid Cap ETF, series `S000006986`. It reports **$1,677,274,281.02** in net assets as of September 30, 2019. The trace shows the first ten positions by holding ID. Use `--limit` to see more. To check a specific position, run

```powershell
.\.venv\Scripts\python.exe -m src.cli data trace --period 2019Q4 --accession 0001752724-19-184321 --holding-id 17185489
```

Holding `17185489` is Emergent BioSolutions Inc, CUSIP `29089Q105`, with a reported value of **$1,559,982.92**. Omit `--accession` to select the first accession in a quarter with both net assets and holdings.

Process every N-PORT release in `data\sec\manifest.csv` with

```powershell
.\.venv\Scripts\python.exe -m src.cli data process
```

Each quarter has its own folder under `data\processed\nport`. The quarter refers to the SEC archive, which can contain filings with earlier report dates.

| Parquet file | Contents and keys within a quarter |
| --- | --- |
| `SUBMISSION.parquet` | Filing type, filing date and report dates by `ACCESSION_NUMBER` |
| `FUND_REPORTED_INFO.parquet` | Series, assets, liabilities and net assets by `ACCESSION_NUMBER` |
| `FUND_REPORTED_HOLDING.parquet` | Positions by `ACCESSION_NUMBER` and `HOLDING_ID`, including issuer, CUSIP, value, currency, classification and percentage |
| `IDENTIFIERS.parquet` | Tickers, ISINs and other identifiers by `HOLDING_ID` and `IDENTIFIERS_ID` |
| `MONTHLY_TOTAL_RETURN.parquet` | Class ID and three reported monthly returns by `ACCESSION_NUMBER` and `MONTHLY_TOTAL_RETURN_ID` |

The [SEC data dictionary](https://www.sec.gov/files/nport_readme.pdf) defines the selected fields. The processor keeps SEC column names, preserves identifiers as text, stores dates as dates and uses fixed-point decimals for amounts, percentages and returns. Percentages and returns retain their reported scale. Multiple identifiers may describe a single holding. Group them by holding before summing position values.

The processor stages one TSV at a time and validates every changed Parquet table before publishing any replacements. Allow space for the changed tables, the largest uncompressed TSV and DuckDB scratch files alongside your existing data. The completion marker `summary.json` records source checksums, row counts and file sizes. Publication moves the previous files aside and restores them if a replacement fails. If a process is killed during publication, the missing marker prevents the quarter from being treated as complete. Inspect any remaining `.build-*` folder for backups and rerun processing. Use `--force` to rebuild all tables for a quarter.

### Recover from a Parquet read failure

If a read or ZSTD decompression error persists, use the quarter in the failing **file path**. For example, to check the 2020Q1 files and rerun the returns report, run

```powershell
.\.venv\Scripts\python.exe -m src.cli data process --period 2020Q1 --repair
.\.venv\Scripts\python.exe -m src.cli data history
.\.venv\Scripts\python.exe -m src.cli data returns
```

The repair check reads every column and checks the row count, including when the file size still matches. With an unchanged source ZIP and a completed summary it rebuilds only missing, mismatched or unreadable tables. Each new Parquet file passes a full read before replacing the existing file. The check verifies readability and row counts, not the accuracy of each value.

## Screen the ETF universe

Run a single quarter first, then omit `--period` to screen all filing quarters.

```powershell
.\.venv\Scripts\python.exe -m src.cli data universe --period 2019Q4
.\.venv\Scripts\python.exe -m src.cli data universe
Import-Csv data\processed\universe\summary.csv | Format-Table period, status, eligible_tickers, eligible_series, excluded
Import-Csv data\processed\universe\exclusions.csv | Where-Object period -eq '2019Q4'
```

| File under `data\processed\universe` | Contents |
| --- | --- |
| `2019Q4.csv` and one file per other completed quarter | Candidate classes, dated ticker links, filing accession, exposure percentages, tags, status and primary exclusion reason. Filter on `status=eligible` for the qualifying universe. |
| `summary.csv` | Counts by period, including distinct tickers, distinct series, category coverage and gaps. A gap has blank counts. |
| `exclusions.csv` | Excluded candidate rows grouped by period and primary reason. |

Single-quarter runs use `summary-2019Q4.csv` and `exclusions-2019Q4.csv` for their reports. Check the summary status before using a quarter's detail file. A missing input or failed quarter produces a gap and exit code 1. A valid quarter with fewer than 100 qualifying tickers is retained.

### Dated ticker links

The screen uses the most recent [SEC series and class CSV](https://www.sec.gov/data-research/sec-markets-data/investment-company-series-class-information) published by the end of the filing quarter. The CSV release dates are recorded in `src/data/eligibility.py` through June 2026. Add the published update date there for each new vintage. An annual snapshot shows a ticker on that date and cannot establish every intervening change.

Within each archive, screening and history apply the same public release overrides. They select the latest available report date by quarter end, breaking ties by filing date, amendment, public release and accession. The filing must confirm the class ID in its monthly returns. Ticker collisions, missing class links and newly reported ETFs without a dated mapping remain visible as exclusions.

A per-quarter JSON file records screen completion and fingerprints the detail CSV, conversion summary, release overrides and screening rules. A failed or interrupted refresh blocks use of the old screen. For older processed copies, history checks the available summary CSVs. Legacy screens have no input fingerprints. Rerun `universe` with the raw inputs to apply new screening rules or release overrides to those copies.

The SEC files cover many fund types and omit some trusts. The screen uses explicit ETF wording and recognized ETF names in class names or single-class series. Short tickers and ETF registrant names alone trigger review and cannot qualify a class. ETF status and market, size, style, sector and equal-weight tags are name-based estimates. Tags can overlap. An otherwise eligible fund without a recognized tag stays in the uncategorized count.

### Initial study thresholds

The following choices use percentages of reported net assets. The [SEC N-PORT dictionary](https://www.sec.gov/files/nport_readme.pdf) defines the source fields. The thresholds are project assumptions and can be revised independently of the 100-fund coverage target.

- Exclude names indicating leverage, inverse or short strategies, complex structures or a non-U.S. mandate. Require a valid report date, positive net assets, holdings with reported values and no short positions.
- Require at least 95% in positive, long, USD common equity with corporate or other issuer type and a usable CUSIP or issuer LEI format. At least 80% of NAV must meet those tests and have U.S. issuer country. Issuer matching and economic exposure to other countries remain separate research questions.
- Limit registered and private fund holdings to 2%, excluding short-term investments. Count nested positions within the 5% allowance for other unmeasured positions. Short-term investments are treated as cash equivalents.
- Exclude derivatives except documented long USD futures. The screen reads their notional amounts from `FUT_FWD_NONFOREIGNCUR_CONTRACT.tsv` inside the original ZIP. Missing, duplicate or unverified contract details disqualify affected portfolios. Futures can represent at most 2% and count toward the 5% allowance. Direct equity plus futures cannot exceed 102%.

## Query the filing history

Build or refresh `data\processed\dilute.duckdb` after processing new quarters or updating the ETF screens. Run these commands from the project root.

```powershell
.\.venv\Scripts\python.exe -m src.cli data history
.\.venv\Scripts\python.exe -m src.cli data history --as-of 2019-10-31 --series-id S000006986
.\.venv\Scripts\python.exe -m src.cli data history --as-of 2019-11-27 --series-id S000006986
```

The October lookup returns no public filing for this series. The November lookup returns accession `0001752724-19-184321`, whose holdings are dated September 30. Omit `--series-id` to count series with available reports on the decision date.

### Dates and revisions

The [SEC archive](https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets) contains public filings. Its [data dictionary](https://www.sec.gov/files/nport_readme.pdf) supplies the holdings date (`REPORT_DATE`) and filing date (`FILING_DATE`). The decision cutoff is the **end of the specified day**. For public NPORT-P and NPORT-P/A reports, Dilute uses the filing date as a day-level proxy for public release. The source does not give an intraday publication timestamp. The archive quarter identifies the source file.

To supply verified publication dates, optionally create `data/sec/public_releases.csv` with the header `accession_number,public_release_date` and one row per override. Use `YYYY-MM-DD`. A blank date on an explicit row means availability is unknown and excludes that accession from decisions. After changing overrides, rerun `python -m src.cli data all --from-stage universe` with the original SEC inputs. The `release_basis` field records whether an override or the proxy was used.

The `filing_history` table retains all submissions, including originals and amendments. Each version has a separate accession. `version_number` counts observed public versions within a series and holdings date. Rows without a usable series ID or dates stay in the history with an `exclusion_reason`. Use the dated queries below for historical decisions.

| DuckDB query | Result at the end of the requested day |
| --- | --- |
| `reports_as_of(day)` | One available version for each series and holdings date. The most recent filing wins, with amendments first for same-day ties, then release date and accession. |
| `filings_as_of(day)` | The latest holdings date for each series, so a late correction to an older portfolio cannot replace a newer portfolio. |
| `holdings_as_of(day)`, `identifiers_as_of(day)`, `returns_as_of(day)` | Positions, identifiers and class returns associated with the selected version. |
| `eligible_as_of(day)` | Initial screen for the latest archive quarter ending on or before the decision. An absent or failed screen cannot carry forward the previous quarter. The dated class and filing version must match. |
| `validated_as_of(day)` | Initial classes with final exposure measures, `optimization_eligible` and the primary exclusion reason after company matching. |

```sql
SELECT accession_number, holdings_date, public_release_date, issuer_name, currency_value
FROM holdings_as_of(DATE '2019-11-27')
WHERE series_id = 'S000006986' AND holding_id = '17185489';
```

The five original SEC tables are DuckDB views over the completed Parquet files. Rebuild history after moving or replacing the files. The Python commands check the root, file sizes, modification times, SQL and limits when opening the database. These checks do not lock files for concurrent updates. Finish refreshes before querying. `periods` lists skipped quarters and screen availability. A build with recorded gaps returns 1.

## Match stock holdings to companies

Running `python -m src.cli data history` installs the matching queries in DuckDB. To see the largest company exposures and the separate instrument totals for an eligible ETF, run

```powershell
.\.venv\Scripts\python.exe -m src.cli data companies --as-of 2026-09-30 --ticker IVV --limit 10
```

Omit `--ticker` to count positions by instrument across eligible series. Use `--series-id` instead to inspect one public portfolio even if it did not pass the ETF screen. This adds the requested series to the matching evidence for that query only.

### How matching works

Each decision date uses the filings available on that date. Duplicate share classes of a fund share one portfolio. The query collects the identifier rows for each holding before it adds any values. It uses the [SEC issuer and security fields](https://www.sec.gov/files/nport_readme.pdf) and the [CUSIP issuer prefix](https://www.cusip.com/pdf/news/CUSIP-ACommonLanguageForEfficientMarkets_2022.pdf#page=5) to link positions.

| Match method | Company key and interpretation |
| --- | --- |
| `reported_lei` | The issuer's reported legal entity identifier (LEI) groups securities across share classes. |
| `security_to_lei` | A full CUSIP or ISIN links the security to one reported LEI in the dated set. |
| `prefix_to_lei` | A unique LEI is associated with the first six CUSIP characters. |
| `cusip_prefix`, `isin_only` | A provisional issuer prefix or single security identifies the exposure when no LEI link is available. |
| `unknown`, `conflict` | Missing or contradictory evidence produces a separate key per archive, accession and holding. Matching names or tickers alone never combine holdings. |

All stock matches except `reported_lei` are flagged `is_uncertain`. The checks use identifier formats and consistency within the selected filings. They cannot establish ultimate corporate ownership or guarantee the accuracy of a reported LEI. A company split across unresolved keys can have a higher true concentration than the displayed single-key weight.

Company totals include long USD common stock of corporate and other issuers. Cash, short-term investments, derivatives, nested funds and other excluded positions retain separate labels. Explicit ETF descriptions and exact security identifiers can reveal nested funds despite corporate issuer labels. The final validation retains initial screen results for comparison.

`reported_weight_pct` preserves the filing's percentage. When USD value and positive net assets are available, `weight_pct` uses `calculated_weight_pct`, defined as 100 times value divided by net assets. Otherwise the reported percentage remains available for inspection. `weight_difference_pp` is the absolute difference. A discrepancy above 0.01 percentage points flags the position. Derivative values measure market value, while the screen uses futures notional.

### Inspect a match in DuckDB

The first query shows the two source positions for Alphabet in IVV. The second returns one combined exposure. Both queries accept just a date. The optional final list restricts Parquet scans to the source quarters and must include all quarters used by the selected portfolios. The CLI determines this list automatically.

```sql
SELECT holding_id, issuer_cusip, isin, match_method, weight_pct
FROM position_matches_as_of(DATE '2026-09-30', NULL, ['2026Q3'])
WHERE series_id = 'S000004310' AND company_id = 'LEI:5493006MHB84DD0ZWV18';

SELECT company_id, company_name, position_count, weight_pct, value_usd, is_uncertain
FROM company_exposures_as_of(DATE '2026-09-30', NULL, ['2026Q3'])
WHERE series_id = 'S000004310' AND company_id = 'LEI:5493006MHB84DD0ZWV18';
```

## Validate holdings for optimization

After building history, run these checks for one quarter or the entire history.

```powershell
.\.venv\Scripts\python.exe -m src.cli data validate --period 2022Q1
.\.venv\Scripts\python.exe -m src.cli data validate
```

The default `returns` command also writes these reports using the same holdings calculations. The original screen stays in `data/processed/universe/`. Under `data/processed/validation/`, `summary.csv` records quarterly counts and gaps. `classes.csv` lists each screened class with the final checks. Single-quarter runs add a period suffix.

Filter `classes.csv` on `optimization_eligible=True` before constructing the company exposure matrix. The check reapplies the direct equity, U.S. equity, nested fund, futures and unmeasured exposure limits after matching. It excludes invalid holdings and stock weight discrepancies above the tolerance. `optimization_exclusion` gives the primary reason. The limits and tolerance are study assumptions in `src/data/eligibility.py`.

`uncertain_weight_pct` measures the percentage of NAV assigned to uncertain stock matches. Uncertain matches remain visible and do not automatically exclude a portfolio. Inspect `weight_mismatches` and `max_weight_difference_pp` for reconciliation issues. For position-level detail, query `position_matches_as_of(day)` and filter on `weight_mismatch`.

## Match ETF returns and holdings

Run one decision quarter first, then omit `--period` for all available quarters. The command reads the existing DuckDB history and requires the Step 8 company queries.

```powershell
.\.venv\Scripts\python.exe -m src.cli data returns --period 2019Q4
.\.venv\Scripts\python.exe -m src.cli data returns
Import-Csv data\processed\returns\coverage.csv | Format-Table decision_date, status, eligible_classes, usable_pairs, usable_next_quarter
```

The three reports are saved under `data\processed\returns`. A single-quarter run adds the quarter to each filename, for example `coverage-2019Q4.csv`.

If a compressed Parquet read fails, the returns command retries the quarter once on a fresh, single-threaded DuckDB connection. A second failure records a gap in the coverage CSV and processing continues. The command saves the successful quarters and returns exit code 1 if gaps remain. Check `gap_reason` for the affected file and repair command.

| File | What each row measures |
| --- | --- |
| `quarterly.csv` | One eligible ETF class on a decision date, its public holdings and the three monthly returns in that same filing. |
| `forward.csv` | The same class's realized performance for the **next calendar quarter**. Each month includes its source accession and publication date. Use this file only to evaluate outcomes. |
| `coverage.csv` | Counts by decision date. `usable_pairs` counts classes with usable holdings and a complete reported return. `usable_next_quarter` counts classes with usable starting holdings and a complete subsequent return. A gap leaves the counts blank. |

The decision date is the end of the filing quarter. The [SEC N-PORT dictionary, section 5.7](https://www.sec.gov/files/nport_readme.pdf) defines the three monthly total return fields. Dilute maps them in order to the three months ending in the holdings month. For example, a September holdings report published in November supplies July through September performance. Its December 31 decision has January through March as the forward outcome.

The match uses the exact screened series, filing accession and class ID. Share classes can own the same portfolio and earn different returns. A missing or duplicate return row for the selected class stays flagged. For outcomes, Dilute follows the original series and class across filings, even if the ticker changes or the ETF leaves the screen. The default observation cutoff is the last completed archive quarter end. Use `--through YYYY-MM-DD` to restrict decision dates and public outcome revisions to an earlier cutoff.

Returns are in percentage points. Monthly returns of +10%, −10% and 0% compound to (1.10 × 0.90 × 1.00 − 1) × 100 = **−1%**. A missing month leaves `quarter_return_pct` blank and appears in `missing_months`. Check `return_status` for invalid returns, ambiguous matches or outcomes that are still in the future.

Use `optimization_eligible=True` for holdings decisions. The `usable` field also requires a complete return for the relevant window. Never require a complete forward outcome to select a portfolio at the decision date.

In `forward.csv`, `not_yet_observable` means the outcome quarter has not ended. `no_public_report` means no public filing in the local history covered at least one elapsed month by the cutoff. This can reflect publication lag or unavailable filings. `unpublished_months` lists those months. A public report without the requested class yields `missing_class`, while a blank value in a reported class yields `missing_month`. No missing return is imputed.
