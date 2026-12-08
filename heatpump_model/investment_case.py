"""Investment-case metrics built on top of a finished projection.

Everything here reads a ``ProjectionResult`` (or re-runs ``run_projection``)
and re-derives nothing the engine already computes. It answers the
questions a lender or grant body asks about the amount being requested:

    sources_and_uses(result)
        Where every krone of the funding requirement goes (uses) and where it
        comes from (sources). An unfunded remainder is shown as its own
        source line, never hidden; a surplus is reported separately.

    payback(result, discount_rate)
        Simple and discounted payback of the project's unlevered post-grant
        cash flow, measured in years from the investment (period 0), with
        linear interpolation inside the year the cumulative cash flow turns
        positive.

    levelized_cost_of_heat(result, discount_rate)
        LCOH of the heat pump (pre- and post-grant) next to the levelized
        cost of the same heat from the existing gas boiler:

            LCOH = PV(costs over the contract years) / PV(heat delivered)

        Heat-pump costs: the asset investment (equipment, installation,
        one-time costs, contingency, company setup -- NOT financing fees,
        working capital, liquidity reserve or VAT funding, which are
        financing/liquidity items), electricity, the customer's other
        heat-pump costs (fixed electricity charges, customer-paid O&M), and
        provider-paid O&M (maintenance, insurance, repair reserve).
        Corporate overhead, payroll and tax are company costs, not costs of
        producing heat, and are left out. Post-grant LCOH subtracts the PV
        of the grant cash. The gas reference is the customer's baseline
        comparable cost (gas at the actual price + avoidable non-fuel costs)
        -- the boiler already exists, so it carries no investment.
        Periods are discounted from period 0, as in ``metrics.npv``.

    debt_capacity(inputs, min_dscr)
        The largest loan the cash flow carries with no year below
        ``min_dscr`` and the loan repaid by the end of the horizon. Unlike
        ``funding_gap.max_loan_at_dscr`` it is NOT capped at the loan needed
        to close the funding gap, so it shows the headroom above the current
        loan as well as any shortfall.

    break_even(evaluate, target, lo, hi)
        The input value at which a metric (NPV, minimum DSCR, ...) crosses a
        target, by bisection over a bracket in which the metric is monotonic.
        The caller supplies ``evaluate(x)``, which applies x to the inputs
        and returns the metric from a full engine run.

    tornado(evaluate, base_metric, variables)
        Low/high swings of one metric, ranked by the size of the swing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from .engine import ProjectionResult, run_projection
from .schema import InputSet


# ---------------------------------------------------------------------------
# Sources & uses
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SourcesAndUses:
    uses: List[Tuple[str, float]]
    sources: List[Tuple[str, float]]   # includes "Unfunded" when there is a shortfall
    total_uses: float
    total_sources: float               # grant + loan + equity (excluding "Unfunded")
    unfunded: float                    # > 0 shortfall, else 0
    surplus: float                     # > 0 when sources exceed uses, else 0


USE_LINES = (
    ("Equipment", "equipment"),
    ("Installation & integration", "installation_integration"),
    ("One-time project costs", "one_time_project_costs"),
    ("Contingency", "contingency"),
    ("Company setup", "company_setup_costs"),
    ("Initial working capital", "initial_working_capital"),
    ("Liquidity reserve", "liquidity_reserve"),
    ("Financing fees", "financing_fees"),
    ("VAT funding", "vat_funding"),
)


def sources_and_uses(result: ProjectionResult) -> SourcesAndUses:
    if result.budget is None or result.funding is None:
        raise ValueError("Projection has no budget/funding -- required inputs are missing.")
    b, f = result.budget, result.funding
    uses = [(label, getattr(b, key)) for label, key in USE_LINES if abs(getattr(b, key)) > 0.5]
    funded = [("Grant", f.grant_receipt), ("Loan", f.debt_drawdown), ("Equity", f.equity)]
    sources = [(k, v) for k, v in funded if abs(v) > 0.5]
    total_sources = f.grant_receipt + f.debt_drawdown + f.equity
    unfunded = max(0.0, f.funding_gap)
    surplus = max(0.0, -f.funding_gap)
    if unfunded > 0.5:
        sources.append(("Unfunded", unfunded))
    return SourcesAndUses(uses=uses, sources=sources, total_uses=b.total, total_sources=total_sources,
                          unfunded=unfunded, surplus=surplus)


# ---------------------------------------------------------------------------
# Payback
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Payback:
    simple_years: Optional[float]
    discounted_years: Optional[float]
    cumulative: List[float]
    cumulative_discounted: List[float]
    note: str


def _crossing(cumulative: Sequence[float], flows: Sequence[float]) -> Optional[float]:
    """First time the cumulative series reaches >= 0 after having been
    negative, in years from period 0, interpolated within the period."""
    if not cumulative:
        return None
    if cumulative[0] >= 0:
        return 0.0
    for n in range(1, len(cumulative)):
        if cumulative[n] >= 0 > cumulative[n - 1]:
            step = flows[n]
            frac = (-cumulative[n - 1] / step) if step > 0 else 1.0
            return (n - 1) + min(max(frac, 0.0), 1.0)
    return None


def payback(result: ProjectionResult, discount_rate: float) -> Payback:
    flows = [p.unlevered_cash_flow_post_grant for p in result.periods]
    disc = [cf / (1.0 + discount_rate) ** n for n, cf in enumerate(flows)]
    cum, cum_d, a, b = [], [], 0.0, 0.0
    for cf, dcf in zip(flows, disc):
        a += cf
        b += dcf
        cum.append(a)
        cum_d.append(b)
    simple = _crossing(cum, flows)
    discounted = _crossing(cum_d, disc)
    note = ("Project cash flow before financing, after tax, with the grant. Years are counted "
            "from the investment (period 0) and include the commissioning period.")
    if simple is None:
        note += " The investment is not paid back within the analysis horizon."
    elif discounted is None:
        note += " On a discounted basis it is not paid back within the analysis horizon."
    return Payback(simple, discounted, cum, cum_d, note)


# ---------------------------------------------------------------------------
# Levelized cost of heat
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LevelizedCostOfHeat:
    heat_pump_pre_grant: Optional[float]     # DKK per MWh of heat
    heat_pump_post_grant: Optional[float]
    gas_boiler: Optional[float]
    components_post_grant: List[Tuple[str, float]]   # DKK/MWh, sums to heat_pump_post_grant
    discounted_heat_mwh: float
    years: int
    discount_rate: float
    notes: List[str] = field(default_factory=list)


def levelized_cost_of_heat(result: ProjectionResult, discount_rate: float) -> LevelizedCostOfHeat:
    if result.budget is None or not result.periods:
        raise ValueError("Projection has no budget/periods -- required inputs are missing.")
    b = result.budget
    df = lambda n: 1.0 / (1.0 + discount_rate) ** n  # noqa: E731

    asset_capex = (b.equipment + b.installation_integration + b.one_time_project_costs
                   + b.contingency + b.company_setup_costs)
    pv_capex = asset_capex  # spent in period 0
    pv_grant = sum(p.grant_cash_receipt * df(p.period) for p in result.periods)

    pv_heat = pv_elec = pv_other_customer = pv_om = pv_gas = 0.0
    years = 0
    for p in result.periods:
        if not p.contract_active or not p.useful_heat_mwh:
            continue
        years += 1
        d = df(p.period)
        elec_cost = (p.electricity_consumption_mwh or 0.0) * (p.electricity_price or 0.0)
        hp_cost = p.customer_heat_pump_cost_before_fee or 0.0
        pv_heat += p.useful_heat_mwh * d
        pv_elec += elec_cost * d
        pv_other_customer += (hp_cost - elec_cost) * d
        pv_om += p.provider_paid_operating_costs * d
        pv_gas += (p.baseline_comparable_cost or 0.0) * d

    if pv_heat <= 0:
        return LevelizedCostOfHeat(None, None, None, [], 0.0, 0, discount_rate,
                                   ["No heat is delivered within the contract years -- LCOH undefined."])

    comps = [
        ("Investment (net of grant)", (pv_capex - pv_grant) / pv_heat),
        ("Electricity", pv_elec / pv_heat),
        ("O&M (Provider side)", pv_om / pv_heat),
    ]
    if abs(pv_other_customer) > 0.5:
        comps.append(("Other customer heat-pump costs", pv_other_customer / pv_heat))
    post = sum(v for _, v in comps)
    pre = post + pv_grant / pv_heat
    notes = [
        "Levelized over the contract years at the project discount rate.",
        "Heat pump: asset investment, electricity, O&M and the customer's other heat-pump costs. "
        "Financing fees, working capital, corporate overhead, payroll and tax are excluded.",
        "Gas boiler: fuel at the actual gas price plus avoidable non-fuel costs; the boiler already "
        "exists, so no investment is included.",
    ]
    return LevelizedCostOfHeat(pre, post, pv_gas / pv_heat, comps, pv_heat, years, discount_rate, notes)


# ---------------------------------------------------------------------------
# Debt capacity (uncapped)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DebtCapacityResult:
    min_dscr_required: float
    repayment_method: str
    max_loan: float
    current_loan: float
    headroom: float                      # max_loan - current_loan (negative = current loan too big)
    resulting_min_dscr: Optional[float]
    resulting_min_dscr_period: Optional[int]
    capped_at_search_limit: bool


def _serviceable(inputs: InputSet, loan: float, min_dscr: float) -> Tuple[bool, ProjectionResult]:
    r = run_projection(inputs.with_overrides({"loan_amount": loan}))
    if r.errors or not r.periods:
        return False, r
    repaid = r.periods[-1].debt_closing < 1.0
    ok = repaid and (r.min_dscr is None or r.min_dscr >= min_dscr - 1e-9)
    return ok, r


def debt_capacity(inputs: InputSet, min_dscr: float, tolerance: float = 10_000.0,
                  search_limit: float = 1e9) -> DebtCapacityResult:
    """Largest loan with every year at or above ``min_dscr`` and the loan
    repaid by the end of the horizon, for the repayment method in
    ``inputs``. Grant and equity are held as they are; a loan above the
    funding need simply leaves a surplus. Assumes serviceability is
    monotonic in loan size (a smaller loan never services worse)."""
    current = float(inputs.require("loan_amount"))
    method = str(inputs.require("loan_repayment_method"))

    lo = 0.0
    ok0, r_lo = _serviceable(inputs, 0.0, min_dscr)
    if not ok0:
        return DebtCapacityResult(min_dscr, method, 0.0, current, -current, None, None, False)

    hi = max(current, 1_000_000.0)
    capped = False
    while True:
        ok, r = _serviceable(inputs, hi, min_dscr)
        if not ok:
            break
        lo, r_lo = hi, r
        if hi >= search_limit:
            capped = True
            break
        hi = min(hi * 2.0, search_limit)

    if not capped:
        while hi - lo > tolerance:
            mid = (lo + hi) / 2.0
            ok, r = _serviceable(inputs, mid, min_dscr)
            if ok:
                lo, r_lo = mid, r
            else:
                hi = mid
        lo = float(int(lo // 10_000) * 10_000)  # safe side, whole 10k DKK
        _, r_lo = _serviceable(inputs, lo, min_dscr)

    return DebtCapacityResult(
        min_dscr_required=min_dscr, repayment_method=method, max_loan=lo, current_loan=current,
        headroom=lo - current, resulting_min_dscr=r_lo.min_dscr,
        resulting_min_dscr_period=r_lo.min_dscr_period, capped_at_search_limit=capped,
    )


# ---------------------------------------------------------------------------
# Break-even solver
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BreakEven:
    value: Optional[float]       # input value where the metric equals the target
    status: str                  # "found" | "always_above" | "always_below" | "not_computable"
    metric_at_lo: Optional[float]
    metric_at_hi: Optional[float]


def break_even(evaluate: Callable[[float], Optional[float]], target: float, lo: float, hi: float,
               rel_tol: float = 1e-4, max_iter: int = 60) -> BreakEven:
    """Bisection for evaluate(x) == target on [lo, hi]. ``evaluate`` returns
    None when the metric is not defined at x (treated as failing)."""
    f_lo, f_hi = evaluate(lo), evaluate(hi)

    def above(v: Optional[float]) -> bool:
        # +inf counts as above (e.g. DSCR with no debt service left to cover).
        return v is not None and not math.isnan(v) and v >= target

    a_lo, a_hi = above(f_lo), above(f_hi)
    if a_lo and a_hi:
        return BreakEven(None, "always_above", f_lo, f_hi)
    if not a_lo and not a_hi:
        status = "not_computable" if (f_lo is None and f_hi is None) else "always_below"
        return BreakEven(None, status, f_lo, f_hi)

    a, b = lo, hi
    for _ in range(max_iter):
        if abs(b - a) <= rel_tol * max(abs(a), abs(b), 1e-9):
            break
        mid = (a + b) / 2.0
        if above(evaluate(mid)) == a_lo:
            a = mid
        else:
            b = mid
    return BreakEven((a + b) / 2.0, "found", f_lo, f_hi)


# ---------------------------------------------------------------------------
# Tornado
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TornadoBar:
    key: str
    low_input: float
    high_input: float
    metric_at_low: Optional[float]
    metric_at_high: Optional[float]
    swing: float                 # |high - low| of the metric (0 if either is undefined)


def tornado(evaluate: Callable[[str, float], Optional[float]],
            variables: Sequence[Tuple[str, float, float]]) -> List[TornadoBar]:
    """``variables``: (key, low_input, high_input). Returns bars sorted by
    swing, largest first."""
    bars = []
    for key, lo, hi in variables:
        m_lo, m_hi = evaluate(key, lo), evaluate(key, hi)
        swing = abs(m_hi - m_lo) if (m_lo is not None and m_hi is not None) else 0.0
        bars.append(TornadoBar(key, lo, hi, m_lo, m_hi, swing))
    return sorted(bars, key=lambda b: b.swing, reverse=True)
