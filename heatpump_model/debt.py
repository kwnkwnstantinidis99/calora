"""Debt schedule for a simple amortising loan.

Method implemented: equal-principal (straight-line) amortisation. Each
amortising period repays the same amount of principal; interest is
calculated on the declining opening balance, so total debt service falls
over time. This is the most transparent method to inspect and modify —
the brief asks for "a simple amortising loan first", and equal-principal
is the simplest one to reason about by hand. An equal-payment (annuity)
method is a natural v2 extension; requesting it explicitly raises
NotImplementedError rather than silently substituting equal-principal.

Every period (including periods with no drawdown or no repayment) reports:
    opening_debt, drawdown, interest, principal_repayment, closing_debt,
    total_debt_service (= interest + principal_repayment)

so the roll-forward (opening + drawdown - principal_repayment = closing)
can always be checked directly.

Handles, explicitly:
    - Zero-interest loans (interest is just 0 every period; principal
      schedule is unaffected).
    - A grace period (years with drawdown outstanding but no principal
      repayment — interest still accrues and is still paid, not capitalised,
      unless the model is extended to do so).
    - A balloon repayment due at the end of the tenor.
    - Payment frequency is currently annual only (see loan_payment_frequency
      in default_inputs.py) — anything else is flagged, not silently ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class DebtPeriod:
    period: int
    opening_debt: float
    drawdown: float
    interest: float
    principal_repayment: float
    closing_debt: float

    @property
    def total_debt_service(self) -> float:
        return self.interest + self.principal_repayment


def build_debt_schedule(
    *,
    loan_amount: float,
    interest_rate: float,
    tenor_years: int,
    horizon_years: int,
    drawdown_period: int = 0,
    grace_period_years: int = 0,
    balloon_payment: float = 0.0,
) -> List[DebtPeriod]:
    """Build a period-0..horizon_years debt schedule.

    Period 0 is the initial investment period (drawdown happens here by
    default). Periods 1..horizon_years are annual operating periods.
    """
    if loan_amount < 0:
        raise ValueError("loan_amount must be >= 0")
    if interest_rate < 0:
        raise ValueError("interest_rate must be >= 0")
    if tenor_years < 0:
        raise ValueError("tenor_years must be >= 0")
    if grace_period_years < 0 or grace_period_years > tenor_years:
        raise ValueError("grace_period_years must be between 0 and tenor_years")
    if balloon_payment < 0 or balloon_payment > loan_amount:
        raise ValueError("balloon_payment must be between 0 and loan_amount")
    if not (0 <= drawdown_period <= horizon_years):
        raise ValueError("drawdown_period must be within 0..horizon_years")

    amortising_years = tenor_years - grace_period_years
    amortising_principal = loan_amount - balloon_payment
    equal_principal = (amortising_principal / amortising_years) if amortising_years > 0 else 0.0

    schedule: List[DebtPeriod] = []
    opening = 0.0  # balance carried in from the prior period's close

    for period in range(0, horizon_years + 1):
        drawdown = loan_amount if period == drawdown_period else 0.0

        if period == drawdown_period:
            # The drawdown period is a point in time (the investment/
            # commissioning period), not a full year of accrual: interest
            # starts accruing on the balance from the following period.
            # Without this, the drawdown period and the first operating
            # period would both charge a full year's interest on the same
            # balance, double-counting the first year.
            interest = 0.0
            principal = 0.0
            closing = opening + drawdown
        else:
            years_since_drawdown = period - drawdown_period
            principal = 0.0
            if loan_amount > 0 and years_since_drawdown > 0:
                in_amortisation = grace_period_years < years_since_drawdown <= tenor_years
                is_final_amortising_year = years_since_drawdown == tenor_years
                if in_amortisation:
                    principal = equal_principal
                    if is_final_amortising_year:
                        principal += balloon_payment
                # years_since_drawdown <= grace_period_years: principal stays 0.0
            principal = min(principal, opening)  # never repay more than is outstanding
            interest = opening * interest_rate
            closing = opening - principal

        schedule.append(
            DebtPeriod(
                period=period,
                opening_debt=opening,
                drawdown=drawdown,
                interest=interest,
                principal_repayment=principal,
                closing_debt=closing,
            )
        )
        opening = closing

    return schedule
