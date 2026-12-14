"""Monte Carlo analysis: rerun the engine many times with inputs drawn from
explicit probability distributions and report the distribution of outcomes.

Like ``sensitivity.py`` this module has NO formulas of its own. Every run is
a full ``run_projection`` call; if an engine formula changes, the Monte
Carlo picks it up automatically.

Ranges are never invented. Each variable is switched on only when a range
(low/high, plus a most-likely value for the triangular one) is supplied —
either explicitly by the caller or from the Input's own low/high fields.
``default_specs`` builds the starting list from the InputSet and leaves a
variable OFF when its Input carries no range.

Variables (from the spec in the Obsidian note "monte_carlo.py"):

    key                 distribution            model input(s) it moves
    electricity_price   normal                  electricity_price
    gas_price           normal                  baseline_fuel_price (2025 all-in level;
                                                the engine adds the CO2-tax / ETS2 path)
    capex               triangular              capex_equipment + capex_installation_integration,
                                                today's split kept; grant_eligible_cost follows
                                                when it currently equals the whole CAPEX
    cop                 normal, clipped >= 1.5  system_cop
    useful_heat         uniform                 equivalent_full_load_hours (useful heat =
                                                capacity x full-load hours, so the plant and its
                                                CAPEX stay the same size)
    grant               uniform                 grant_rate (grant_expected follows rate > 0)
    opex                triangular              opex_uncertainty_factor (x provider O&M)   [2026-12-14]
    interest_rate       normal                  loan_interest_rate (nominal)               [2026-12-14]
    inflation           uniform                 inflation_rate                             [2026-12-14]

    Every other input (tariffs, escalations, contract terms, tax) is held at
    its value: the Monte Carlo only moves the variables above.

    The spec's seventh variable, "energy_sale_price", has no counterpart in a
    shared-savings model: The provider's revenue is a share of the customer's
    saving, which the engine derives from the gas and electricity prices that
    are already sampled. Sampling it separately would double count, so it is
    not implemented (see SPEC_NOT_IMPLEMENTED).

Normal distributions read low/high as the 5th and 95th percentiles around the
current value (sd = (high - low) / (2 x 1.645)); prices are floored at zero.
Variables are sampled independently, except that electricity and gas can be
drawn as a correlated pair (``price_correlation``, e.g. from market data:
in Denmark gas often sets the power price). Default 0.6 (changed 2026-12-14
from 0 = independent): gas-fired plants set the Danish/German marginal power
price in many hours, so the two move together; 0 draws them independently.

Loan: when ``size_loan_to_gap`` is on (the website default) the loan is
re-sized in every run so grant + loan + equity cover the funding
requirement. The closed form below gives the same loan as
``funding_gap.close_gap_with_loan`` (financing fees are the only budget line
that depends on the loan) without its iterations.
"""
from __future__ import annotations

import hashlib
import json
import math
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .engine import real_discount_rate, run_projection
from .investment import compute_grant, compute_investment_budget
from .schema import InputSet

Z95 = 1.6448536269514722          # 95th percentile of the standard normal
COP_FLOOR = 1.5
DISTRIBUTIONS = ("normal", "normal_clipped", "triangular", "uniform")

SPEC_NOT_IMPLEMENTED = {
    "energy_sale_price": "No such input in a shared-savings model: The provider's revenue is a share of the "
                         "customer's saving, already driven by the sampled gas and electricity prices.",
}


@dataclass(frozen=True)
class VariableSpec:
    key: str
    label: str
    distribution: str          # one of DISTRIBUTIONS
    low: Optional[float]
    high: Optional[float]
    mode: Optional[float] = None   # most likely value (triangular); centre for normal
    enabled: bool = True
    unit: str = ""
    source: str = ""           # where the range came from

    def is_usable(self) -> bool:
        return self.enabled and self.low is not None and self.high is not None and self.high > self.low


