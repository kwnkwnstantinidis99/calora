"""Baseline gas price path: commodity + CO2 tax + (optional) ETS2.

    gas_price(y) = commodity(y) + net_co2_tax(y) + ets2(y)        [DKK/MWh fuel]

    commodity(2025 level) = baseline_fuel_price - co2_tax_net_2025
        baseline_fuel_price is read as an all-in 2025 price that already
        contains the 2025 net CO2 tax (see its notes in default_inputs.py),
        so the tax is peeled off once and then re-added year by year. That
        keeps the CO2 tax from being escalated or counted twice.

Commodity path (input `gas_price_path`):
    "constant_rate"     commodity x (1 + fuel_price_escalation)^(operating_index - 1)
                        -- the original behaviour, applied to the commodity part only.
    "ens_projection"    commodity x ENS(y) / ENS(2025), using Energistyrelsen's
                        socioeconomic gas price projection (Table 8, 2025 prices).
                        Falls ~32% to 2030, then jumps from 2032 when the scenario
                        prices the grid gas as upgraded biogas. Flat after 2045.
    "historical_trend"  commodity x (1 + gas_price_historical_real_escalation)^(y - 2025)
                        -- Eurostat 2015-2025 real CAGR, the method the provider asked for.

Net CO2 tax (input `gas_price_co2_tax_path`, 1 = on):
    on : linear 2025 -> 2030 between co2_tax_net_2025 and co2_tax_net_2030
         (process-energy rebate phasing out), flat outside that window.
    off: held at the 2025 level (the model's behaviour before 2026-10-01).

ETS2 (input `ets2_carbon_price`, DKK/tCO2; 0 = off):
    ets2(y) = ets2_carbon_price x baseline_fuel_emission_factor   for y >= ets2_start_year
    Off by default: whether ETS2 comes ON TOP of the Danish CO2 tax or
    replaces part of it is not settled -- an on/off scenario, not a forecast.

Model prices are REAL (2025 kroner), consistent with the electricity
escalation taken from the same Energistyrelsen projection.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from .schema import InputSet

PRICE_REFERENCE_YEAR = 2025

# Energistyrelsen, "Samfundsøkonomiske beregningsforudsætninger for
# energipriser og emissioner", Table 8, gas at the point of consumption,
# decentral supply, kr./GJ, 2025 prices. https://ens.dk/media/6702/download
# Only the year-on-year SHAPE is used (ratio to 2025); the level comes from
# baseline_fuel_price. All decentral bands move by the same absolute steps,
# so the shape is near-identical across bands.
ENS_GAS_PRICE_KR_PER_GJ: Dict[int, float] = {
    2025: 135.9, 2026: 104.6, 2027: 101.6, 2028: 98.8, 2029: 95.9, 2030: 93.1,
    2031: 94.8, 2032: 184.6, 2033: 184.6, 2034: 184.9, 2035: 185.0, 2036: 184.8,
    2037: 184.8, 2038: 184.8, 2039: 184.9, 2040: 185.0, 2041: 185.0, 2042: 185.0,
    2043: 184.9, 2044: 184.9, 2045: 184.9,
}

GAS_PRICE_PATHS = ("constant_rate", "ens_projection", "historical_trend")

# How the shared-savings CONTRACT sets the baseline gas price that the provider's
# share is calculated on (input `baseline_price_basis`). The customer's real
# saving always uses the actual gas price above; only the provider's fee base
# changes with the deal.
#   locked              baseline_fuel_price at signing (600), flat for the contract
#   carbon_pass_through fixed commodity (600 - co2_tax_net_2025) + the carbon
#                       costs actually charged each year (CO2 tax + ETS2)
#   full_indexation     the actual gas price each year (commodity + carbon)
BASELINE_PRICE_BASES = ("locked", "carbon_pass_through", "full_indexation")


def net_co2_tax_per_mwh_fuel(year: int, tax_2025: float, tax_2030: float) -> float:
    """Linear path between the 2025 and 2030 net CO2-tax components,
    flat outside that window."""
    if year <= 2025:
        return tax_2025
    if year >= 2030:
        return tax_2030
    return tax_2025 + (tax_2030 - tax_2025) * (year - 2025) / 5.0


def ens_gas_index(year: int) -> float:
    first, last = min(ENS_GAS_PRICE_KR_PER_GJ), max(ENS_GAS_PRICE_KR_PER_GJ)
    y = min(max(year, first), last)
    return ENS_GAS_PRICE_KR_PER_GJ[y] / ENS_GAS_PRICE_KR_PER_GJ[PRICE_REFERENCE_YEAR]


@dataclass(frozen=True)
class GasPrice:
    commodity: float
    co2_tax: float
    ets2: float

    @property
    def total(self) -> float:
        return self.commodity + self.co2_tax + self.ets2

    @property
    def carbon(self) -> float:
        return self.co2_tax + self.ets2


def uses_price_path(inputs: InputSet) -> bool:
    """True when the input set carries the gas-price-path inputs (older
    input sets without them keep the original single-rate behaviour)."""
    return ("gas_price_path" in inputs and inputs.value("gas_price_path") is not None
            and inputs.value("period0_calendar_year") is not None)


def gas_price(inputs: InputSet, operating_index: int, year: int,
              base_price: Optional[float] = None) -> GasPrice:
    base = inputs.require("baseline_fuel_price") if base_price is None else base_price
    t25 = float(inputs.require("co2_tax_net_2025"))
    t30 = float(inputs.require("co2_tax_net_2030"))
    commodity0 = base - t25

    path = inputs.require("gas_price_path")
    if path == "constant_rate":
        commodity = commodity0 * (1.0 + inputs.require("fuel_price_escalation")) ** (operating_index - 1)
    elif path == "ens_projection":
        commodity = commodity0 * ens_gas_index(year)
    elif path == "historical_trend":
        rate = inputs.require("gas_price_historical_real_escalation")
        commodity = commodity0 * (1.0 + rate) ** (year - PRICE_REFERENCE_YEAR)
    else:
        raise NotImplementedError(f"gas_price_path={path!r} -- supported: {', '.join(GAS_PRICE_PATHS)}")

    co2 = net_co2_tax_per_mwh_fuel(year, t25, t30) if inputs.value("gas_price_co2_tax_path") else t25

    ets2 = 0.0
    carbon_price = inputs.value("ets2_carbon_price") or 0.0
    start = inputs.value("ets2_start_year")
    if carbon_price > 0 and start is not None and year >= int(start):
        ets2 = carbon_price * float(inputs.require("baseline_fuel_emission_factor"))

    return GasPrice(commodity=commodity, co2_tax=co2, ets2=ets2)


def contract_gas_price(inputs: InputSet, actual: GasPrice) -> float:
    """Baseline gas price the contract uses for the provider's fee base."""
    basis = inputs.value("baseline_price_basis") if "baseline_price_basis" in inputs else None
    if basis in (None, "full_indexation"):
        return actual.total
    base = inputs.require("baseline_fuel_price")
    if basis == "locked":
        return base
    if basis == "carbon_pass_through":
        return (base - float(inputs.require("co2_tax_net_2025"))) + actual.carbon
    raise NotImplementedError(f"baseline_price_basis={basis!r} -- supported: {', '.join(BASELINE_PRICE_BASES)}")
