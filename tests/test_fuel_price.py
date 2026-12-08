import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from heatpump_model.fuel_price import ENS_GAS_PRICE_KR_PER_GJ, ens_gas_index, gas_price
from examples.draft_run_with_placeholders import _with_placeholder_values


def _inputs(**ov):
    base = _with_placeholder_values(build_default_inputs())
    return base.with_overrides(ov) if ov else base


def _gas_by_year(inputs):
    proj = run_projection(inputs)
    y0 = int(inputs.require("period0_calendar_year"))
    return {y0 + p.period: p.baseline_fuel_price for p in proj.periods if p.is_operating}


def test_co2_path_off_reproduces_the_old_flat_price():
    gas = _gas_by_year(_inputs(gas_price_co2_tax_path=0))
    assert all(v == pytest.approx(610.0) for v in gas.values())


def test_base_case_adds_the_co2_tax_step_up_only():
    gas = _gas_by_year(_inputs())
    assert gas[2028] == pytest.approx(509 + 101 + 76 * 3 / 5)
    assert gas[2030] == pytest.approx(509 + 177)
    assert gas[2037] == pytest.approx(509 + 177)


def test_escalation_applies_to_commodity_not_tax():
    inputs = _inputs(fuel_price_escalation=0.10)
    g = gas_price(inputs, operating_index=2, year=2030)
    assert g.commodity == pytest.approx(509 * 1.10)
    assert g.co2_tax == pytest.approx(177)


def test_ens_projection_uses_the_table_shape():
    gas = _gas_by_year(_inputs(gas_price_path="ens_projection"))
    ratio = ENS_GAS_PRICE_KR_PER_GJ[2032] / ENS_GAS_PRICE_KR_PER_GJ[2025]
    assert gas[2032] == pytest.approx(509 * ratio + 177)
    assert ens_gas_index(2060) == ens_gas_index(2045)


def test_historical_trend_indexed_from_2025():
    gas = _gas_by_year(_inputs(gas_price_path="historical_trend"))
    assert gas[2030] == pytest.approx(509 * 1.0387 ** 5 + 177)


def test_ets2_only_from_start_year():
    inputs = _inputs(ets2_carbon_price=336.0, ets2_start_year=2030)
    assert gas_price(inputs, 1, 2029).ets2 == 0
    assert gas_price(inputs, 1, 2030).ets2 == pytest.approx(336.0 * 0.1997)


def test_higher_carbon_cost_raises_provider_revenue():
    rev = lambda i: sum(p.provider_service_revenue for p in run_projection(i).periods)
    assert rev(_inputs()) > rev(_inputs(gas_price_co2_tax_path=0))
    assert rev(_inputs(ets2_carbon_price=336.0)) > rev(_inputs())


def _totals(**ov):
    r = run_projection(_inputs(**ov))
    rev = sum(p.provider_service_revenue for p in r.periods)
    cust = sum(p.customer_net_saving or 0 for p in r.periods if p.contract_active)
    return rev, cust


def test_locked_deal_keeps_carbon_increase_with_the_customer():
    locked_rev, locked_cust = _totals(baseline_price_basis="locked")
    cpt_rev, cpt_cust = _totals(baseline_price_basis="carbon_pass_through")
    frozen_rev, _ = _totals(gas_price_co2_tax_path=0)
    assert locked_rev == pytest.approx(frozen_rev)          # fee as if the tax never rose
    assert cpt_rev > locked_rev and locked_cust > cpt_cust
    # the same total saving is only split differently
    assert locked_rev + locked_cust == pytest.approx(cpt_rev + cpt_cust)


def test_carbon_pass_through_ignores_commodity_moves():
    a, _ = _totals(baseline_price_basis="carbon_pass_through")
    b, _ = _totals(baseline_price_basis="carbon_pass_through", gas_price_path="ens_projection")
    assert a == pytest.approx(b)
    c, _ = _totals(baseline_price_basis="full_indexation", gas_price_path="ens_projection")
    assert c != pytest.approx(a)
