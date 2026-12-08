"""A fully populated, CLEARLY ILLUSTRATIVE input set.

Every number in this file is a made-up, round placeholder chosen only to
exercise the calculation engine end to end (and to give the tests and the
Excel export something concrete to run against). None of it is real
The provider data, none of it is a literature-backed "typical" range, and
none of it should be read as a claim about the actual first installation.

Every Input here is tagged status=ASSUMPTION with
source="Illustrative example — replace with real project data" so this is
impossible to mistake for confirmed data if it ever leaks into a report.

Swap this file out (or build a second one) once real figures exist — the
engine does not care where an InputSet comes from.
"""
from __future__ import annotations

import dataclasses

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.schema import Input, InputSet, InputStatus

_SOURCE = "Illustrative example — replace with real project data"
_YEAR = 2026


def _set(inputs: InputSet, id_, value, *, low=None, high=None, status=InputStatus.ASSUMPTION,
         source=_SOURCE, reference_year=_YEAR, notes=None) -> Input:
    current = inputs.get_input(id_)
    return dataclasses.replace(
        current, value=value, low=low, high=high, status=status,
        source=source, reference_year=reference_year,
        notes=(notes if notes is not None else current.notes),
    )


def build_example_inputs() -> InputSet:
    base = build_default_inputs()
    overrides = {}

    def set_(id_, value, **kwargs):
        overrides[id_] = _set(base, id_, value, **kwargs)

    # Technical and energy — an illustrative 2 MWth industrial heat pump
    set_("thermal_capacity_kw", 2000.0)
    set_("equivalent_full_load_hours", 4000.0, low=3500.0, high=4500.0)
    set_("system_cop", 3.0, low=2.6, high=3.4)
    set_("baseline_heating_efficiency", 0.88)
    set_("baseline_fuel_type", "natural gas")

    # Energy prices and operating costs
    set_("electricity_price", 700.0, low=550.0, high=950.0)
    set_("baseline_fuel_price", 450.0, low=350.0, high=600.0)
    set_("additional_customer_fixed_electricity_charges", 0.0)
    set_("customer_paid_heat_pump_opex", 0.0)
    set_("provider_paid_maintenance_cost", 150000.0, low=100000.0, high=220000.0)
    set_("provider_paid_insurance_cost", 40000.0)
    set_("provider_paid_repair_reserve_cost", 60000.0)
    set_("genuinely_avoidable_baseline_nonfuel_costs", 50000.0)
    set_("electricity_price_escalation", 0.02)
    set_("fuel_price_escalation", 0.02)

    # Investment and implementation
    set_("capex_equipment", 7000000.0, low=6000000.0, high=8500000.0,
         notes="Proxy line used for the 'installed investment cost' sensitivity variable.")
    set_("capex_installation_integration", 1800000.0)
    set_("capex_one_time_project_costs", 500000.0)
    set_("contingency_rate", 0.10)
    set_("company_setup_costs", 150000.0)
    set_("initial_working_capital", 400000.0)
    set_("liquidity_reserve_target", 500000.0)
    set_("financing_fees_rate", 0.01)
    set_("vat_funding_required", 0.0)
    set_("commissioning_delay_months", 0.0, low=0.0, high=6.0)

    # Shared-savings contract -- tiered: higher provider share early, lower after year 6
    set_("savings_share_tier1", 0.95, low=0.90, high=0.98)
    set_("savings_share_tier1_years", 6)
    set_("savings_share_tier2", 0.55, low=0.45, high=0.65)
    set_("contract_duration_years", 10)
    set_("zero_fee_on_negative_savings", 1)

    # Grant
    set_("grant_eligible_cost", 9000000.0)
    set_("grant_rate", 0.20, low=0.0, high=0.30)
    set_("grant_cap", 2000000.0)
    set_("grant_expected", 1)
    set_("grant_payment_delay_months", 0.0, low=0.0, high=12.0)

    # Debt and equity — deliberately conservative gearing for a first installation
    set_("loan_amount", 4000000.0)
    set_("loan_interest_rate", 0.045, low=0.030, high=0.065)
    set_("loan_tenor_years", 10, low=7, high=12)
    set_("loan_payment_frequency", "annual")
    set_("loan_grace_period_years", 0)
    set_("loan_balloon_payment", 0.0)
    set_("equity_contribution", 5520000.0,
         notes="Set to balance sources = uses exactly at base-case values "
               "(equity = total funding requirement - grant - debt).")
    set_("annual_working_capital_change", 0.0)

    # Tax and valuation
    set_("corporate_tax_rate", 0.22)
    set_("depreciation_method", "declining_balance")
    set_("depreciation_declining_rate", 0.25)
    set_("depreciation_years", 10,
         notes="Unused while depreciation_method='declining_balance' -- kept set so "
               "toggling back to 'straight_line' in this example still runs cleanly.")
    set_("corporate_overhead", 100000.0)
    set_("discount_rate_project", 0.06)
    set_("analysis_horizon_years", 15)

    return _apply_full_inputs(base, overrides)


def _apply_full_inputs(base: InputSet, overrides: dict) -> InputSet:
    """with_overrides only replaces .value — here we also want to carry the
    low/high/status/source/notes changes, so rebuild the InputSet directly
    from the full replacement Input objects."""
    all_inputs = []
    for inp in base:
        all_inputs.append(overrides.get(inp.id, inp))
    return InputSet(all_inputs)
