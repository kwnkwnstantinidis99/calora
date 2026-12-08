"""Print CO2 emissions, CO2 savings, abatement cost and the (informational)
CO2 tax avoided, on top of the placeholder run in
draft_run_with_placeholders.py.

    python3 -m examples.emissions_report
"""
from __future__ import annotations

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.emissions import compute_emissions
from heatpump_model.engine import run_projection
from examples.draft_run_with_placeholders import _with_placeholder_values


def _report(title: str, inputs) -> None:
    proj = run_projection(inputs)
    res = compute_emissions(inputs, proj)
    print(f"=== {title} ===")
    if res.errors:
        print("\n".join(res.errors))
        return
    print(f"{'Period':>6} {'Year':>5} {'Grid g/kWh':>10} {'Baseline t':>11} "
          f"{'Heat pump t':>11} {'Saved t':>9} {'Extra cost DKK':>15} {'CO2 tax avoided':>16}")
    for r in res.periods:
        print(f"{r.period:>6} {r.calendar_year:>5} {r.grid_emission_factor_t_per_mwh * 1000:>10.1f} "
              f"{r.baseline_emissions_t:>11,.0f} {r.heat_pump_emissions_t:>11,.0f} "
              f"{r.co2_saved_t:>9,.0f} {r.extra_cost_vs_baseline:>15,.0f} {r.avoided_co2_tax:>16,.0f}")
    print(f"\nCO2 saved, first operating year: {res.first_year_co2_saved_t:,.0f} t")
    print(f"CO2 saved, whole horizon:        {res.total_co2_saved_t:,.0f} t "
          f"({res.reduction_vs_baseline:.0%} below baseline)")
    if res.abatement_cost_dkk_per_t is not None:
        print(f"Abatement cost (levelised):      {res.abatement_cost_dkk_per_t:,.0f} DKK/tCO2")
    print(f"CO2 tax avoided (informational): {res.total_avoided_co2_tax:,.0f} DKK")
    for n in res.notes:
        print(f"  - {n}")
    print()


def main() -> None:
    base = _with_placeholder_values(build_default_inputs())
    _report("Location-based (Energistyrelsen grid projection)", base)
    _report("Market-based, residual mix 2025 (0.338 t/MWh flat)",
            base.with_overrides({"grid_emission_factor_override": 0.338}))


if __name__ == "__main__":
    main()
