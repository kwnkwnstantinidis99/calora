"""Core energy calculations.

Formulas (per the brief, verbatim):

    annual_useful_heat_mwh        = thermal_capacity_kw * equivalent_full_load_hours / 1000
    annual_electricity_mwh        = annual_useful_heat_mwh / system_cop
    baseline_fuel_consumption_mwh = annual_useful_heat_mwh / baseline_heating_efficiency

Boundaries this module enforces:
    - thermal_capacity_kw is useful HEAT output, never electrical input.
    - equivalent_full_load_hours already nets out downtime — no separate
      availability factor is applied on top.
    - system_cop and baseline_heating_efficiency must be supplied on a
      basis that does not double-count auxiliary electricity (see
      cop_includes_auxiliary_electricity in default_inputs.py) or mix fuel
      energy bases (LHV vs HHV) — that consistency is the modeller's
      responsibility when filling in the inputs; this module just applies
      the arithmetic.
    - The SAME useful_heat_mwh figure is used for both the heat-pump and
      the baseline-fuel side of the comparison, by construction.
"""
from __future__ import annotations

from dataclasses import dataclass

from .schema import InputSet


@dataclass(frozen=True)
class EnergyResult:
    useful_heat_mwh: float
    electricity_consumption_mwh: float
    baseline_fuel_consumption_mwh: float
    system_cop: float
    baseline_heating_efficiency: float


def annual_useful_heat_mwh(thermal_capacity_kw: float, equivalent_full_load_hours: float) -> float:
    if thermal_capacity_kw < 0 or equivalent_full_load_hours < 0:
        raise ValueError("thermal_capacity_kw and equivalent_full_load_hours must be >= 0")
    return thermal_capacity_kw * equivalent_full_load_hours / 1000.0


def annual_electricity_consumption_mwh(useful_heat_mwh: float, system_cop: float) -> float:
    if system_cop <= 0:
        raise ValueError("system_cop must be > 0 (it is a divisor)")
    return useful_heat_mwh / system_cop


def baseline_fuel_consumption_mwh(useful_heat_mwh: float, baseline_heating_efficiency: float) -> float:
    if baseline_heating_efficiency <= 0:
        raise ValueError("baseline_heating_efficiency must be > 0 (it is a divisor)")
    if baseline_heating_efficiency > 1.5:
        raise ValueError(
            "baseline_heating_efficiency looks like a percentage (>1.5) — "
            "supply a decimal fraction, e.g. 0.90 for 90%."
        )
    return useful_heat_mwh / baseline_heating_efficiency


def compute_energy(inputs: InputSet) -> EnergyResult:
    """Run the three core energy formulas from an InputSet.

    Raises MissingInputError (via InputSet.require) naming the exact input
    if thermal_capacity_kw, equivalent_full_load_hours, system_cop or
    baseline_heating_efficiency is not yet supplied.
    """
    capacity = inputs.require("thermal_capacity_kw")
    flh = inputs.require("equivalent_full_load_hours")
    cop = inputs.require("system_cop")
    baseline_eff = inputs.require("baseline_heating_efficiency")

    useful_heat = annual_useful_heat_mwh(capacity, flh)
    electricity = annual_electricity_consumption_mwh(useful_heat, cop)
    baseline_fuel = baseline_fuel_consumption_mwh(useful_heat, baseline_eff)

    return EnergyResult(
        useful_heat_mwh=useful_heat,
        electricity_consumption_mwh=electricity,
        baseline_fuel_consumption_mwh=baseline_fuel,
        system_cop=cop,
        baseline_heating_efficiency=baseline_eff,
    )