VARIABLES: Dict[str, Dict[str, str]] = {
    "electricity_price": {"label": "Electricity price", "distribution": "normal", "unit": "DKK/MWh"},
    "gas_price": {"label": "Gas price (2025 all-in level)", "distribution": "normal", "unit": "DKK/MWh"},
    "capex": {"label": "Core CAPEX (equipment + installation)", "distribution": "triangular", "unit": "DKK"},
    "cop": {"label": "Heat pump COP", "distribution": "normal_clipped", "unit": "x"},
    "useful_heat": {"label": "Useful heat (full-load hours)", "distribution": "uniform", "unit": "h/yr"},
    "grant": {"label": "Grant rate", "distribution": "uniform", "unit": "share"},
    "opex": {"label": "O&M cost multiplier", "distribution": "triangular", "unit": "x"},
    "interest_rate": {"label": "Loan interest rate (nominal)", "distribution": "normal", "unit": "share"},
    "inflation": {"label": "Inflation", "distribution": "uniform", "unit": "share"},
}

DEFAULT_PRICE_CORRELATION = 0.6

# Model input behind each single-input variable (capex has two).
INPUT_FOR = {"electricity_price": "electricity_price", "gas_price": "baseline_fuel_price",
             "cop": "system_cop", "useful_heat": "equivalent_full_load_hours", "grant": "grant_rate",
             "opex": "opex_uncertainty_factor", "interest_rate": "loan_interest_rate",
             "inflation": "inflation_rate"}


# ---------------------------------------------------------------------------
# Current values and default specs
# ---------------------------------------------------------------------------
def current_value(inputs: InputSet, key: str) -> float:
    if key == "electricity_price":
        return float(inputs.require("electricity_price"))
    if key == "gas_price":
        return float(inputs.require("baseline_fuel_price"))
    if key == "capex":
        return float(inputs.require("capex_equipment") + inputs.require("capex_installation_integration"))
    if key == "cop":
        return float(inputs.require("system_cop"))
    if key == "useful_heat":
        return float(inputs.require("equivalent_full_load_hours"))
    if key == "grant":
        return float(inputs.require("grant_rate")) if inputs.value("grant_expected") else 0.0
    if key in ("opex", "inflation"):
        input_id = INPUT_FOR[key]
        default = 1.0 if key == "opex" else 0.0
        if input_id not in inputs or inputs.value(input_id) is None:
            return default
        return float(inputs.value(input_id))
    if key == "interest_rate":
        return float(inputs.require("loan_interest_rate"))
    raise KeyError(key)


def _input_range(inputs: InputSet, input_id: str):
    item = inputs._inputs.get(input_id) if hasattr(inputs, "_inputs") else None
    if item is None or item.low is None or item.high is None:
        return None, None
    return float(item.low), float(item.high)


def default_specs(inputs: InputSet) -> List[VariableSpec]:
    """One spec per variable, ranges taken only from the Inputs' own low/high.
    A variable whose Input has no range is returned switched off."""
    out = []
    for key, meta in VARIABLES.items():
        low = high = None
        source = ""
        if key == "capex":
            lo1, hi1 = _input_range(inputs, "capex_equipment")
            lo2, hi2 = _input_range(inputs, "capex_installation_integration")
            if None not in (lo1, hi1, lo2, hi2):
                low, high, source = lo1 + lo2, hi1 + hi2, "capex_equipment + capex_installation_integration low/high"
        else:
            input_id = INPUT_FOR[key]
            low, high = _input_range(inputs, input_id)
            if low is not None:
                source = f"{input_id} low/high"
        mode = current_value(inputs, key)
        if low is not None and not (low <= mode <= high):
            # the Input's range was set for its default value; once the value is
            # overridden outside it (e.g. the small case's CAPEX) it does not apply
            fmt = (lambda x: f"{x:,.0f}" if abs(x) >= 1000 else f"{x:g}")
            source = f"input range {fmt(low)} to {fmt(high)} does not contain today's value"
            low = high = None
        out.append(VariableSpec(key=key, label=meta["label"], distribution=meta["distribution"],
                                low=low, high=high, mode=mode, enabled=low is not None,
                                unit=meta["unit"], source=source or "no range supplied"))
    return out


