"""Study rules for the dated US equity ETF screen."""

import re
from collections import Counter, defaultdict
from datetime import date

# Percent of NAV, except the discrepancy tolerance in percentage points.
LIMITS = dict(min_direct=95, min_us=80, max_nested=2, max_futures=2,
              max_equity=102, max_other=5, weight_tolerance=0.01)


# Use the CSV publication date for each annual snapshot.
# https://www.sec.gov/data-research/sec-markets-data/investment-company-series-class-information
CSV_RELEASES = [
    date(2018, 7, 23), date(2019, 7, 9), date(2020, 7, 13),
    date(2021, 7, 12), date(2022, 6, 27), date(2023, 6, 8),
    date(2024, 6, 5), date(2025, 6, 2), date(2026, 6, 1),
]

ETF = re.compile(
    r"\b(?:ETFs?|exchange[- ]traded (?:funds?|shares?)|select sector SPDR|"
    r"Invesco QQQ Trust|ProShares|Direxion (?:daily|shares)|SPDR S&P 500 Trust)\b", re.I
)
INVERSE = re.compile(
    r"\b(?:inverse|bear|ultra(?:pro)?short|short(?![- ](?:term|duration|maturity))|"
    r"anti[- ]\w+)\b|(?<!\w)-\d+(?:\.\d+)?x\b", re.I
)
LEVERAGED = re.compile(
    r"\b(?:leverag\w*|geared|ultra(?:pro)?|bull|double|triple|"
    r"\d+(?:\.\d+)?\s*x\b|[2-9]\d\d\s*%)", re.I
)
COMPLEX = re.compile(
    r"\b(?:synthetic|swaps?|options?|covered[- ]call|buy[- ]write|put[- ]write|"
    r"collar|buffer\w*|defined outcome|hedg\w*|market neutral|long[/ -]short|"
    r"managed futures|volatility futures|fund of funds|alternative\w*|"
    r"bitcoin|ether|crypto\w*|single[- ]stock|target outcome)\b", re.I
)
NON_US = re.compile(
    r"\b(?:ex[- ]?U\.?S\b|international|global(?!\s+X\b)|emerging markets?|foreign|"
    r"developed markets?|world|EAFE|Europe|China|Japan|Asia|Canada)\b", re.I
)


CATEGORY_PATTERNS = {
    "market": r"total (?:stock |us )?market|broad market|extended market|"
              r"s\s*&\s*p\s*500|russell\s*(?:1000|3000)|nasdaq[- ]?100|"
              r"qqq trust|dow jones industrial|500 index|u\.?s\.? equity",
    "size": r"(?:mega|large|mid|small|micro|multi)[ -]?cap|russell\s*2000|"
            r"s\s*&\s*p\s*(?:400|600)",
    "style": r"growth|value|dividend|quality|momentum|(?:low|min(?:imum)?) volatility|factor",
    "sector": r"sector|technolog\w*|health\s*care|financials?|banks?|energy|"
              r"industrials?|materials?|utilities|real estate|REITs?|consumer|"
              r"communication\w*|semiconductors?|biotech\w*|aerospace|software",
    "equal_weight": r"equal[- ]weight\w*",
}


def categories(name: str) -> dict:
    """Independent tags allow a small-cap value fund to appear in both groups."""
    text = re.sub(r"\((?:r|tm)\)|[®™]", "", name.lower())
    tags = {}
    for tag, pattern in CATEGORY_PATTERNS.items():
        match = re.search(rf"\b(?:{pattern})\b", text)
        tags[tag] = match[0] if match else ""
    return tags


def clean(value: str | None) -> str:
    value = (value or "").strip()
    return "" if value.upper() in {"[NULL]", "NULL", "N/A", "NONE"} else value


def candidates(records: list[dict], filings: list[dict]):
    """Match by series and corroborate the class in the selected accession."""
    by_series = {row["series_id"]: row for row in filings if row["series_id"]}
    classes = Counter(row["series_id"] for row in records)
    links = Counter((r["series_id"], r["class_id"]) for r in records)
    owners = defaultdict(set)
    for row in records:
        key = (row["series_id"], row["class_id"])
        owners[row["ticker"]].add(key)

    represented = set()
    for row in records:
        sid, cid, ticker = row["series_id"], row["class_id"], row["ticker"]
        filing = by_series.get(sid, {})
        series = row["series_name"] + " " + (filing.get("filing_name") or "")
        # A mutual share class can share the entire portfolio of an ETF class.
        if ETF.search(row["class_name"]):
            evidence = "class_name"
        elif ETF.search(series) and classes[sid] == 1:
            evidence = "single_class_series"
        elif ETF.search(series) or ETF.search(row["entity_name"]) or (ticker and len(ticker) <= 4):
            evidence = "unconfirmed"
        else:
            continue
        if sid:
            represented.add(sid)
        reason = ""
        if not sid or not cid:
            reason = "missing_series_or_class"
        elif not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", ticker):
            reason = "missing_or_invalid_ticker"
        elif len(owners[ticker]) != 1 or links[sid, cid] != 1:
            reason = "ambiguous_ticker_mapping"
        elif evidence == "unconfirmed":
            reason = "unconfirmed_etf_class"
        elif not filing:
            reason = "no_filing_in_period"
        elif cid not in (filing.get("class_ids") or []):
            reason = "class_not_in_filing"
        yield row, filing, evidence, reason

    # Retain newly launched and otherwise unlinked ETFs in the exclusion audit.
    for filing in filings:
        if filing["series_id"] not in represented and ETF.search(filing["filing_name"] or ""):
            row = dict(series_id=filing["series_id"], series_name=filing["filing_name"],
                       class_id="", ticker="", class_name="", entity_name="")
            yield row, filing, "filing_only", "no_dated_class_mapping"


def screen(name: str, filing: dict) -> str:
    """Return the primary exclusion reason, or an empty string for a pass."""
    for pattern, reason in (
        (INVERSE, "inverse_or_short_strategy"),
        (LEVERAGED, "leveraged_strategy"),
        (COMPLEX, "complex_strategy"),
        (NON_US, "non_us_mandate"),
    ):
        if pattern.search(name):
            return reason
    if not filing["report_date"] or filing["report_date"] > filing["filing_date"]:
        return "invalid_report_date"
    if not filing["net_assets"] or filing["net_assets"] <= 0:
        return "invalid_net_assets"
    if not filing["positions"]:
        return "missing_holdings"
    if filing["missing_values"]:
        return "missing_position_value"
    if filing["short_positions"]:
        return "short_positions"
    if filing["unsupported_derivatives"]:
        return "unmeasured_derivatives"
    if filing["futures_pct"] > LIMITS["max_futures"]:
        return "material_futures"
    if filing["nested_pct"] > LIMITS["max_nested"]:
        return "material_nested_funds"
    if filing["direct_pct"] + filing["futures_pct"] > LIMITS["max_equity"]:
        return "excess_equity_exposure"
    if filing["direct_pct"] < LIMITS["min_direct"]:
        return "insufficient_direct_equity"
    if filing["us_pct"] < LIMITS["min_us"]:
        return "insufficient_us_equity"
    if filing["other_pct"] + filing["futures_pct"] > LIMITS["max_other"]:
        return "material_unmeasured_exposure"
    return ""
