import pytest

from heatpump_model.energy import EnergyResult
from heatpump_model.savings import compute_savings, savings_share_for_period
from heatpump_model.default_inputs import build_default_inputs


def _energy():
    return EnergyResult(
        useful_heat_mwh=2000.0,
        electricity_consumption_mwh=666.6667,
        baseline_fuel_consumption_mwh=2222.2222,
        system_cop=3.0,
        baseline_heating_efficiency=0.9,
    )


def test_compute_savings_positive_case():
    energy = _energy()
    result = compute_savings(
        energy,
        baseline_fuel_price=450.0,
        avoidable_baseline_nonfuel_costs=10000.0,
        electricity_price=700.0,
        additional_customer_fixed_electricity_charges=0.0,
        customer_paid_heat_pump_opex=0.0,
        savings_share=0.7,
        zero_fee_on_negative_savings=True,
    )
    expected_baseline_cost = 2222.2222 * 450.0 + 10000.0
    expected_customer_cost = 666.6667 * 700.0
    expected_savings_before_fee = expected_baseline_cost - expected_customer_cost
    expected_revenue = 0.7 * expected_savings_before_fee
    expected_net = expected_savings_before_fee - expected_revenue

    assert result.baseline_comparable_cost == pytest.approx(expected_baseline_cost)
    assert result.customer_heat_pump_cost_before_fee == pytest.approx(expected_customer_cost)
    assert result.savings_before_fee == pytest.approx(expected_savings_before_fee)
    assert result.provider_revenue == pytest.approx(expected_revenue)
    assert result.customer_net_saving == pytest.approx(expected_net)


def test_zero_fee_rule_zeroes_revenue_on_negative_savings():
    energy = _energy()
    # Make the heat pump clearly more expensive than baseline (negative savings).
    result = compute_savings(
        energy,
        baseline_fuel_price=50.0,
        avoidable_baseline_nonfuel_costs=0.0,
        electricity_price=5000.0,
        additional_customer_fixed_electricity_charges=0.0,
        customer_paid_heat_pump_opex=0.0,
        savings_share=0.7,
        zero_fee_on_negative_savings=True,
    )
    assert result.savings_before_fee < 0
    assert result.provider_revenue == 0.0
    # Customer keeps the full (negative) outcome — no fee charged either way.
    assert result.customer_net_saving == pytest.approx(result.savings_before_fee)


def test_zero_fee_rule_disabled_allows_negative_fee():
    energy = _energy()
    result = compute_savings(
        energy,
        baseline_fuel_price=50.0,
        avoidable_baseline_nonfuel_costs=0.0,
        electricity_price=5000.0,
        additional_customer_fixed_electricity_charges=0.0,
        customer_paid_heat_pump_opex=0.0,
        savings_share=0.7,
        zero_fee_on_negative_savings=False,
    )
    assert result.savings_before_fee < 0
    assert result.provider_revenue == pytest.approx(0.7 * result.savings_before_fee)
    assert result.provider_revenue < 0


def test_provider_opex_never_enters_customer_cost():
    """Provider-paid maintenance/insurance/repair must never appear in the
    customer's cost — it is deducted from the provider's revenue elsewhere
    (cash-flow module), not here."""
    energy = _energy()
    result = compute_savings(
        energy,
        baseline_fuel_price=450.0,
        avoidable_baseline_nonfuel_costs=0.0,
        electricity_price=700.0,
        additional_customer_fixed_electricity_charges=0.0,
        customer_paid_heat_pump_opex=0.0,
        savings_share=0.7,
        zero_fee_on_negative_savings=True,
    )
    # customer_heat_pump_cost_before_fee depends only on electricity + explicit
    # customer-paid charges — verified by construction of the function
    # signature (there is no heatpump-opex parameter to compute_savings at all).
    assert result.customer_heat_pump_cost_before_fee == pytest.approx(666.6667 * 700.0)


def test_savings_share_switches_tiers_after_tier1_years():
    inputs = build_default_inputs().with_overrides({
        "savings_share_tier1": 0.95,
        "savings_share_tier1_years": 6,
        "savings_share_tier2": 0.55,
    })
    for period in range(1, 7):
        assert savings_share_for_period(inputs, period) == pytest.approx(0.95)
    for period in range(7, 11):
        assert savings_share_for_period(inputs, period) == pytest.approx(0.55)