# ---------------------------------------------------------------------------
# Samplers
# ---------------------------------------------------------------------------
def sample(spec: VariableSpec, n: int, rng: np.random.Generator, centre: float) -> np.ndarray:
    """Draw n values. Normal: low/high are the 5th/95th percentiles around
    ``spec.mode`` (or ``centre``). Triangular: low / mode / high. Uniform: low..high."""
    lo, hi = float(spec.low), float(spec.high)
    if not hi > lo:
        raise ValueError(f"{spec.key}: high must be above low")
    if spec.distribution in ("normal", "normal_clipped"):
        mu = float(spec.mode if spec.mode is not None else centre)
        sd = (hi - lo) / (2.0 * Z95)
        x = rng.normal(mu, sd, n)
        floor = COP_FLOOR if spec.distribution == "normal_clipped" else 0.0
        return np.maximum(x, floor)
    if spec.distribution == "triangular":
        mode = float(spec.mode if spec.mode is not None else centre)
        mode = min(max(mode, lo), hi)
        return rng.triangular(lo, mode, hi, n)
    if spec.distribution == "uniform":
        return rng.uniform(lo, hi, n)
    raise ValueError(f"unknown distribution {spec.distribution!r}")


def draw_samples(inputs: InputSet, specs: Sequence[VariableSpec], n_runs: int,
                 seed: Optional[int], price_correlation: float = 0.0) -> Dict[str, np.ndarray]:
    """Draw every usable variable. With ``price_correlation`` (rho) not 0 and
    both prices switched on, electricity and gas are drawn as a correlated
    pair of normals: z_gas = rho z_el + sqrt(1 - rho^2) z_independent.
    rho = 0 draws exactly as before (independent, same numbers for a seed)."""
    rng = np.random.default_rng(seed)
    out: Dict[str, np.ndarray] = {}
    usable = {s.key: s for s in specs if s.is_usable()}
    rho = float(price_correlation or 0.0)
    pair = rho != 0.0 and "electricity_price" in usable and "gas_price" in usable \
        and usable["electricity_price"].distribution == "normal" and usable["gas_price"].distribution == "normal"
    if pair and not -1.0 < rho < 1.0:
        raise ValueError("price_correlation must be between -1 and 1")
    z_first: Optional[np.ndarray] = None
    for spec in specs:                       # fixed order -> reproducible with a seed
        if not spec.is_usable():
            continue
        if pair and spec.key in ("electricity_price", "gas_price"):
            mu = float(spec.mode if spec.mode is not None else current_value(inputs, spec.key))
            sd = (float(spec.high) - float(spec.low)) / (2.0 * Z95)
            z = rng.standard_normal(n_runs)
            if z_first is None:
                z_first = z
            else:
                z = rho * z_first + math.sqrt(1.0 - rho * rho) * z
            out[spec.key] = np.maximum(mu + sd * z, 0.0)
        else:
            out[spec.key] = sample(spec, n_runs, rng, current_value(inputs, spec.key))
    return out


# ---------------------------------------------------------------------------
# Applying a draw and sizing the loan
# ---------------------------------------------------------------------------
def apply_draw(inputs: InputSet, draw: Dict[str, float]) -> InputSet:
    ov: Dict[str, Any] = {}
    if "electricity_price" in draw:
        ov["electricity_price"] = float(draw["electricity_price"])
    if "gas_price" in draw:
        ov["baseline_fuel_price"] = float(draw["gas_price"])
    if "cop" in draw:
        ov["system_cop"] = float(draw["cop"])
    if "useful_heat" in draw:
        ov["equivalent_full_load_hours"] = float(min(max(draw["useful_heat"], 0.0), 8760.0))
    if "opex" in draw and "opex_uncertainty_factor" in inputs:
        ov["opex_uncertainty_factor"] = float(max(draw["opex"], 0.0))
    if "interest_rate" in draw:
        ov["loan_interest_rate"] = float(max(draw["interest_rate"], 0.0))
    if "inflation" in draw and "inflation_rate" in inputs:
        ov["inflation_rate"] = float(draw["inflation"])
    if "grant" in draw:
        rate = float(min(max(draw["grant"], 0.0), 1.0))
        ov["grant_rate"] = rate
        ov["grant_expected"] = 1 if rate > 0 else 0
    if "capex" in draw:
        eq = inputs.require("capex_equipment"); inst = inputs.require("capex_installation_integration")
        one = inputs.require("capex_one_time_project_costs")
        core = eq + inst
        share = eq / core if core > 0 else 0.45
        new = max(0.0, float(draw["capex"]))
        ov["capex_equipment"] = new * share
        ov["capex_installation_integration"] = new * (1 - share)
        if abs(inputs.require("grant_eligible_cost") - (core + one)) < 1.0:
            ov["grant_eligible_cost"] = new + one
    return inputs.with_overrides(ov) if ov else inputs


