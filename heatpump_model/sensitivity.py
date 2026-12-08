"""Sensitivity analysis: rerun the same calculation engine with changed
inputs and compare the headline outputs. No separate sensitivity math —
this module never duplicates the engine's formulas, it only varies inputs
and calls `engine.run_projection` again.

Headline outputs tracked (per the brief):
    customer_net_annual_savings   (period-1 customer_net_saving)
    provider_annual_revenue      (period-1 provider_service_revenue)
    project_npv                   (post-grant project NPV)
    min_dscr
    min_cash_balance
    funding_gap

Ranges are never invented here. `one_variable_sensitivity` and
`two_variable_sensitivity` take explicit `values` lists supplied by the
caller. `default_range_from_input` is a convenience that only works if the
Input itself already carries explicit low/high sensitivity values (part of
the input schema) — if it doesn't, it raises rather than guessing a range.

Monte Carlo extension point: not implemented in this scaffold (no
electricity-price distribution has been supplied yet). When one is
available, add it here as another function with the same shape as
`one_variable_sensitivity` — draw N samples from an explicitly supplied
distribution (e.g. `scipy.stats` or `random`), call `run_projection` once
per sample, and collect the headline outputs into a DataFrame. Do not
invent distribution parameters (mean/stdev, or low/most-likely/high) —
those must come from the user, exactly like the one-variable ranges below.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

from .engine import run_projection
from .schema import Input, InputSet


@dataclass(frozen=True)
class HeadlineOutputs:
    customer_net_annual_savings: Optional[float]
    provider_annual_revenue: Optional[float]
    project_npv: Optional[float]
    min_dscr: Optional[float]
    min_cash_balance: Optional[float]
    funding_gap: Optional[float]
    errors: str


def extract_headline_outputs(result) -> HeadlineOutputs:
    if result.errors or not result.periods:
        return HeadlineOutputs(None, None, None, None, None,
                                (result.funding.funding_gap if result.funding else None),
                                "; ".join(result.errors))

    period_1 = next((p for p in result.periods if p.period == 1), None)
    return HeadlineOutputs(
        customer_net_annual_savings=(period_1.customer_net_saving if period_1 else None),
        provider_annual_revenue=(period_1.provider_service_revenue if period_1 else None),
        project_npv=result.project_npv_post_grant,
        min_dscr=result.min_dscr,
        min_cash_balance=result.min_cash_balance,
        funding_gap=(result.funding.funding_gap if result.funding else None),
        errors="",
    )


def default_range_from_input(inp: Input, steps: int = 5) -> List[float]:
    """Only usable when the Input already carries explicit low/high values
    (part of the schema — see schema.Input). Raises otherwise, rather than
    inventing a range."""
    if inp.low is None or inp.high is None:
        raise ValueError(
            f"Input '{inp.id}' has no low/high sensitivity range set — supply "
            f"'values' explicitly to one_variable_sensitivity instead of relying "
            f"on a default range."
        )
    if steps < 2:
        raise ValueError("steps must be >= 2")
    step_size = (inp.high - inp.low) / (steps - 1)
    return [inp.low + i * step_size for i in range(steps)]


def one_variable_sensitivity(base_inputs: InputSet, input_id: str, values: Sequence[Any]) -> pd.DataFrame:
    rows: List[Dict[str, Any]] = []
    for v in values:
        varied = base_inputs.with_overrides({input_id: v})
        result = run_projection(varied)
        outputs = extract_headline_outputs(result)
        row = {"input_id": input_id, "value": v}
        row.update(outputs.__dict__)
        rows.append(row)
    return pd.DataFrame(rows)


def two_variable_sensitivity(
    base_inputs: InputSet,
    input_id_a: str, values_a: Sequence[Any],
    input_id_b: str, values_b: Sequence[Any],
) -> pd.DataFrame:
    """Grid sensitivity — built for electricity-price vs fuel-price, but works
    for any pair of input ids."""
    rows: List[Dict[str, Any]] = []
    for va in values_a:
        for vb in values_b:
            varied = base_inputs.with_overrides({input_id_a: va, input_id_b: vb})
            result = run_projection(varied)
            outputs = extract_headline_outputs(result)
            row = {input_id_a: va, input_id_b: vb}
            row.update(outputs.__dict__)
            rows.append(row)
    return pd.DataFrame(rows)


def grant_vs_no_grant(base_inputs: InputSet) -> pd.DataFrame:
    """Compares the current ('assumed') grant scenario against a no-grant
    case, without altering any other input."""
    scenarios = {
        "no_grant": base_inputs.with_overrides({"grant_expected": 0}),
        "assumed_grant": base_inputs.with_overrides({"grant_expected": 1}),
    }
    rows: List[Dict[str, Any]] = []
    for name, inputs in scenarios.items():
        result = run_projection(inputs)
        outputs = extract_headline_outputs(result)
        row = {"scenario": name}
        row.update(outputs.__dict__)
        rows.append(row)
    return pd.DataFrame(rows)
