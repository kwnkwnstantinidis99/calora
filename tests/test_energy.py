import pytest

from heatpump_model.energy import (
    annual_useful_heat_mwh,
    annual_electricity_consumption_mwh,
    baseline_fuel_consumption_mwh,
    compute_energy,
)
from heatpump_model.schema import MissingInputError
from heatpump_model.default_inputs import build_default_inputs


def test_annual_useful_heat_mwh():
    # 500 kWth * 4000 h / 1000 = 2000 MWh
    assert annual_useful_heat_mwh(500.0, 4000.0) == pytest.approx(2000.0)


def test_annual_electricity_consumption_mwh():
    assert annual_electricity_consumption_mwh(2000.0, 3.0) == pytest.approx(2000.0 / 3.0)


def test_baseline_fuel_consumption_mwh():
    assert baseline_fuel_consumption_mwh(2000.0, 0.9) == pytest.approx(2000.0 / 0.9)


def test_baseline_fuel_consumption_rejects_percentage_looking_input():
    with pytest.raises(ValueError):
        baseline_fuel_consumption_mwh(2000.0, 90.0)  # looks like "90%" typed as 90, not 0.9


def test_electricity_consumption_rejects_zero_cop():
    with pytest.raises(ValueError):
        annual_electricity_consumption_mwh(2000.0, 0.0)


def test_compute_energy_end_to_end():
    from heatpump_model.schema import InputSet
    base = build_default_inputs()
    inputs = base.with_overrides({
        "thermal_capacity_kw": 1000.0,
        "equivalent_full_load_hours": 4000.0,
        "system_cop": 3.0,
        "baseline_heating_efficiency": 0.88,
    })
    result = compute_energy(inputs)
    assert result.useful_heat_mwh == pytest.approx(4000.0)
    assert result.electricity_consumption_mwh == pytest.approx(4000.0 / 3.0)
    assert result.baseline_fuel_consumption_mwh == pytest.approx(4000.0 / 0.88)


def test_compute_energy_raises_clearly_on_missing_input():
    # thermal_capacity_kw is a real, filled-in value in the default scaffold
    # now (the default inputs) -- force it back to
    # missing here to test the MissingInputError path itself, independent of
    # which inputs happen to be filled in on a given day.
    base = build_default_inputs().with_overrides({"thermal_capacity_kw": None})
    with pytest.raises(MissingInputError) as exc:
        compute_energy(base)
    assert "thermal_capacity_kw" in str(exc.value)