def loan_to_close_gap(inputs: InputSet) -> float:
    """Loan so that grant + loan + equity = funding requirement. Financing
    fees (rate x loan) are the only budget line that depends on the loan, so
    loan = (requirement without fees - equity - grant) / (1 - fee rate)."""
    budget0 = compute_investment_budget(inputs, loan_amount=0.0)
    grant = compute_grant(inputs, contingency=budget0.contingency)
    rate = float(inputs.require("financing_fees_rate"))
    need = budget0.total - float(inputs.require("equity_contribution")) - grant.expected_cash
    return max(0.0, round(need / (1.0 - rate), 0))


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------
@dataclass
class MonteCarloResult:
    n_runs: int
    seed: Optional[int]
    variables: List[Dict[str, Any]]
    npv_pre_grant: List[Optional[float]]
    npv_post_grant: List[Optional[float]]
    irr_pre_grant: List[Optional[float]]
    irr_post_grant: List[Optional[float]]
    min_dscr: List[Optional[float]]
    funding_gap: List[Optional[float]]
    avg_dscr: List[Optional[float]] = field(default_factory=list)       # incl. commissioning
    min_dscr_all: List[Optional[float]] = field(default_factory=list)   # incl. commissioning
    summary: Dict[str, Any] = field(default_factory=dict)
    not_implemented: Dict[str, str] = field(default_factory=lambda: dict(SPEC_NOT_IMPLEMENTED))

    def to_dict(self, include_runs: bool = False) -> Dict[str, Any]:
        d = asdict(self)
        if not include_runs:
            for k in ("npv_pre_grant", "npv_post_grant", "irr_pre_grant", "irr_post_grant", "min_dscr", "funding_gap",
                      "avg_dscr", "min_dscr_all"):
                d.pop(k)
        return d


def _one_run(args) -> tuple:
    inputs, draw, size_loan = args
    sampled = apply_draw(inputs, draw)
    if size_loan:
        sampled = sampled.with_overrides({"loan_amount": loan_to_close_gap(sampled)})
    r = run_projection(sampled)
    if r.errors:
        return (None, None, None, None, None, None, None, None)
    return (r.project_npv_pre_grant, r.project_npv_post_grant,
            r.project_irr_pre_grant.value, r.project_irr_post_grant.value,
            r.min_dscr, r.funding.funding_gap if r.funding else None,
            r.avg_dscr, r.min_dscr_all)


