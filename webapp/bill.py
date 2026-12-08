"""What the customer actually pays: market price + tariffs + taxes, for the
gas boiler today and for the heat pump, per MWh and per year.

The model itself works with two all-in prices (electricity_price and
baseline_fuel_price). This module shows what is inside them, line by line,
and can write market-based all-in prices back into a scenario.

Every rate below carries its source. Rates are excl. VAT (a VAT-registered
business recovers it). Gas taxes are set per Nm3 and converted with
NM3_KWH (upper heating value, the basis of the neutral gas price).
Rules for the year chosen: 2026 rates throughout, except the CO2-tax
process rebate, which follows the legislated phase-out.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

NM3_KWH = 11.0   # kWh per Nm3 natural gas, upper heating value (~39.6 MJ/Nm3)
TAX_YEAR = 2026


def _per_mwh(dkk_per_nm3: float) -> float:
    return dkk_per_nm3 / NM3_KWH * 1000.0


# Share of the CO2 tax refunded for PROCESS use (non-quota companies).
# 2025 53.33%, 2026 42.67%, 2027 32% (PwC Afgiftsvejledning 2026; BDO 2025);
# gone from 2030 (Green tax reform for industry); 2028-29 linear in between,
# the same simplification the model's gas_price_co2_tax_path uses.
CO2_PROCESS_REFUND = {2025: 0.5333, 2026: 0.4267, 2027: 0.32, 2028: 0.2133, 2029: 0.1067, 2030: 0.0}

RATES: Dict[str, Dict[str, Any]] = {
    # ---- electricity, DKK per MWh of electricity -------------------------------------------
    "el_supplier": {"value": 15.0, "unit": "DKK/MWh", "kind": "assumption",
                    "label": "Electricity supplier's margin and fees",
                    "source": "Assumption. Replace with the customer's supply contract."},
    "el_energinet_net": {"value": 43.0, "unit": "DKK/MWh", "kind": "tariff",
                         "label": "Energinet grid tariff (nettarif)",
                         "source": "Energinet tarifkatalog 2026: nettarif, distribution-connected consumers, 4.3 øre/kWh."},
    "el_energinet_system": {"value": 72.0, "unit": "DKK/MWh", "kind": "tariff",
                            "label": "Energinet system tariff (systemtarif)",
                            "source": "Energinet tarifkatalog 2026: systemtarif 7.2 øre/kWh (0.72 øre above 100 GWh/yr)."},
    "el_dso": {"value": 50.0, "unit": "DKK/MWh", "kind": "assumption",
               "label": "Local grid company tariff",
               "source": "Assumption until the customer's grid company and tariff are chosen; depends strongly on the "
                         "connection level (A/B/C customer) and time of use."},
    "el_tax": {"value": 4.0, "unit": "DKK/MWh", "kind": "tax",
               "label": "Electricity tax (elafgift), net after refund",
               "source": "Skat: elafgift 0.8 øre/kWh in 2026-27; VAT-registered businesses are refunded all but "
                         "0.4 øre/kWh (PwC Afgiftsvejledning 2026)."},
    # ---- gas, DKK per MWh of gas (upper heating value) ----------------------------------------
    "gas_supplier": {"value": 25.0, "unit": "DKK/MWh", "kind": "assumption",
                     "label": "Gas supplier's margin and Energinet transmission",
                     "source": "Assumption. Replace with the customer's gas contract."},
    "gas_distribution": {"value": _per_mwh(0.134), "unit": "DKK/MWh", "kind": "tariff",
                         "label": "Evida distribution tariff (volume)",
                         "source": "Evida tarifblad 1 Jan 2025, hourly-read business customers: 0.134 kr/Nm3 excl. VAT."},
    "gas_emergency": {"value": _per_mwh(0.03137), "unit": "DKK/MWh", "kind": "tariff",
                      "label": "Emergency supply tariff (nødforsyning)",
                      "source": "Evida, non-protected customers, from 1 Oct 2026: 0.03137 kr/m3 excl. VAT."},
    "gas_energy_tax": {"value": _per_mwh(1.383), "unit": "DKK/MWh", "kind": "tax",
                       "label": "Energy tax on gas (energiafgift)",
                       "source": "Skat / Evida 2026: 1.383 kr/Nm3. Process use: fully refunded for non-quota "
                                 "companies. Space heating: no refund."},
    "gas_co2_tax": {"value": _per_mwh(1.942), "unit": "DKK/MWh", "kind": "tax",
                    "label": "CO₂ tax on gas (CO₂-afgift)",
                    "source": "Skat / Evida 2026: 1.942 kr/Nm3. Process use: part refunded (42.67% in 2026, 32% in "
                              "2027, nothing from 2030). Space heating: no refund."},
    "gas_nox_tax": {"value": _per_mwh(0.010), "unit": "DKK/MWh", "kind": "tax",
                    "label": "NOx tax", "source": "Evida 2026: 0.010 kr/Nm3 (natural gas, not for engines)."},
    # ---- gas, fixed per year ------------------------------------------------------------------
    "gas_fixed_base": {"value": 766.71, "unit": "DKK/yr", "kind": "tariff", "label": "Evida base charge",
                       "source": "Evida tarifblad 1 Jan 2025: grundpris, hourly-read business customers."},
    "gas_fixed_meter": {"value": 9157.20, "unit": "DKK/yr", "kind": "tariff", "label": "Evida meter charge (G400–G650)",
                        "source": "Evida tarifblad 1 Jan 2025: meter G400-G650 (meter size assumed)."},
    "gas_capacity": {"value": 118.85, "unit": "DKK per Nm3/h per yr", "kind": "tariff",
                     "label": "Evida capacity charge",
                     "source": "Evida tarifblad 1 Jan 2025: 118.85 kr per Nm3/h of booked capacity; capacity taken "
                               "as the boiler's full-load gas flow."},
}

USES = {"process": "Process heat (industrial process; tax refunds apply)",
        "space": "Space heating and hot water (no gas-tax refunds)"}


def co2_refund_share(year: int) -> float:
    y = min(max(int(year), min(CO2_PROCESS_REFUND)), max(CO2_PROCESS_REFUND))
    return CO2_PROCESS_REFUND[y]


def _line(key: str, value: float, qty: float, *, label: Optional[str] = None, source: Optional[str] = None,
          kind: Optional[str] = None, note: str = "") -> Dict[str, Any]:
    r = RATES.get(key, {})
    return {"key": key, "label": label or r.get("label", key), "per_mwh": value, "annual": value * qty,
            "kind": kind or r.get("kind", ""), "source": source or r.get("source", ""), "note": note}


def build_bill(*, heat_mwh: float, cop: float, boiler_efficiency: float, thermal_capacity_kw: float,
               spot_price: float, gas_price: float, year: int = TAX_YEAR, use: str = "process",
               rates: Optional[Dict[str, float]] = None, ets2_price_per_t: float = 0.0, ets2_start_year: int = 2028,
               emission_factor_t_per_mwh: float = 0.1997, share_tier1: float = 0.90, share_tier2: float = 0.50,
               customer_hp_opex: float = 0.0, fixed_electricity_charges: float = 0.0,
               avoidable_nonfuel_costs: float = 0.0, dso_note: str = "", spot_note: str = "",
               gas_note: str = "") -> Dict[str, Any]:
    """Line-by-line annual cost of heat with the gas boiler and with the heat pump."""
    if use not in USES:
        raise ValueError("use must be 'process' or 'space'")
    if cop <= 0 or boiler_efficiency <= 0:
        raise ValueError("COP and boiler efficiency must be positive")
    r = {k: v["value"] for k, v in RATES.items()}
    for k, v in (rates or {}).items():
        if k in r and v is not None:
            r[k] = float(v)
    fuel_mwh = heat_mwh / boiler_efficiency
    el_mwh = heat_mwh / cop
    peak_nm3_h = thermal_capacity_kw / boiler_efficiency / NM3_KWH

    # ---- heat pump: electricity ----
    el = [
        _line("el_spot", spot_price, el_mwh, label="Electricity, day-ahead market price", kind="market",
              source="Energinet / Energi Data Service" + (f" — {spot_note}" if spot_note else "")),
        _line("el_supplier", r["el_supplier"], el_mwh),
        _line("el_energinet_net", r["el_energinet_net"], el_mwh),
        _line("el_energinet_system", r["el_energinet_system"], el_mwh),
        _line("el_dso", r["el_dso"], el_mwh, note=dso_note,
              kind="tariff" if dso_note else "assumption"),
        _line("el_tax", r["el_tax"], el_mwh),
    ]
    el_per_mwh = sum(x["per_mwh"] for x in el)
    hp_other = []
    if customer_hp_opex:
        hp_other.append({"key": "hp_opex", "label": "Heat-pump costs paid by the customer", "per_mwh": None,
                         "annual": customer_hp_opex, "kind": "model", "source": "Model input", "note": ""})
    if fixed_electricity_charges:
        hp_other.append({"key": "el_fixed", "label": "Fixed electricity charges (capacity etc.)", "per_mwh": None,
                         "annual": fixed_electricity_charges, "kind": "model", "source": "Model input", "note": ""})

    # ---- gas boiler ----
    refund_energy = 1.0 if use == "process" else 0.0
    refund_co2 = co2_refund_share(year) if use == "process" else 0.0
    ets2 = ets2_price_per_t * emission_factor_t_per_mwh if (ets2_price_per_t > 0 and year >= ets2_start_year) else 0.0
    gas = [
        _line("gas_commodity", gas_price, fuel_mwh, label="Gas, neutral market price", kind="market",
              source="Energinet / Energi Data Service" + (f" — {gas_note}" if gas_note else "")),
        _line("gas_supplier", r["gas_supplier"], fuel_mwh),
        _line("gas_distribution", r["gas_distribution"], fuel_mwh),
        _line("gas_emergency", r["gas_emergency"], fuel_mwh),
        _line("gas_energy_tax", r["gas_energy_tax"] * (1 - refund_energy), fuel_mwh,
              note=("refunded for process use" if refund_energy == 1 else "no refund for space heating")),
        _line("gas_co2_tax", r["gas_co2_tax"] * (1 - refund_co2), fuel_mwh,
              note=(f"{refund_co2:.2%} refunded for process use in {year}" if use == "process"
                    else "no refund for space heating")),
        _line("gas_nox_tax", r["gas_nox_tax"], fuel_mwh),
    ]
    if ets2:
        gas.append(_line("gas_ets2", ets2, fuel_mwh, label="EU ETS2 carbon price", kind="tax",
                         source=f"Model input: {ets2_price_per_t:,.0f} DKK/t × {emission_factor_t_per_mwh:.4f} t/MWh"))
    fixed_annual = r["gas_fixed_base"] + r["gas_fixed_meter"] + r["gas_capacity"] * peak_nm3_h
    gas_fixed = [{"key": "gas_fixed", "label": "Evida fixed charges (base, meter, capacity)", "per_mwh": fixed_annual / fuel_mwh if fuel_mwh else None,
                  "annual": fixed_annual, "kind": "tariff",
                  "source": "Evida tarifblad 1 Jan 2025; capacity " + f"{peak_nm3_h:,.0f} Nm3/h × {r['gas_capacity']:.2f} kr", "note": ""}]
    gas_per_mwh_var = sum(x["per_mwh"] for x in gas)
    gas_annual = sum(x["annual"] for x in gas) + fixed_annual
    gas_per_mwh_all = gas_annual / fuel_mwh if fuel_mwh else 0.0
    avoid = []
    if avoidable_nonfuel_costs:
        avoid.append({"key": "avoidable", "label": "Boiler costs avoided (maintenance etc.)", "per_mwh": None,
                      "annual": avoidable_nonfuel_costs, "kind": "model", "source": "Model input", "note": ""})

    hp_annual = el_per_mwh * el_mwh + sum(x["annual"] for x in hp_other)
    base_annual = gas_annual + avoidable_nonfuel_costs
    saving = base_annual - hp_annual
    carbon_part = (r["gas_co2_tax"] * (1 - refund_co2)) + ets2

    def split(share: float) -> Dict[str, float]:
        fee = share * saving if saving > 0 else 0.0
        return {"share": share, "provider_fee": fee, "customer_keeps": saving - fee}

    warnings: List[str] = []
    if use == "space":
        warnings.append("Space heating: electricity-tax rules after 2027 are not settled in the sources used here; "
                        "check before relying on years from 2028.")
    if not dso_note:
        warnings.append("Local grid tariff is an assumption: choose the customer's grid company and tariff.")
    return {
        "year": year, "use": use, "use_label": USES[use],
        "energy": {"heat_mwh": heat_mwh, "fuel_mwh": fuel_mwh, "electricity_mwh": el_mwh, "cop": cop,
                   "boiler_efficiency": boiler_efficiency, "peak_nm3_h": peak_nm3_h},
        "electricity": {"items": el, "other": hp_other, "per_mwh": el_per_mwh, "annual": hp_annual,
                        "per_mwh_heat": hp_annual / heat_mwh if heat_mwh else None},
        "gas": {"items": gas, "fixed": gas_fixed, "other": avoid, "per_mwh_variable": gas_per_mwh_var,
                "per_mwh": gas_per_mwh_all, "annual": base_annual,
                "per_mwh_heat": base_annual / heat_mwh if heat_mwh else None,
                "carbon_per_mwh": carbon_part, "non_carbon_per_mwh": gas_per_mwh_all - carbon_part},
        "saving": saving, "saving_pct": saving / base_annual if base_annual else None,
        "tier1": split(share_tier1), "tier2": split(share_tier2),
        "vat": "All amounts excl. VAT (recoverable for a VAT-registered business).",
        "warnings": warnings,
    }
