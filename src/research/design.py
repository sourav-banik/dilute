"""Fixed ETF portfolios, company caps and nested purchase lists for the study."""

import csv
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from random import Random

SEED = 201904
DEFAULT_VALUE = 10_000.0
CAPS = (0.05, 0.075, 0.10)
SIZES = (2, 3, 5)
PER_SIZE = 50
REFERENCES = {
    "broad_market": ("IVV",),
    "growth": ("IWF",),
    "technology": ("XLK",),
    "dividends": ("DVY",),
    "equal_weight": ("RSP",),
    "mixed": ("IVV", "IWF", "XLK", "DVY", "RSP"),
}
CORE = ("IVV", "IJH", "IJR")
EXPANDED = CORE + ("IWF", "IWD", "XLK", "DVY", "RSP")


def _baseline() -> dict[str, tuple[str, str]]:
    # Freeze the original share classes. Later entries and exits must never
    # change the draw, even when only one later quarter is requested.
    with Path(__file__).with_name("baseline_2019Q4.csv").open(encoding="utf-8", newline="") as stream:
        funds = {r["ticker"]: (r["series_id"], r["class_id"]) for r in csv.DictReader(stream)}
    if len(funds) != 332 or len(set(funds.values())) != 332:
        raise ValueError("Expected 332 distinct ETF classes in the 2019Q4 research baseline.")
    return funds


BASELINE = _baseline()


@dataclass(frozen=True)
class Portfolio:
    portfolio_id: str
    tickers: tuple[str, ...]

    @property
    def weight_per_fund(self) -> float:
        return 1 / len(self.tickers)


def portfolios() -> tuple[Portfolio, ...]:
    """Draw equally weighted fund sets once, without permutations or repeats."""
    rng = Random(SEED)
    pool = sorted(BASELINE)
    recipes = [Portfolio(name, members) for name, members in REFERENCES.items()]
    seen = {tuple(sorted(p.tickers)) for p in recipes}
    for size in SIZES:
        number = 0
        while number < PER_SIZE:
            members = tuple(sorted(rng.sample(pool, size)))
            if members in seen:
                continue
            seen.add(members)
            number += 1
            recipes.append(Portfolio(f"random_{size}_{number:02d}", members))
    return tuple(recipes)


@dataclass(frozen=True)
class Quarter:
    period: str
    decision_date: str
    eligible: dict[tuple[str, str], str]
    gap: str = ""

    def resolve(self, tickers: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Follow class IDs through renames and reject ticker reuse by other classes."""
        found, missing = [], []
        for original in tickers:
            current = self.eligible.get(BASELINE[original])
            if current:
                found.append(current)
            else:
                missing.append(original)
        return tuple(found), tuple(missing)


@dataclass(frozen=True)
class PurchaseList:
    name: str
    tickers: tuple[str, ...]
    missing: tuple[str, ...] = ()


def purchase_lists(quarter: Quarter) -> tuple[PurchaseList, ...]:
    """Fixed menus require every named fund. The largest uses all dated classes."""
    return (
        PurchaseList("core", *quarter.resolve(CORE)),
        PurchaseList("expanded", *quarter.resolve(EXPANDED)),
        PurchaseList("universe", tuple(sorted(quarter.eligible.values()))),
    )


def combinations(quarter: Quarter, recipes: tuple[Portfolio, ...], menus: tuple[PurchaseList, ...],
                 *, available_only: bool = False):
    """Only purchase lists may use a subset. Always require the full initial portfolio."""
    for portfolio in recipes:
        held, missing = quarter.resolve(portfolio.tickers)
        for menu, cap in product(menus, CAPS):
            reasons = []
            if quarter.gap:
                reasons.append(quarter.gap)
            else:
                if missing:
                    reasons.append("missing holdings " + "|".join(missing))
                if menu.missing and not available_only:
                    reasons.append("missing purchases " + "|".join(menu.missing))
                elif not menu.tickers:
                    reasons.append("no eligible purchases")
            yield dict(archive_period=quarter.period, decision_date=quarter.decision_date,
                       portfolio_id=portfolio.portfolio_id, holding_tickers="|".join(held),
                       menu=menu.name, company_cap=cap, reason=" / ".join(reasons))
