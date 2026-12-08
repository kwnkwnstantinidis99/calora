"""Funding-gap closure options.

When `run_projection` reports a funding gap (budget.total not fully covered
by equity + grant + debt — see investment.compute_funding_plan), this
module answers the practical follow-up question: "how could we close it?"

It does NOT invent a preferred answer. It computes two independent,
clearly-labelled options and hands back the numbers for a human to weigh:

    1. close_gap_with_loan  -- how much BIGGER the loan would need to be,
       holding grant and equity at their current values.
    2. close_gap_with_grant -- how much grant cash (and the grant-eligible
       cost base implied by it) would be needed, holding loan and equity
       at their current values.

Equity is never varied here: the modelling choice is that the
funding gap is closed via loan and/or grant only (see equity_contribution
in default_inputs.py, status=ASSUMPTION).

The loan INTEREST RATE is deliberately not treated as a gap-closing lever.
It plays no part in the funding-gap arithmetic at all: financing fees are
driven by financing_fees_rate * loan_amount, not by loan_interest_rate --
the interest rate only affects debt service (and therefore DSCR) once the
loan is drawn. Checking whether a candidate loan size stays serviceable
under a different interest rate is a *separate* question — reuse
sensitivity.one_variable_sensitivity(..., "loan_interest_rate", ...) on
whichever loan size you land on, exactly as it is already used elsewhere
in this codebase. No new formula is written here for that.

No new engine formulas are written here either: both options work by
calling with_overrides() + run_projection() again, the same non-mutating,
re-run-the-engine pattern used throughout sensitivity.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from .engine import run_projection
from .schema import InputSet


@dataclass(frozen=True)
class LoanClosureOption:
    """Result of solving for the loan size that fully closes the funding gap."""
    current_loan_amount: float
    needed_loan_amount: float
    additional_loan_needed: float
    resulting_funding_gap: float
    resulting_min_dscr: Optional[float]
    resulting_min_dscr_period: Optional[int]
    resulting_whole_period_dscr: Optional[float]


@dataclass(frozen=True)
class GrantClosureOption:
    """Result of solving for the grant needed to fully close the funding gap,
    holding the loan amount at its current value."""
    current_grant_cash: float
    needed_grant_cash: float
    needed_grant_eligible_cost: float
    grant_rate_used: float
    grant_cap_would_block: bool
    grant_cap_value: Optional[float]
    resulting_funding_gap: float
    resulting_min_dscr: Optional[float]
    resulting_whole_period_dscr: Optional[float]


@dataclass(frozen=True)
class GapClosureReport:
    current_funding_gap: float
    loan_option: Optional[LoanClosureOption]
    grant_option: Optional[GrantClosureOption]
    notes: List[str]


def close_gap_with_loan(inputs: InputSet, max_iterations: int = 12, tolerance: float = 1.0) -> LoanClosureOption:
    """Solve for the loan_amount that drives funding_gap to ~0, holding grant
    and equity fixed.

    Needs iteration (not a one-line formula) because financing_fees itself
    is financing_fees_rate * loan_amount, so budget.total moves every time
    the loan does — the same circularity already handled elsewhere in this
    project's scenario work. The relationship is linear in loan_amount with
    slope (1 - financing_fees_rate), so convergence is fast (a handful of
    iterations, not a numerical solver) — this is a fixed-point iteration,
    not a generic optimizer.
    """
    current_loan = inputs.require("loan_amount")
    base = run_projection(inputs)
    if base.funding is None:
        raise ValueError(f"Cannot solve for loan size — missing required inputs: {base.missing_inputs}")

    loan = current_loan
    result = base
    for _ in range(max_iterations):
        gap = result.funding.funding_gap
        if abs(gap) <= tolerance:
            break
        loan = loan + gap
        result = run_projection(inputs.with_overrides({"loan_amount": loan}))

    return LoanClosureOption(
        current_loan_amount=current_loan,
        needed_loan_amount=loan,
        additional_loan_needed=loan - current_loan,
        resulting_funding_gap=result.funding.funding_gap,
        resulting_min_dscr=result.min_dscr,
        resulting_min_dscr_period=result.min_dscr_period,
        resulting_whole_period_dscr=result.whole_period_dscr,
    )


def close_gap_with_grant(inputs: InputSet) -> GrantClosureOption:
    """Solve for the grant needed to drive funding_gap to ~0, holding the
    loan amount fixed.

    No iteration needed here: grant cash plays no part in budget.total (see
    investment.compute_investment_budget), so the relationship is a direct,
    one-shot solve — unlike the loan case above.
    """
    base = run_projection(inputs)
    if base.funding is None or base.grant is None:
        raise ValueError(f"Cannot solve for grant size — missing required inputs: {base.missing_inputs}")

    current_gap = base.funding.funding_gap
    current_grant_cash = base.grant.expected_cash
    needed_grant_cash = current_grant_cash + current_gap

    rate = inputs.require("grant_rate")
    needed_eligible_cost = needed_grant_cash / rate

    cap = inputs.value("grant_cap")
    cap_blocks = cap is not None and needed_grant_cash > cap

    trial = run_projection(inputs.with_overrides({
        "grant_eligible_cost": needed_eligible_cost,
        "grant_expected": 1,
    }))

    return GrantClosureOption(
        current_grant_cash=current_grant_cash,
        needed_grant_cash=needed_grant_cash,
        needed_grant_eligible_cost=needed_eligible_cost,
        grant_rate_used=rate,
        grant_cap_would_block=cap_blocks,
        grant_cap_value=cap,
        resulting_funding_gap=trial.funding.funding_gap if trial.funding else float("nan"),
        resulting_min_dscr=trial.min_dscr,
        resulting_whole_period_dscr=trial.whole_period_dscr,
    )


def suggest_gap_closures(inputs: InputSet) -> GapClosureReport:
    """Top-level entry point: report the current funding gap and, if there is
    one, the loan-only and grant-only ways to close it. Equity is never
    varied (see module docstring)."""
    base = run_projection(inputs)
    notes = [
        "Equity is held fixed at its current value in every option below — "
        "the standing decision that the funding gap is closed via loan and/or "
        "grant only (see equity_contribution in default_inputs.py).",
        "The loan interest rate is not offered as a gap-closing lever: it does "
        "not affect the funding gap at all, only the affordability (DSCR) of "
        "whichever loan size is chosen. Check that separately with "
        "sensitivity.one_variable_sensitivity on loan_interest_rate.",
    ]

    if base.funding is None:
        notes.insert(0, f"Cannot compute a funding gap — missing required inputs: {base.missing_inputs}")
        return GapClosureReport(current_funding_gap=float("nan"), loan_option=None, grant_option=None, notes=notes)

    gap = base.funding.funding_gap
    if gap <= 0:
        notes.insert(0, f"No funding gap to close — the current plan has a surplus of {-gap:,.0f} DKK.")
        return GapClosureReport(current_funding_gap=gap, loan_option=None, grant_option=None, notes=notes)

    loan_option = close_gap_with_loan(inputs)
    grant_option = close_gap_with_grant(inputs)
    return GapClosureReport(current_funding_gap=gap, loan_option=loan_option, grant_option=grant_option, notes=notes)


@dataclass(frozen=True)
class DebtCapacity:
    """Largest loan the project's own cash flow can carry at a given DSCR,
    and what that leaves unfunded.

    ``remaining_funding_need`` is reported, never plugged: it is the part of
    the funding requirement that would have to come from somewhere other
    than this loan and the current grant/equity (more grant, equity,
    subordinated debt, customer prepayment, ...). Deciding which is not
    this module's job.
    """
    min_dscr_required: float
    loan_needed_to_close_gap: float
    max_loan: float
    covers_full_need: bool
    remaining_funding_need: float
    funding_requirement_at_max_loan: float
    resulting_min_dscr: Optional[float]
    resulting_min_dscr_period: Optional[int]


def max_loan_at_dscr(inputs: InputSet, min_dscr: float, tolerance: float = 1_000.0,
                     max_iterations: int = 40) -> DebtCapacity:
    """Bisect on ``loan_amount`` for the largest loan with no year below
    ``min_dscr`` and the loan fully repaid by the end of the horizon, using
    whichever ``loan_repayment_method`` the inputs specify.

    With sculpted repayment this is the bank's debt-sizing question: the
    sculpted schedule meets the target every year until the loan is too big
    to clear by maturity, at which point the remainder falls into the last
    year and that year's DSCR collapses. With equal principal it is the
    largest loan whose weakest year still meets ``min_dscr``.

    Assumes feasibility is monotonic in loan size (a smaller loan never
    services worse), which holds for both repayment methods here. Every
    probe is a full ``run_projection`` — no formula is re-derived.
    """
    need = close_gap_with_loan(inputs).needed_loan_amount

    def probe(loan: float):
        r = run_projection(inputs.with_overrides({"loan_amount": loan}))
        if r.errors or not r.periods:
            return False, r
        repaid = r.periods[-1].debt_closing < 1.0
        ok = repaid and (r.min_dscr is None or r.min_dscr >= min_dscr - 1e-9)
        return ok, r

    ok_need, r_need = probe(need)
    if ok_need:
        best, best_r = need, r_need
    else:
        lo, hi = 0.0, max(need, 0.0)
        best, best_r = 0.0, probe(0.0)[1]
        for _ in range(max_iterations):
            if hi - lo <= tolerance:
                break
            mid = (lo + hi) / 2.0
            ok, r = probe(mid)
            if ok:
                lo, best, best_r = mid, mid, r
            else:
                hi = mid
        best = float(int(best // 1_000) * 1_000)  # report on the safe side, whole thousands
        best_r = run_projection(inputs.with_overrides({"loan_amount": best}))

    f = best_r.funding
    return DebtCapacity(
        min_dscr_required=min_dscr,
        loan_needed_to_close_gap=need,
        max_loan=best,
        covers_full_need=ok_need,
        remaining_funding_need=max(0.0, f.funding_gap) if f else float("nan"),
        funding_requirement_at_max_loan=f.funding_requirement if f else float("nan"),
        resulting_min_dscr=best_r.min_dscr,
        resulting_min_dscr_period=best_r.min_dscr_period,
    )
