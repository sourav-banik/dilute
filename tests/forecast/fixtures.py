"""Small quarterly datasets shared by forecast model tests."""

from datetime import timedelta

from src.data.common import quarter_end
from src.data.returns import month_end

DATES = [quarter_end(p) for p in ("2020Q1", "2020Q2", "2020Q3", "2020Q4", "2021Q1", "2021Q2")]


def sample(day, name, amount, invested=10000) -> dict:
    outcome = month_end(day, 3)
    return dict(row_id=f"{day}/{name}", review_date=day, portfolio_id=name, menu="core",
                company_cap=0.1, marked_through=day, input_last_release_date=day,
                current_status="within_cap", features_available=True,
                before_weight=0.08, current_weight=0.08, fund_count=1, overlap=None,
                latest_return_fraction=0.05, previous_return_fraction=None, return_public_date=day,
                prior_contribution_usd=None, prior_contributions_usd=0, current_required_usd=0,
                contribution_usd=0, remaining_cash_usd=0.1 * invested, invested_usd=invested,
                next_top_up_usd=amount, next_infeasible=False, usable_for_amount=True,
                outcome_review_date=outcome, outcome_status="repaired" if amount else "within_cap",
                outcome_public_date=outcome - timedelta(days=10), outcome_available_date=outcome)


def history():
    return [sample(day, name, amount) for day in DATES for name, amount in (("A", 0), ("B", 100))]
