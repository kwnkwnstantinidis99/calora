import pytest

from heatpump_model import metrics
from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.emissions import (
    ENS_GRID_EF_G_PER_KWH,
    compute_emissions,
    grid_emission_factor_t_per_mwh,
    net_co2_tax_per_mwh_fuel,
)
from heatpump_model.engine import run_projection
from examples.draft_run_with_placeholders import _with_placeholder_values


def _inputs():
    return _with_placeholder_values(build_default_inputs())


def test_grid_factor_lookup_clamp_and_override():
    assert grid_emission_factor_t_per_mwh(2030) == pytest.approx(0.02524)
    assert grid_emission_factor_t_per_mwh(2040) == pytest.approx(ENS_GRID_EF_G_PER_KWH[2035] / 1000)
    assert grid_emission_factor_t_per_mwh(2030, override=0.338) == pytest.approx(0.338)
    with pytest.raises(ValueError):
        grid_emission_factor_t_per_mwh(2020)


def test_co2_tax_path_is_linear_then_flat():
    assert net_co2_tax_per_mwh_fuel(2024, 101, 177) == 101
    assert net_co2_tax_per_mwh_fuel(2027, 101, 177) == pytest.approx(101 + 76 * 2 / 5)
    assert net_co2_tax_per_mwh_fuel(2035, 101, 177) == 177


def test_emissions_match_hand_calculation():
    inputs = _inputs()
    proj = run_projection(inputs)
    res = compute_emissions(inputs, proj)
    assert res.errors == []
    first = res.periods[0]
    p = proj.periods[first.period]
    assert first.calendar_year == 2026 + first.period
    assert first.baseline_emissions_t == pytest.approx(p.baseline_fuel_consumption_mwh * 0.1997)
    assert first.heat_pump_emissions_t == pytest.approx(
        p.electricity_consumption_mwh * ENS_GRID_EF_G_PER_KWH[first.calendar_year] / 1000)
    assert res.total_co2_saved_t == pytest.approx(sum(r.co2_saved_t for r in res.periods))
    assert res.total_co2_saved_t > 0
    assert 0 < res.reduction_vs_baseline < 1


def test_abatement_cost_is_npv_cost_over_npv_co2():
    inputs = _inputs()
    proj = run_projection(inputs)
    res = compute_emissions(inputs, proj)
    b = proj.budget
    costs = [b.equipment + b.installation_integration + b.one_time_project_costs + b.contingency]
    co2 = [0.0]
    by_period = {r.period: r for r in res.periods}
    for p in proj.periods[1:]:
        r = by_period.get(p.period)
        costs.append(r.extra_cost_vs_baseline if r else 0.0)
        co2.append(r.co2_saved_t if r else 0.0)
    rate = proj.discount_rate_used  # real, like the cash flows
    assert res.abatement_cost_dkk_per_t == pytest.approx(metrics.npv(rate, costs) / metrics.npv(rate, co2))


def test_zero_grid_factor_means_zero_heat_pump_emissions():
    inputs = _inputs().with_overrides({"grid_emission_factor_override": 0.0})
    res = compute_emissions(inputs, run_projection(inputs))
    assert res.total_heat_pump_emissions_t == 0
    assert res.total_co2_saved_t == pytest.approx(res.total_baseline_emissions_t)


def test_missing_emissions_input_does_not_block_projection():
    inputs = _inputs().with_overrides({"baseline_fuel_emission_factor": None})
    proj = run_projection(inputs)
    assert proj.errors == []
    res = compute_emissions(inputs, proj)
    assert res.periods == []
    assert any("baseline_fuel_emission_factor" in e for e in res.errors)
