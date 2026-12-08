"""The web payload carries the same CO2 numbers as heatpump_model.emissions."""
from heatpump_model.emissions import compute_emissions
from heatpump_model.engine import run_projection
from webapp import model_service as ms


def test_run_includes_emissions_matching_the_model():
    out = ms.run({}, size_loan_to_gap=False)
    e = out["emissions"]
    assert e["ok"] is True
    inputs = ms.build_inputs({})
    ref = compute_emissions(inputs, run_projection(inputs))
    assert abs(e["total_saved_t"] - ref.total_co2_saved_t) < 1e-6
    assert abs(e["abatement_cost"] - ref.abatement_cost_dkk_per_t) < 1e-6
    assert e["periods"][0]["year"] == ref.periods[0].calendar_year


def test_grid_override_is_editable_and_nullable():
    out = ms.run({"grid_emission_factor_override": 0.338})
    assert all(abs(p["grid_g_per_kwh"] - 338) < 1e-9 for p in out["emissions"]["periods"])
    assert ms.run({"grid_emission_factor_override": None})["emissions"]["ok"] is True
