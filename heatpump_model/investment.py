"""Investment budget, grant calculation and funding plan.

Boundaries this module enforces:
    - Investment cost lines are kept separate (equipment, installation,
      one-time costs, contingency, company setup, initial working capital,
      liquidity reserves, financing fees, VAT funding) rather than
      collapsed into one CAPEX number.
    - Grant cash is calculated (eligible_cost * grant_rate, capped if a
      cap is supplied) but only counted as a funding SOURCE if
      grant_expected=1. A hypothetical/unapproved grant is never assumed.
    - The funding gap (requirement - equity - grant - debt) is reported,
      never automatically plugged with more debt or equity.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .schema import InputSet


@dataclass(frozen=True)
class InvestmentBudget:
    equipment: float
    installation_integration: float
    one_time_project_costs: float
    contingency: float
    company_setup_costs: float
    initial_working_capital: float
    liquidity_reserve: float
    financing_fees: float
    vat_funding: float
    total: float


def compute_investment_budget(inputs: InputSet, loan_amount: float) -> InvestmentBudget:
    equipment = inputs.require("capex_equipment")
    installation = inputs.require("capex_installation_integration")
    one_time = inputs.require("capex_one_time_project_costs")
    contingency_rate = inputs.require("contingency_rate")
    contingency = contingency_rate * (equipment + installation + one_time)

    company_setup = inputs.require("company_setup_costs")
    working_capital = inputs.require("initial_working_capital")
    liquidity_reserve = inputs.require("liquidity_reserve_target")

    financing_fee_rate = inputs.require("financing_fees_rate")
    financing_fees = financing_fee_rate * loan_amount

    vat_funding = inputs.require("vat_funding_required")

    total = (
        equipment + installation + one_time + contingency + company_setup
        + working_capital + liquidity_reserve + financing_fees + vat_funding
    )

    return InvestmentBudget(
        equipment=equipment,
        installation_integration=installation,
        one_time_project_costs=one_time,
        contingency=contingency,
        company_setup_costs=company_setup,
        initial_working_capital=working_capital,
        liquidity_reserve=liquidity_reserve,
        financing_fees=financing_fees,
        vat_funding=vat_funding,
        total=total,
    )


@dataclass(frozen=True)
class GrantResult:
    eligible_cost: float
    grant_rate: float
    calculated_grant: float
    capped_grant: float
    grant_expected: bool
    payment_delay_months: float
    expected_cash: float  # 0.0 unless grant_expected is True


def compute_grant(inputs: InputSet, contingency: float = 0.0) -> GrantResult:
    eligible_cost = inputs.require("grant_eligible_cost")
    # Optional switch (added 2026-09-28): contingency funded by the grant
    # rather than the loan. Absent/0 keeps the original behaviour.
    if bool(inputs.value("grant_covers_contingency") or 0):
        eligible_cost += contingency
    rate = inputs.require("grant_rate")
    cap: Optional[float] = inputs.value("grant_cap")  # None is a legitimate "no cap"

    calculated = eligible_cost * rate
    capped = calculated if cap is None else min(calculated, cap)

    expected = bool(inputs.require("grant_expected"))
    delay_months = inputs.require("grant_payment_delay_months")
    expected_cash = capped if expected else 0.0

    return GrantResult(
        eligible_cost=eligible_cost,
        grant_rate=rate,
        calculated_grant=calculated,
        capped_grant=capped,
        grant_expected=expected,
        payment_delay_months=delay_months,
        expected_cash=expected_cash,
    )


@dataclass(frozen=True)
class FundingPlan:
    funding_requirement: float
    equity: float
    grant_receipt: float
    debt_drawdown: float
    funding_gap: float  # > 0 = shortfall, < 0 = surplus


def compute_funding_plan(inputs: InputSet, budget: InvestmentBudget, grant: GrantResult) -> FundingPlan:
    equity = inputs.require("equity_contribution")
    debt = inputs.require("loan_amount")
    gap = budget.total - equity - grant.expected_cash - debt

    return FundingPlan(
        funding_requirement=budget.total,
        equity=equity,
        grant_receipt=grant.expected_cash,
        debt_drawdown=debt,
        funding_gap=gap,
    )
