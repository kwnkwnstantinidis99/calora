"""Web glue for market prices, the customer bill, flexibility and market-based
Monte Carlo ranges. Formulas live in ``bill.py`` and ``flexibility.py``;
the project's inputs come from the same ``build_inputs`` as every other run.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from heatpump_model.energy import compute_energy
from heatpump_model.fuel_price import gas_price as model_gas_price

from . import bill as bl
from . import model_service as ms
from .flexibility import flexibility_table
from .market import AREAS, CODE_RE, GLN_RE, MarketDataError, MarketStore, TariffStore, mean

PERIODS = {"30d": "last 30 days", "12m": "last 12 months", "3y": "last 3 years", "5y": "last 5 years",
           "model": "backed out of the model's own all-in price", "custom": "entered by hand"}


def _check_area(area: str) -> str:
    if area not in AREAS:
        raise ms.ValidationError({"area": "DK1 or DK2"})
    return area


def _dso(market: MarketStore, tariffs: TariffStore, area: str, gln: Optional[str], code: Optional[str]):
    """(hourly tariff list aligned with the last year of market hours, average, note) or Nones."""
    if not gln or not code:
        return None, None, ""
    if not GLN_RE.match(gln) or not CODE_RE.match(code):
        raise ms.ValidationError({"dso": "Unknown grid company or tariff."})
    hours = [t for t, _ in market.last_year_hours(area)]
    if len(hours) < 24 * 300:  # no market data: use the last 365 days of the calendar
        end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        hours = [end - timedelta(hours=i) for i in range(365 * 24, 0, -1)]
    try:
        prof = tariffs.tariff_profile(gln, code, hours)
    except ValueError as e:
        raise ms.ValidationError({"dso": str(e)})
    vals = [v for v in prof if v is not None]
    if len(vals) < 0.8 * len(hours):
        raise ms.ValidationError({"dso": "This tariff does not cover most of the last 12 months; pick another."})
    owner = next((o["name"] for o in tariffs.grid_owners() if o["gln"] == gln), gln)
    return prof, mean(vals), f"{owner}, tariff {code}: average over the last 12 months for a flat load"


def customer_bill(market: MarketStore, tariffs: TariffStore, *, overrides: Dict[str, Any], area: str = "DK2",
                  period: str = "12m", use: str = "process", year: int = bl.TAX_YEAR,
                  rates: Optional[Dict[str, float]] = None, spot_price: Optional[float] = None,
                  gas_price: Optional[float] = None, gln: Optional[str] = None,
                  code: Optional[str] = None) -> Dict[str, Any]:
    _check_area(area)
    if period not in PERIODS:
        raise ms.ValidationError({"period": "unknown period"})
    if use not in bl.USES:
        raise ms.ValidationError({"use": "process or space"})
    if not 2025 <= int(year) <= 2040:
        raise ms.ValidationError({"year": "2025-2040"})
    bad = [k for k in (rates or {}) if k not in bl.RATES]
    if bad:
        raise ms.ValidationError({"rates": "unknown: " + ", ".join(bad)})
    inputs = ms.build_inputs(overrides)
    en = compute_energy(inputs)
    r = {k: v["value"] for k, v in bl.RATES.items()}
    r.update({k: float(v) for k, v in (rates or {}).items() if v is not None})

    _, dso_avg, dso_note = _dso(market, tariffs, area, gln, code)
    if dso_avg is not None:
        r["el_dso"] = dso_avg
    warnings: List[str] = []

    # ---- the two market prices ----
    avail = market.available(area)
    avg = market.averages(area) if avail else {}
    used_period = period
    if period == "custom":
        if spot_price is None or gas_price is None:
            raise ms.ValidationError({"prices": "enter both prices"})
        spot, gas = float(spot_price), float(gas_price)
    elif period != "model" and avail and avg.get(period, {}).get("electricity") is not None \
            and avg.get(period, {}).get("gas") is not None:
        spot, gas = avg[period]["electricity"], avg[period]["gas"]
    else:
        if period != "model":
            warnings.append(f"No market data for the {PERIODS[period]} yet: prices backed out of the model's own "
                            "all-in prices instead. Use “Fetch prices” to load Energinet's data.")
        used_period = "model"
        fuel_mwh = en.baseline_fuel_consumption_mwh
        peak = inputs.require("thermal_capacity_kw") / inputs.require("baseline_heating_efficiency") / bl.NM3_KWH
        fixed_per = (r["gas_fixed_base"] + r["gas_fixed_meter"] + r["gas_capacity"] * peak) / fuel_mwh if fuel_mwh else 0
        spot = inputs.require("electricity_price") - sum(r[k] for k in ("el_supplier", "el_energinet_net",
                                                                         "el_energinet_system", "el_dso", "el_tax"))
        gas = (inputs.require("baseline_fuel_price") - inputs.require("co2_tax_net_2025")
               - sum(r[k] for k in ("gas_supplier", "gas_distribution", "gas_emergency", "gas_nox_tax")) - fixed_per
               - (0.0 if use == "process" else r["gas_energy_tax"]))

    note = PERIODS[used_period] + (f", {area}" if used_period not in ("model", "custom") else "")
    res = bl.build_bill(
        heat_mwh=en.useful_heat_mwh, cop=en.system_cop, boiler_efficiency=en.baseline_heating_efficiency,
        thermal_capacity_kw=inputs.require("thermal_capacity_kw"), spot_price=spot, gas_price=gas, year=int(year),
        use=use, rates=r, ets2_price_per_t=float(inputs.value("ets2_carbon_price") or 0.0),
        ets2_start_year=int(inputs.value("ets2_start_year") or 2028),
        emission_factor_t_per_mwh=float(inputs.value("baseline_fuel_emission_factor") or 0.1997),
        share_tier1=inputs.require("savings_share_tier1"), share_tier2=inputs.require("savings_share_tier2"),
        customer_hp_opex=float(inputs.value("customer_paid_heat_pump_opex") or 0.0),
        fixed_electricity_charges=float(inputs.value("additional_customer_fixed_electricity_charges") or 0.0),
        avoidable_nonfuel_costs=float(inputs.value("genuinely_avoidable_baseline_nonfuel_costs") or 0.0),
        dso_note=dso_note, spot_note=note, gas_note=note)
    res["warnings"] = warnings + res["warnings"]

    # ---- next to the model's own prices ----
    g_model = model_gas_price(inputs, 1, int(year))
    t25 = float(inputs.require("co2_tax_net_2025"))
    res["model"] = {
        "electricity_price": inputs.require("electricity_price"),
        "gas_total": g_model.total, "gas_carbon": g_model.carbon, "gas_non_carbon": g_model.commodity,
        "baseline_fuel_price": inputs.require("baseline_fuel_price"), "co2_tax_net_2025": t25,
        "note": f"The model's prices for {year}: electricity as entered (escalation starts in the first operating "
                "year); gas = the model's commodity part + its CO₂-tax path for that year.",
    }
    res["apply"] = {"electricity_price": round(res["electricity"]["per_mwh"], 0),
                    "baseline_fuel_price": round(res["gas"]["non_carbon_per_mwh"] + t25, 0)}
    res["apply_note"] = ("Writes the build-up into the model's two all-in prices. Gas: everything except the CO₂ "
                         "tax and ETS2, plus the model's 2025 CO₂-tax component, because the model adds its own "
                         "CO₂-tax path year by year.")
    if use == "space":
        res["warnings"].append("The model's CO₂-tax path assumes process use (rebate phasing out to 2030). For "
                               "space heating the full tax applies from the start: the model will understate the "
                               "gas bill until 2030.")
    if abs(res["model"]["gas_carbon"] - res["gas"]["carbon_per_mwh"]) > 5 and use == "process":
        res["warnings"].append(
            f"CO₂ tax in {year}: the model uses {res['model']['gas_carbon']:.0f} DKK/MWh, the 2026 rates give "
            f"{res['gas']['carbon_per_mwh']:.0f}. The model's 2025 starting value (co2_tax_net_2025) may need a look.")
    res.update({"area": area, "period": used_period, "period_label": PERIODS[used_period],
                "market_available": avail, "fetched_at": market.fetched_at(area) if avail else None,
                "rates": {k: {**v, "value": r[k]} for k, v in bl.RATES.items()},
                "dso": {"gln": gln, "code": code, "average": dso_avg} if dso_avg is not None else None,
                "model_version": ms.model_version()})
    return res


def flexibility(market: MarketStore, tariffs: TariffStore, *, overrides: Dict[str, Any], area: str = "DK2",
                storage_hours: Sequence[float] = (0, 2, 4, 8, 12, 24), gln: Optional[str] = None,
                code: Optional[str] = None) -> Dict[str, Any]:
    _check_area(area)
    if not market.available(area):
        raise ms.ValidationError({"market": "No market data yet. Fetch prices first."})
    hs = [float(x) for x in storage_hours]
    if not hs or len(hs) > 8 or any(not 0 <= x <= 72 for x in hs):
        raise ms.ValidationError({"storage_hours": "up to 8 values between 0 and 72"})
    inputs = ms.build_inputs(overrides)
    en = compute_energy(inputs)
    hours = market.last_year_hours(area)
    prices = [v for _, v in hours]
    prof, dso_avg, dso_note = _dso(market, tariffs, area, gln, code)
    with_tariff = prof is not None
    if with_tariff:
        prices = [p + (t if t is not None else dso_avg) for p, t in zip(prices, prof)]
    try:
        t = flexibility_table(prices, heat_mwh=en.useful_heat_mwh, capacity_kw=inputs.require("thermal_capacity_kw"),
                              cop=en.system_cop, storage_hours=hs)
    except ValueError as e:
        raise ms.ValidationError({"flexibility": str(e)})
    s1, s2 = inputs.require("savings_share_tier1"), inputs.require("savings_share_tier2")
    for row in t["rows"]:
        row["provider_tier1"] = row["saving"] * s1
        row["customer_tier1"] = row["saving"] * (1 - s1)
        row["customer_tier2"] = row["saving"] * (1 - s2)
    t.update({"area": area, "from": hours[0][0].isoformat() if hours else None,
              "to": hours[-1][0].isoformat() if hours else None, "with_tariff": with_tariff, "dso_note": dso_note,
              "share_tier1": s1, "share_tier2": s2, "cop": en.system_cop,
              "assumptions": [
                  "Flat heat demand: the year's useful heat spread evenly over all hours.",
                  "The heat pump can run up to its thermal capacity in any hour; COP the same in every hour.",
                  "Hot-water store without heat losses; tank volume for a 30 K temperature span.",
                  "Perfect foresight over the year's day-ahead prices (an upper bound).",
                  "Prices: day-ahead market price" + (" + the grid company's time-of-use tariff." if with_tariff
                                                      else " only (flat tariffs and taxes do not change with timing)."),
                  "No cost of the store or of control equipment is deducted: this is the value to set against them.",
              ]})
    return t


def mc_ranges(market: MarketStore, *, overrides: Dict[str, Any], area: str = "DK2", window: int = 5) -> Dict[str, Any]:
    """Low/high (P5/P95) for the Monte Carlo price variables from the spread of
    12-month average market prices, centred on today's model values."""
    _check_area(area)
    if window not in (3, 5):
        raise ms.ValidationError({"window": "3 or 5 years"})
    if not market.available(area):
        raise ms.ValidationError({"market": "No market data yet. Fetch prices first."})
    stats = market.mc_ranges(area, (window,))[str(window)]
    inputs = ms.build_inputs(overrides)
    out: Dict[str, Any] = {"area": area, "window": window, "correlation_monthly": stats.get("correlation_monthly"),
                           "months": stats.get("months"), "variables": {}}
    for key, input_id, name in (("electricity_price", "electricity_price", "electricity"),
                                ("gas_price", "baseline_fuel_price", "gas")):
        s = stats.get(name)
        if not s:
            continue
        cur = inputs.require(input_id)
        out["variables"][key] = {
            "low": max(0.0, cur + s["delta_low"]), "high": cur + s["delta_high"], "current": cur,
            "delta_low": s["delta_low"], "delta_high": s["delta_high"], "p5": s["p5"], "p95": s["p95"],
            "mean": s["mean"], "from": s["from"], "to": s["to"],
            "source": f"market P5–P95, {area} {s['from']}–{s['to']}",
        }
    return out
