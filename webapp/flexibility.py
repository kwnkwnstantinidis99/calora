"""Value of flexibility: run the heat pump in the cheap hours and cover the
expensive ones from a hot-water store.

Set-up (deliberately simple, every assumption stated on the page):
  * heat demand is flat: the year's useful heat spread evenly over 8,760 h;
  * the heat pump can produce up to its thermal capacity in any hour;
  * a store holds up to ``storage_hours`` x the average hourly demand;
    no heat losses from the store, COP the same in every hour;
  * the plan knows the day-ahead prices of the whole year (perfect
    foresight) -- an upper bound; with a store of up to a day, planning on
    the published day-ahead prices gets close to it.

The cheapest schedule is found by dynamic programming on the store level,
in steps of a quarter of an hour's demand. Only the hourly price moves the
result: flat tariffs and taxes cost the same whenever the power is used.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

STEPS_PER_HOUR = 4                # store level resolution: 1/4 of an hour's demand
WATER_KWH_PER_M3_30K = 34.9       # 1 m3 of water over a 30 K temperature span (4.186 MJ/m3K x 30 K)


def cheapest_cost(prices: Sequence[float], demand_mw: float, capacity_mw: float, storage_hours: float,
                  cop: float) -> float:
    """Minimum electricity cost (DKK) to meet a flat heat demand over the hours given."""
    p = np.asarray(prices, dtype=float)
    if demand_mw <= 0 or len(p) == 0:
        return 0.0
    if storage_hours <= 0 or capacity_mw <= demand_mw * (1 + 1e-9):
        return float(p.sum() * demand_mw / cop)
    unit = demand_mw / STEPS_PER_HOUR                       # MWh of heat per level step
    n_levels = int(round(storage_hours * STEPS_PER_HOUR))   # store size in steps
    k_max = int(math.floor(capacity_mw / unit + 1e-9))      # production steps per hour
    use = STEPS_PER_HOUR                                    # demand per hour in steps
    inf = float("inf")
    v = np.full(n_levels + 1, inf)
    v[0] = 0.0                                              # start with an empty store
    idx = np.arange(n_levels + 1)
    for price in p:
        cost_per_step = price * unit / cop
        new = np.full(n_levels + 1, inf)
        for k in range(k_max + 1):
            src = idx - k + use                             # level before this hour
            ok = (src >= 0) & (src <= n_levels)
            cand = np.full(n_levels + 1, inf)
            cand[ok] = v[src[ok]] + k * cost_per_step
            np.minimum(new, cand, out=new)
        v = new
    return float(v.min())


def flexibility_table(prices: Sequence[float], *, heat_mwh: float, capacity_kw: float, cop: float,
                      storage_hours: Sequence[float] = (0, 2, 4, 8, 12, 24),
                      hours_in_year: Optional[int] = None) -> Dict[str, Any]:
    p = [x for x in prices if x is not None and math.isfinite(x)]
    n = len(p)
    if n < 24 * 300:
        raise ValueError("Need at least 300 days of hourly prices.")
    hours = hours_in_year or n
    demand = heat_mwh / 8760.0                              # MW, flat
    cap = capacity_kw / 1000.0
    if cap < demand:
        raise ValueError("The heat pump is smaller than the average demand.")
    scale = 8760.0 / n                                      # report per year
    flat = cheapest_cost(p, demand, cap, 0, cop) * scale
    el_mwh = heat_mwh / cop
    rows: List[Dict[str, Any]] = []
    for s in sorted(set(float(x) for x in storage_hours if 0 <= x <= 72)):
        c = cheapest_cost(p, demand, cap, s, cop) * scale
        store_mwh = s * demand
        rows.append({"storage_hours": s, "storage_mwh": store_mwh,
                     "tank_m3": store_mwh * 1000.0 / WATER_KWH_PER_M3_30K,
                     "cost": c, "saving": flat - c, "saving_pct": (flat - c) / flat if flat else None,
                     "avg_price_paid": c / el_mwh if el_mwh else None})
    return {"rows": rows, "flat_cost": flat, "avg_price_flat": flat / el_mwh if el_mwh else None,
            "demand_mw": demand, "capacity_mw": cap, "headroom": cap / demand if demand else None,
            "hours": hours, "electricity_mwh": el_mwh}
