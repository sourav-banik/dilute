"""Run and audit the minimum-cash plan over a complete dated ETF universe."""

import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from math import fsum, isclose, isfinite
from pathlib import Path
from time import perf_counter

import duckdb
import pandas as pd

from ..data.nport import open_history
from ..exposure import Balances, build_weight_matrix
from ..exposure.filings import load_company_positions, screened_funds
from .optimizer import CASH_TOLERANCE, WEIGHT_TOLERANCE, PurchasePlan, optimize_purchases


def _peak_process_bytes() -> int | None:
    """Process peak including DuckDB, NumPy and HiGHS native allocations."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("page_faults", wintypes.DWORD),
                        ("peak_working_set", ctypes.c_size_t), ("other_counters", ctypes.c_size_t * 7)]

        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = wintypes.HANDLE
        counters = ProcessMemoryCounters()
        counters.size = ctypes.sizeof(counters)
        if ctypes.windll.psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(current()), ctypes.byref(counters), counters.size
        ):
            return counters.peak_working_set
    elif sys.platform in ("linux", "darwin"):
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024
    return None


@dataclass
class UniverseRun:
    summary: dict
    funds: pd.DataFrame | None = None
    plan: PurchasePlan | None = None
    companies: pd.DataFrame | None = None

    def save(self, root: Path) -> Path:
        """Keep each attempt separate, including incomplete and infeasible runs."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        folder = root / "results" / "universe" / f"{self.summary['analysis_date']}_{stamp}"
        folder.mkdir(parents=True)
        if self.funds is not None:
            self.funds.to_csv(folder / "funds.csv", index=False)
        if self.companies is not None:
            self.companies.to_csv(folder / "companies.csv")
        # Write the summary last so an interrupted export has no completion record.
        (folder / "summary.json").write_text(
            json.dumps(self.summary, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        return folder


def _load_universe(db, day: date, summary: dict):
    screened, periods = screened_funds(db, day)
    funds = screened.loc[screened["optimization_eligible"]].copy()
    summary.update(screened_count=len(screened), fund_count=len(funds),
                   series_count=int(funds["series_id"].nunique()),
                   exclusions=screened["optimization_exclusion"].value_counts().to_dict())
    if funds.empty:
        raise ValueError(f"No ETF passed holdings validation on {day}.")
    for field in ("ticker", "series_id", "class_id", "accession_number"):
        if funds[field].isna().any() or funds[field].str.strip().eq("").any():
            raise ValueError(f"Missing {field} in the eligible universe.")
    duplicates = funds.loc[funds["ticker"].duplicated(), "ticker"]
    if not duplicates.empty:
        raise ValueError(f"Ambiguous eligible tickers: {', '.join(duplicates.unique())}")

    positions = load_company_positions(db, day, funds, periods)
    matrix = build_weight_matrix(positions)
    rows, columns = matrix.weights.shape
    summary.update(company_count=rows, uncertain_company_count=int(matrix.companies["is_uncertain"].sum()),
                   nonzero_weights=matrix.weights.nnz, density=matrix.weights.nnz / (rows * columns))
    return funds, positions, matrix


def audit_purchases(positions: pd.DataFrame, balances: Balances, plan: PurchasePlan,
                    company_cap: float) -> pd.DataFrame:
    """Rebuild every issuer from the original long-form rows and unrounded trades."""
    if plan.required_cash_usd is None or plan.after is None:
        raise ValueError("A feasible purchase plan is required for reconciliation.")
    final = {ticker: float(value) for ticker, value in balances.items() if value}
    for ticker, amount in plan.purchases_usd.items():
        if not isfinite(amount) or amount < 0:
            raise RuntimeError("Invalid purchase amount during reconciliation.")
        final[ticker] = final.get(ticker, 0.0) + amount
    spent = fsum(plan.purchases_usd.values())
    if not isclose(spent, plan.required_cash_usd, abs_tol=CASH_TOLERANCE, rel_tol=1e-10):
        raise RuntimeError("Purchases do not reconcile to the required cash.")
    if set(final).difference(positions["ticker"].unique()):
        raise RuntimeError("Missing ETF in reconciliation data.")

    # This calculation deliberately bypasses the sparse matrix and LP output.
    dollars = positions["ticker"].map(final).fillna(0.0) * positions["weight_pct"] / 100
    by_company = dollars.groupby(positions["company_id"]).sum()
    if not by_company.index.equals(plan.after.index):
        raise RuntimeError("Company IDs differ between reconciliation and optimization.")
    audit = plan.after.rename(columns={"weight": "optimizer_weight", "exposure_usd": "optimizer_usd"})
    audit["exposure_usd"] = by_company
    audit["weight"] = by_company / fsum(final.values())
    audit["cap"] = company_cap
    audit["weight_error"] = (audit["weight"] - audit["optimizer_weight"]).abs()
    audit["within_cap"] = audit["weight"] <= company_cap + WEIGHT_TOLERANCE
    if not (audit["weight_error"] <= WEIGHT_TOLERANCE).all() or not audit["within_cap"].all():
        raise RuntimeError("Issuer reconciliation failed. Check the trades and company limits.")
    return audit.sort_values("weight", ascending=False, kind="stable")


def run_universe(root: Path, analysis_date: date, balances: Balances,
                 company_cap: Decimal | float, cash_budget: Decimal | float | None = None) -> UniverseRun:
    """Measure one buy-only optimization and distinguish data gaps from solver outcomes."""
    cap = float(company_cap)
    budget = None if cash_budget is None else float(cash_budget)
    if not 0 < cap <= 1 or (budget is not None and (not isfinite(budget) or budget < 0)):
        raise ValueError("Invalid company cap or cash budget.")
    starting = {ticker: float(value) for ticker, value in balances.items()}
    if any(not isfinite(v) or v < 0 for v in starting.values()) or not any(starting.values()):
        raise ValueError("Provide finite nonnegative balances with a positive portfolio total.")
    summary = dict(analysis_date=analysis_date.isoformat(), company_cap=cap, cash_budget_usd=budget,
                   starting_balances_usd=starting, fund_count=None, company_count=None,
                   solve_seconds=None, audit_seconds=None)
    run = UniverseRun(summary)
    start = perf_counter()
    try:
        with open_history(root) as db:
            funds, positions, matrix = _load_universe(db, analysis_date, summary)
    except (duckdb.IOException, duckdb.InvalidInputException, duckdb.CatalogException,
            duckdb.ConversionException, OSError, ValueError) as exc:
        summary.update(status="incomplete_data", reason=str(exc), elapsed_seconds=perf_counter() - start)
        return run
    except duckdb.Error as exc:
        raise RuntimeError(f"Could not load the ETF universe: {exc}") from exc

    summary["load_seconds"] = perf_counter() - start
    run.funds = funds
    funds["starting_usd"] = funds["ticker"].map(starting).fillna(0.0)
    missing = {ticker for ticker, value in starting.items() if value}.difference(matrix.tickers)
    if missing:
        summary.update(status="incomplete_data", reason="No validated filing for: " + ", ".join(sorted(missing)),
                       elapsed_seconds=perf_counter() - start)
        return run

    # Solve without a budget constraint. A finite minimum above budget is
    # economically different from a cap no amount of buying can achieve.
    solve_start = perf_counter()
    plan = optimize_purchases(matrix, starting, matrix.tickers, cap)
    summary.update(solve_seconds=perf_counter() - solve_start, required_cash_usd=plan.required_cash_usd,
                   required_cash_fraction=plan.required_cash_fraction)
    run.plan = plan
    if not plan.feasible:
        summary.update(status="impossible_limit", elapsed_seconds=perf_counter() - start,
                       peak_process_bytes=_peak_process_bytes())
        return run

    audit_start = perf_counter()
    audit = audit_purchases(positions, starting, plan, cap)
    run.companies = audit
    funds["purchase_usd"] = funds["ticker"].map(plan.purchases_usd).fillna(0.0)
    funds["final_usd"] = funds["starting_usd"] + funds["purchase_usd"]
    shortfall = plan.shortfall_usd(budget)
    summary.update(status="insufficient_cash" if shortfall else "feasible",
                   shortfall_usd=shortfall, checked_companies=len(audit), all_limits_hold=True,
                   max_weight=float(audit["weight"].max()), max_weight_error=float(audit["weight_error"].max()),
                   weight_tolerance=WEIGHT_TOLERANCE, audit_seconds=perf_counter() - audit_start,
                   elapsed_seconds=perf_counter() - start, peak_process_bytes=_peak_process_bytes())
    return run
