"""Terminal reports for the optimization modes of src.cli."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from ..analysis import DECLINE, BudgetAlternative, PortfolioAnalysis, downside_table
from ..exposure import Balances
from ..exposure.commands import show_companies
from .optimizer import WEIGHT_TOLERANCE, PurchasePlan
from .stress import RALLY
from .universe import run_universe


def show_analysis(result: PortfolioAnalysis, *, include_exposures: bool) -> None:
    if include_exposures:
        show_companies(result.exposures)
    show_purchase_plan(result.minimum_purchases, result.cash_budget_usd)
    if result.budget_alternatives:
        show_budget_alternatives(result.budget_alternatives)
    if include_exposures:
        for warning in result.warnings:
            print(f"Warning: {warning}")


def show_purchase_plan(plan: PurchasePlan, budget: Decimal | None) -> None:
    if plan.after is None:
        print("Infeasible: no finite purchases in the eligible funds can meet every company cap.")
        return
    print(f"Minimum new cash: ${plan.required_cash_usd:,.2f} ({plan.required_cash_fraction:.4%} of starting value)")
    if plan.purchases_usd:
        print("Purchases in USD (continuous amounts shown to the nearest cent)")
        for ticker, amount in plan.purchases_usd.items():
            print(f"  {ticker}  ${amount:,.2f}")
        print(f"Largest company weight: {plan.before['weight'].max():.4%} before, "
              f"{plan.after['weight'].max():.4%} after")
    else:
        print("All companies are already within the cap.")
    shortfall = plan.shortfall_usd(budget)
    if shortfall:
        print(f"Budget shortfall: ${shortfall:,.2f}")
    elif shortfall == 0:
        print("The cash budget covers the minimum.")


def show_stress(analysis: PortfolioAnalysis) -> None:
    comparison = analysis.stress
    if comparison is None:
        return
    cap, budget = analysis.company_cap, analysis.cash_budget_usd
    print(f"Separate {RALLY:.0%} rallies for the largest starting positions")
    print(f"Pre-rally weight limit for each selected company: {comparison.pre_rally_cap:.6%}")
    print("\nCheapest plan for today's cap")
    show_purchase_plan(comparison.current, budget)
    print("\nCheapest plan for today and every rally")
    show_purchase_plan(comparison.robust, budget)
    if comparison.extra_cash_usd is not None:
        print(f"Additional cash for rally protection: ${comparison.extra_cash_usd:,.2f}")

    for key, starting in comparison.starting_rallies.items():
        company = comparison.current.before.loc[key]
        name = company.get("company_name")
        label = f"{name} ({key})" if isinstance(name, str) and name else str(key)
        if company.get("is_uncertain", False):
            label += " [uncertain match]"
        print(f"\n{label}  +{RALLY:.0%}")
        print("Plan | Rallied company | Largest weight | Cap check | ETF values after rally")
        scenarios = (
            ("Original", starting),
            ("Current", comparison.current_rallies.get(key)),
            ("All rallies", comparison.robust_rallies.get(key)),
        )
        for label, result in scenarios:
            if result is None:
                print(f"{label} | Infeasible")
                continue
            status = "Breach" if result.max_weight > float(cap) + WEIGHT_TOLERANCE else "Pass"
            funds = ", ".join(f"{ticker} ${value:,.2f}" for ticker, value
                              in result.fund_values_usd.items() if value > 0)
            print(f"{label} | {result.companies.at[key, 'weight']:.4%} | "
                  f"{result.max_weight:.4%} | {status} | {funds}")

        print(f"\n{key}  -{DECLINE:.0%} with all other prices unchanged")
        fields = ["plan", "feasible", "cash_ceiling_usd", "before_usd", "after_usd", "loss_usd"]
        print(downside_table(analysis, key)[fields].to_string(
            index=False, na_rep="-", float_format="${:,.2f}".format))


def show_budget_alternatives(alternatives: tuple[BudgetAlternative, ...]) -> None:
    print("Alternative plans start from the original holdings. Dollar amounts are rounded for display.")
    for alternative in alternatives:
        print(f"\nCash ceiling: ${alternative.cash_ceiling_usd:,.2f}")
        concentration = alternative.minimum_concentration
        print(f"Lowest maximum company weight without sales: {concentration.max_weight:.4%} "
              f"using ${concentration.cash_used_usd:,.2f} new cash")
        for ticker, amount in concentration.purchases_usd.items():
            print(f"  Buy {ticker}  ${amount:,.2f}")

        rebalance = alternative.minimum_sales
        if not rebalance.feasible:
            print("Cap infeasible even with sales and reinvestment at this cash ceiling.")
            continue
        print(f"Minimum sales to meet the cap: ${rebalance.total_sales_usd:,.2f} "
              f"using ${rebalance.cash_used_usd:,.2f} new cash")
        for ticker, amount in rebalance.sales_usd.items():
            print(f"  Sell {ticker}  ${amount:,.2f}")
        for ticker, amount in rebalance.purchases_usd.items():
            print(f"  Buy {ticker}  ${amount:,.2f}")
        print(f"Largest company weight after reinvestment: {rebalance.max_weight:.4%}")


def show_universe(
    root: Path, analysis_date: date, holdings: Balances, cap: Decimal, budget: Decimal | None,
) -> None:
    run = run_universe(root, analysis_date, holdings, cap, budget)
    report = run.save(root)
    info = run.summary
    print(f"Outcome: {info['status']}")
    if info["fund_count"] is not None:
        print(f"Eligible ETFs: {info['fund_count']} tickers across {info['series_count']} series "
              f"({info['screened_count']} initially screened)")
    if info["company_count"] is not None:
        print(f"Companies: {info['company_count']} ({info['uncertain_company_count']} uncertain matches)")
        print(f"Matrix density: {info['density']:.4%}")
    if run.plan is None:
        print(info["reason"])
    else:
        show_purchase_plan(run.plan, budget)
        print(f"Optimization time: {info['solve_seconds']:.6f} seconds")
    if run.companies is not None:
        print(f"Verified all {info['checked_companies']} company limits from the proposed trades.")
        print(f"Largest recomputed weight: {info['max_weight']:.6%}")
        print(f"Maximum weight difference: {info['max_weight_error']:.3g}")
    print(f"Total calculation time including data loading: {info['elapsed_seconds']:.3f} seconds")
    if info.get("peak_process_bytes") is not None:
        print(f"Peak process memory: {info['peak_process_bytes'] / 1024**2:.1f} MiB")
    print(f"Report: {report}")