def run_monte_carlo(inputs: InputSet, n_runs: int = 10_000, seed: Optional[int] = None,
                    specs: Optional[Sequence[VariableSpec]] = None, size_loan_to_gap: bool = True,
                    workers: int = 1, bins: int = 30, progress=None,
                    price_correlation: float = DEFAULT_PRICE_CORRELATION) -> MonteCarloResult:
    """Run ``n_runs`` engine projections with the usable variables sampled.
    Same seed and specs -> identical results (samples are drawn up front, so
    parallel workers do not change them)."""
    if n_runs < 1:
        raise ValueError("n_runs must be at least 1")
    specs = list(specs) if specs is not None else default_specs(inputs)
    samples = draw_samples(inputs, specs, n_runs, seed, price_correlation)
    draws = [{k: float(v[i]) for k, v in samples.items()} for i in range(n_runs)]
    tasks = [(inputs, d, size_loan_to_gap) for d in draws]

    rows: List[tuple] = []
    if workers and workers > 1 and n_runs >= 200:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for i, row in enumerate(pool.map(_one_run, tasks, chunksize=max(1, n_runs // (workers * 8)))):
                rows.append(row)
                if progress and i % 250 == 0:
                    progress(i, n_runs)
    else:
        for i, t in enumerate(tasks):
            rows.append(_one_run(t))
            if progress and i % 250 == 0:
                progress(i, n_runs)
    cols = list(zip(*rows)) if rows else [[] for _ in range(8)]
    result = MonteCarloResult(
        n_runs=n_runs, seed=seed,
        variables=[{**asdict(s), "used": s.is_usable(), "current": current_value(inputs, s.key)} for s in specs],
        npv_pre_grant=list(cols[0]), npv_post_grant=list(cols[1]),
        irr_pre_grant=list(cols[2]), irr_post_grant=list(cols[3]),
        min_dscr=list(cols[4]), funding_gap=list(cols[5]),
        avg_dscr=list(cols[6]), min_dscr_all=list(cols[7]),
    )
    covenant = inputs.value("dscr_covenant")
    hurdle = real_hurdle(inputs)
    result.summary = summarize(result, covenant=covenant, hurdle=hurdle, bins=bins)
    result.summary["price_correlation"] = float(price_correlation or 0.0)
    return result


# ---------------------------------------------------------------------------
# Summary statistics
# ---------------------------------------------------------------------------
def _stats(values: Sequence[Optional[float]]) -> Dict[str, Optional[float]]:
    a = np.array([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if a.size == 0:
        return {"n": 0, "mean": None, "median": None, "p5": None, "p95": None, "min": None, "max": None}
    return {"n": int(a.size), "mean": float(a.mean()), "median": float(np.median(a)),
            "p5": float(np.percentile(a, 5)), "p95": float(np.percentile(a, 95)),
            "min": float(a.min()), "max": float(a.max())}


def histogram(values: Sequence[Optional[float]], bins: int = 30) -> Dict[str, List[float]]:
    a = np.array([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if a.size == 0:
        return {"edges": [], "counts": []}
    lo, hi = float(a.min()), float(a.max())
    if hi == lo:
        hi = lo + 1.0
    counts, edges = np.histogram(a, bins=bins, range=(lo, hi))
    return {"edges": [float(e) for e in edges], "counts": [int(c) for c in counts]}


def summarize(res: MonteCarloResult, covenant: Optional[float], hurdle: Optional[float], bins: int = 30) -> Dict[str, Any]:
    n = res.n_runs
    npv = res.npv_post_grant
    valid = [v for v in npv if v is not None]
    p_pos = (sum(1 for v in valid if v > 0) / len(valid)) if valid else None
    dscr_ok = None
    both_ok = None
    if covenant is not None:
        flags = [(d is not None and d >= covenant - 1e-9) for d in res.min_dscr]
        dscr_ok = sum(flags) / n if n else None
        inv = [(v is not None and v > 0 and i is not None and (hurdle is None or i >= hurdle))
               for v, i in zip(npv, res.irr_post_grant)]
        both_ok = sum(1 for a, b in zip(flags, inv) if a and b) / n if n else None
    return {
        "npv_post_grant": _stats(npv),
        "npv_pre_grant": _stats(res.npv_pre_grant),
        "irr_post_grant": _stats(res.irr_post_grant),
        "min_dscr": _stats(res.min_dscr),
        "avg_dscr": _stats(res.avg_dscr),
        "min_dscr_all": _stats(res.min_dscr_all),
        "p_npv_positive": p_pos,
        "p_dscr_meets_covenant": dscr_ok,
        "p_both_tests": both_ok,
        "failed_runs": n - len(valid),
        "histogram_npv_post_grant": histogram(npv, bins),
        "covenant": covenant, "hurdle": hurdle,
    }


def real_hurdle(inputs: InputSet) -> Optional[float]:
    """The discount rate in the same (real) basis as the engine's IRRs."""
    if inputs.value("discount_rate_project") is None:
        return None
    return real_discount_rate(inputs)


def cache_key(payload: Dict[str, Any]) -> str:
    """Stable hash of everything that determines a result (inputs, specs,
    n_runs, seed, model version) -- for caching in the web layer."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:24]
