"""CO2 emissions, CO2 savings and abatement cost.

Runs ON TOP of a finished `run_projection()` result -- it reuses the
engine's own per-period energy volumes and cost figures and adds no new
energy or cash-flow formulas. The financial projection is unchanged by
this module; nothing here feeds back into revenue, tax or cash.

Formulas
--------
For every operating period n (calendar year y = period0_calendar_year + n):

    baseline_emissions_t_n = baseline_fuel_consumption_mwh_n * baseline_fuel_emission_factor
    heat_pump_emissions_t_n = electricity_consumption_mwh_n * grid_emission_factor(y)
    co2_saved_t_n           = baseline_emissions_t_n - heat_pump_emissions_t_n

Levelised abatement cost (DKK per tonne CO2 avoided):

    extra_cost_n = heat_pump_side_cost_n - baseline_comparable_cost_n
        heat_pump_side_cost_n = customer_heat_pump_cost_before_fee_n
                                + provider_paid_operating_costs_n
        period 0 carries the physical project investment
        (equipment + installation + one-time project costs + contingency)

    abatement_cost = NPV(extra_cost) / NPV(co2_saved_t)      [same discount rate]

    Negative = the heat pump cuts CO2 AND costs less over the horizon
    ("negative-cost abatement"). Positive = what each avoided tonne costs.

Embedded carbon cost avoided (informational ONLY):

    avoided_co2_tax_n = baseline_fuel_consumption_mwh_n * carbon_cost_per_mwh_fuel(y)
        carbon cost = net CO2 tax (+ ETS2 when switched on), exactly as
        fuel_price.py priced it into the gas price.

    The carbon cost is ALREADY INSIDE the engine's gas price, so this
    figure is NOT added to any cash flow -- doing so would double count it. It shows how much of the baseline cost the
    project avoids because of carbon pricing, and how that grows as the
    process-energy rebate phases out towards 2030.

Boundaries / simplifications (state them, per the model's rules):
    - Location-based (physical grid) Scope 2 view by default, using the
      Danish Energy Agency's year-by-year projection of the consumption-based
      electricity emission factor (2024-2035, 125% method, CO2e, AR5 GWPs).
      Years after 2035 are held flat at the 2035 value (no further decline
      assumed); years before 2024 are not supported.
      Setting `grid_emission_factor_override` replaces the projection with a
      flat factor -- e.g. the residual mix for a market-based view.
    - Baseline factor is the fossil natural-gas factor. The Danish gas grid
      also carries biomethane; a grid-average gas factor would be lower and
      the saving correspondingly smaller. Fuel MWh must be on the same
      energy basis (lower heating value) as the factor.
    - Cost view is the CUSTOMER/project view with taxes included, not a
      socioeconomic one; grants and financing costs are excluded (they move
      money between parties, they do not change the cost of abatement).
    - Only the modelled horizon counts. A heat pump typically lives well
      beyond the 10-year contract, so charging the full investment against
      ~10 years of savings OVERSTATES the abatement cost; no residual value
      is credited.
    - After the contract ends, provider-paid maintenance/insurance/repair
      stop appearing in the projection, so post-contract O&M is not counted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import metrics
from .engine import ProjectionResult, real_discount_rate
from .fuel_price import gas_price, net_co2_tax_per_mwh_fuel, uses_price_path  # noqa: F401 (re-exported)
from .schema import InputSet

# Danish Energy Agency (Energistyrelsen), "El-emissionsfaktoren (2024-2035)",
# methodology note dated 2024-09-10, national (DK) consumption-based
# electricity emission factor, g CO2e/kWh (== kg CO2e/MWh).
# https://ens.dk/media/3506/download
ENS_GRID_EF_G_PER_KWH: Dict[int, float] = {
    2024: 73.8, 2025: 58.92, 2026: 50.8, 2027: 43.06, 2028: 35.42, 2029: 30.08,
    2030: 25.24, 2031: 22.06, 2032: 22.02, 2033: 21.32, 2034: 20.54, 2035: 18.78,
}

EMISSIONS_INPUT_IDS = {
    "period0_calendar_year",
    "baseline_fuel_emission_factor",
    "grid_emission_factor_override",
    "co2_tax_net_2025",
    "co2_tax_net_2030",
}


def grid_emission_factor_t_per_mwh(year: int, override: Optional[float] = None) -> float:
    """tCO2e per MWh of electricity for a calendar year."""
    if override is not None:
        return float(override)
    first, last = min(ENS_GRID_EF_G_PER_KWH), max(ENS_GRID_EF_G_PER_KWH)
    if year < first:
        raise ValueError(f"No grid emission factor before {first} (asked for {year}).")
    return ENS_GRID_EF_G_PER_KWH[min(year, last)] / 1000.0


@dataclass(frozen=True)
class EmissionsPeriod:
    period: int
    calendar_year: int
    baseline_emissions_t: float
    heat_pump_emissions_t: float
    co2_saved_t: float
    grid_emission_factor_t_per_mwh: float
    extra_cost_vs_baseline: float
    avoided_co2_tax: float


@dataclass
class EmissionsResult:
    periods: List[EmissionsPeriod]
    total_baseline_emissions_t: Optional[float]
    total_heat_pump_emissions_t: Optional[float]
    total_co2_saved_t: Optional[float]
    first_year_co2_saved_t: Optional[float]
    reduction_vs_baseline: Optional[float]
    abatement_cost_dkk_per_t: Optional[float]
    total_avoided_co2_tax: Optional[float]
    grid_basis: str
    notes: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _empty(errors: List[str], basis: str = "n/a") -> EmissionsResult:
    return EmissionsResult(periods=[], total_baseline_emissions_t=None,
                           total_heat_pump_emissions_t=None, total_co2_saved_t=None,
                           first_year_co2_saved_t=None, reduction_vs_baseline=None,
                           abatement_cost_dkk_per_t=None, total_avoided_co2_tax=None,
                           grid_basis=basis, errors=errors)


def compute_emissions(inputs: InputSet, projection: ProjectionResult,
                      discount_rate_override: Optional[float] = None) -> EmissionsResult:
    if projection.errors or not projection.periods:
        return _empty(["Projection did not run -- emissions not computed."] + list(projection.errors))

    required = ["period0_calendar_year", "baseline_fuel_emission_factor",
                "co2_tax_net_2025", "co2_tax_net_2030"]
    missing = [i for i in required if inputs.value(i) is None]
    if missing:
        return _empty([f"Missing emissions input: {m}" for m in missing])

    year0 = int(round(inputs.require("period0_calendar_year")))
    fuel_ef = float(inputs.require("baseline_fuel_emission_factor"))
    override = inputs.value("grid_emission_factor_override")
    tax25 = float(inputs.require("co2_tax_net_2025"))
    tax30 = float(inputs.require("co2_tax_net_2030"))
    rate = (discount_rate_override if discount_rate_override is not None
            else real_discount_rate(inputs))

    basis = ("flat override (e.g. market-based residual mix)" if override is not None
             else "location-based, Energistyrelsen 2024-2035 projection")

    budget = projection.budget
    physical_capex = (budget.equipment + budget.installation_integration
                      + budget.one_time_project_costs + budget.contingency)

    first_op = next((q.period for q in projection.periods if q.is_operating), 1)
    rows: List[EmissionsPeriod] = []
    cost_series: List[float] = [physical_capex]   # period 0
    co2_series: List[float] = [0.0]
    for p in projection.periods[1:]:
        if not p.is_operating:
            cost_series.append(0.0)
            co2_series.append(0.0)
            continue
        year = year0 + p.period
        grid_ef = grid_emission_factor_t_per_mwh(year, override)
        base_t = p.baseline_fuel_consumption_mwh * fuel_ef
        hp_t = p.electricity_consumption_mwh * grid_ef
        saved = base_t - hp_t
        extra = (p.customer_heat_pump_cost_before_fee + p.provider_paid_operating_costs
                 - p.baseline_comparable_cost)
        if uses_price_path(inputs):
            # same carbon component the engine priced in (CO2 tax path + ETS2 if on)
            carbon = gas_price(inputs, p.period - first_op + 1, year).carbon
        else:
            carbon = net_co2_tax_per_mwh_fuel(year, tax25, tax30)
        avoided_tax = p.baseline_fuel_consumption_mwh * carbon
        rows.append(EmissionsPeriod(
            period=p.period, calendar_year=year, baseline_emissions_t=base_t,
            heat_pump_emissions_t=hp_t, co2_saved_t=saved,
            grid_emission_factor_t_per_mwh=grid_ef, extra_cost_vs_baseline=extra,
            avoided_co2_tax=avoided_tax,
        ))
        cost_series.append(extra)
        co2_series.append(saved)

    if not rows:
        return _empty(["No operating periods within the analysis horizon."], basis)

    total_base = sum(r.baseline_emissions_t for r in rows)
    total_hp = sum(r.heat_pump_emissions_t for r in rows)
    total_saved = sum(r.co2_saved_t for r in rows)
    pv_co2 = metrics.npv(rate, co2_series)
    abatement = (metrics.npv(rate, cost_series) / pv_co2) if pv_co2 > 0 else None

    notes = [
        f"Grid factor basis: {basis}.",
        "Abatement cost: customer/project view incl. taxes, excl. grants and financing; "
        "only the modelled horizon counts and no residual value is credited, so it is "
        "conservative (likely overstated) for an asset that outlives the contract.",
        "Avoided CO2 tax (+ETS2 if on) is already inside the gas price -- informational only, "
        "never add it to the cash flow.",
    ]
    if abatement is None:
        notes.append("Abatement cost not computed: the project does not save CO2 over the horizon.")

    return EmissionsResult(
        periods=rows,
        total_baseline_emissions_t=total_base,
        total_heat_pump_emissions_t=total_hp,
        total_co2_saved_t=total_saved,
        first_year_co2_saved_t=rows[0].co2_saved_t,
        reduction_vs_baseline=(total_saved / total_base) if total_base > 0 else None,
        abatement_cost_dkk_per_t=abatement,
        total_avoided_co2_tax=sum(r.avoided_co2_tax for r in rows),
        grid_basis=basis,
        notes=notes,
    )
