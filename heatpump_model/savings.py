"""Shared-savings calculations.

Formulas (per the brief, verbatim):

    baseline_comparable_cost = baseline_fuel_consumption * fuel_price
                                + genuinely_avoidable_baseline_nonfuel_costs

    customer_heat_pump_cost_before_fee =
          electricity_consumption * electricity_price
        + additional_customer_fixed_electricity_charges
        + customer_paid_heat_pump_operating_costs

    savings_before_fee = baseline_comparable_cost - customer_heat_pump_cost_before_fee

    provider_revenue = savings_share * max(savings_before_fee, 0)   [if zero-fee rule is on]
                       = savings_share * savings_before_fee          [if zero-fee rule is off]

    savings_share is tiered over the contract term, not flat -- see
    savings_share_for_period() below, which resolves the right tier for a
    given contract year before compute_savings() is called.

    customer_net_saving = savings_before_fee - provider_revenue

Boundaries this module enforces:
    - Provider-paid operating costs (maintenance/insurance/repair) are
      NEVER added to the customer's cost, and are NOT netted against
      the provider's revenue here — they are deducted from the provider's
      revenue explicitly, downstream, in the cash-flow/P&L module. That
      keeps "customer cost", "gross shared-savings revenue" and
      "The provider's net margin" as three distinct, inspectable numbers.
    - The full customer energy saving is never recognised as the provider
      revenue — only `savings_share` of it is.
    - The zero-fee-on-negative-savings behaviour is provisional and
      configurable (zero_fee_on_negative_savings input); this module does
      not assume a minimum payment or guaranteed savings.
"""
from __future__ import annotations

from dataclasses import dataclass

from .energy import EnergyResult
from .schema import InputSet


@dataclass(frozen=True)
class SavingsResult:
    baseline_comparable_cost: float
    customer_heat_pump_cost_before_fee: float
    savings_before_fee: float
    provider_revenue: float
    customer_net_saving: float
    fuel_price: float
    electricity_price: float


def compute_savings(
    energy: EnergyResult,
    *,
    baseline_fuel_price: float,
    avoidable_baseline_nonfuel_costs: float,
    electricity_price: float,
    additional_customer_fixed_electricity_charges: float,
    customer_paid_heat_pump_opex: float,
    savings_share: float,
    zero_fee_on_negative_savings: bool,
) -> SavingsResult:
    """Pure function over explicit numeric arguments.

    Kept explicit (rather than reading an InputSet directly) so the same
    formula can be reused period-by-period with escalated prices — see
    engine.py, which escalates baseline_fuel_price / electricity_price
    year over year before calling this.
    """
    baseline_comparable_cost = (
        energy.baseline_fuel_consumption_mwh * baseline_fuel_price
        + avoidable_baseline_nonfuel_costs
    )

    customer_cost_before_fee = (
        energy.electricity_consumption_mwh * electricity_price
        + additional_customer_fixed_electricity_charges
        + customer_paid_heat_pump_opex
    )

    savings_before_fee = baseline_comparable_cost - customer_cost_before_fee

    fee_base = max(savings_before_fee, 0.0) if zero_fee_on_negative_savings else savings_before_fee
    provider_revenue = savings_share * fee_base

    customer_net_saving = savings_before_fee - provider_revenue

    return SavingsResult(
        baseline_comparable_cost=baseline_comparable_cost,
        customer_heat_pump_cost_before_fee=customer_cost_before_fee,
        savings_before_fee=savings_before_fee,
        provider_revenue=provider_revenue,
        customer_net_saving=customer_net_saving,
        fuel_price=baseline_fuel_price,
        electricity_price=electricity_price,
    )


def savings_share_for_period(inputs: InputSet, operating_period_index: int) -> float:
    """The provider's shared-savings percentage for a given 1-based operating
    period (1 = first year the contract is generating revenue).

    The real contract is tiered, not flat: a higher share for an initial
    number of years (savings_share_tier1, for savings_share_tier1_years
    years), then a lower share for the rest of the contract term
    (savings_share_tier2). Both tiers and the switch-over year are
    provisional, verbally-supplied figures -- see default_inputs.py.
    """
    tier1_years = int(round(inputs.require("savings_share_tier1_years")))
    if operating_period_index <= tier1_years:
        return inputs.require("savings_share_tier1")
    return inputs.require("savings_share_tier2")


def compute_savings_from_inputs(inputs: InputSet, energy: EnergyResult) -> SavingsResult:
    """Convenience wrapper: year-1 savings straight from an InputSet
    (no price escalation applied)."""
    return compute_savings(
        energy,
        baseline_fuel_price=inputs.require("baseline_fuel_price"),
        avoidable_baseline_nonfuel_costs=inputs.require("genuinely_avoidable_baseline_nonfuel_costs"),
        electricity_price=inputs.require("electricity_price"),
        additional_customer_fixed_electricity_charges=inputs.require(
            "additional_customer_fixed_electricity_charges"
        ),
        customer_paid_heat_pump_opex=inputs.require("customer_paid_heat_pump_opex"),
        savings_share=savings_share_for_period(inputs, 1),
        zero_fee_on_negative_savings=bool(inputs.require("zero_fee_on_negative_savings")),
    )
