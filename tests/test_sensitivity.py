import pytest

from heatpump_model.engine import run_projection
from heatpump_model.sensitivity import (
    one_variable_sensitivity, two_variable_sensitivity, grant_vs_no_grant,
    default_range_from_input, extract_headline_outputs,
)
from examples.example_inputs import build_example_inputs


def test_one_variable_sensitivity_reproduces_base_case_at_base_value():
    inputs = build_example_inputs()
    base_value = inputs.require("system_cop")
    base_result = run_projection(inputs)
    base_outputs = extract_headline_outputs(base_result)

    df = one_variable_sensitivity(inputs, "system_cop", [base_value])
    row = df.iloc[0]
    assert row["project_npv"] == pytest.approx(base_outputs.project_npv)
    assert row["provider_annual_revenue"] == pytest.approx(base_outputs.provider_annual_revenue)


def test_one_variable_sensitivity_varies_output_with_input():
    inputs = build_example_inputs()
    cop_input = inputs.get_input("system_cop")
    values = default_range_from_input(cop_input, steps=3)
    df = one_variable_sensitivity(inputs, "system_cop", values)
    # Higher COP -> less electricity for the same useful heat -> more savings
    # -> more provider revenue.
    revenues = df.sort_values("value")["provider_annual_revenue"].tolist()
    assert revenues == sorted(revenues)


def test_default_range_from_input_requires_low_and_high():
    inputs = build_example_inputs()
    no_range_input = inputs.get_input("baseline_heating_efficiency")  # no low/high set
    with pytest.raises(ValueError):
        default_range_from_input(no_range_input)


def test_two_variable_sensitivity_grid_shape():
    inputs = build_example_inputs()
    elec = inputs.get_input("electricity_price")
    fuel = inputs.get_input("baseline_fuel_price")
    df = two_variable_sensitivity(
        inputs, "electricity_price", default_range_from_input(elec, steps=3),
        "baseline_fuel_price", default_range_from_input(fuel, steps=2),
    )
    assert len(df) == 3 * 2


def test_grant_vs_no_grant_widens_funding_gap_without_grant():
    inputs = build_example_inputs()
    df = grant_vs_no_grant(inputs)
    no_grant_gap = df.loc[df["scenario"] == "no_grant", "funding_gap"].iloc[0]
    with_grant_gap = df.loc[df["scenario"] == "assumed_grant", "funding_gap"].iloc[0]
    assert no_grant_gap > with_grant_gap
