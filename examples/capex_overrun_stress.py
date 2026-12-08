"""CAPEX overrun stress test -- NOT a forecast.

No source (manufacturer quote, EPC estimate, etc.) currently supports a
specific CAPEX overrun number for this project. This script exists only to
answer "if the hard costs came in X% higher than quoted, what happens to
the funding gap / DSCR / NPV?" -- an illustrative stress check, the same
spirit as the bad-electricity-price scenario in the downside report.

Stresses the two real cost lines a construction-cost overrun would actually
hit (capex_equipment, capex_installation_integration, capex_one_time_project_costs),
NOT the contingency buffer -- contingency_rate is a separate, already-applied
safety margin on top of these, not a stand-in for "the quote itself was wrong."

    python3 examples/capex_overrun_stress.py
"""
from __future__ import annotations

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from heatpump_model.funding_gap import close_gap_with_loan
from heatpump_model.sensitivity import one_variable_sensitivity
from examples.draft_run_with_placeholders import _with_placeholder_values

# Illustrative only -- change this to check other overrun levels.
CAPEX_OVERRUN_FRACTION = 0.25

CAPEX_COST_LINE_IDS = [
    "capex_equipment",
    "capex_installation_integration",
    "capex_one_time_project_costs",
]

# Same illustrative grant-rate check range used in grant_rate_sensitivity.py
GRANT_RATE_VALUES = [0.50, 0.55, 0.60]


def _summarize(label: str, inputs) -> None:
    result = run_projection(inputs)
    if result.funding is None:
        print(f"{label}: cannot compute -- missing inputs: {result.missing_inputs}")
        return
    print(f"{label}")
    print(f"  Total funding requirement (budget.total): {result.budget.total:,.0f} DKK")
    print(f"  Funding gap:                              {result.funding.funding_gap:,.0f} DKK")
    if result.min_dscr is not None:
        print(f"  Minimum DSCR:                             {result.min_dscr:.2f}x (period {result.min_dscr_period})")
    if result.whole_period_dscr is not None:
        print(f"  Whole-period DSCR:                        {result.whole_period_dscr:.2f}x")
    if result.project_npv_post_grant is not None:
        print(f"  Project NPV (post-grant):                 {result.project_npv_post_grant:,.0f} DKK")
    print()


def main() -> None:
    base = _with_placeholder_values(build_default_inputs())

    stressed_overrides = {
        cid: base.require(cid) * (1 + CAPEX_OVERRUN_FRACTION)
        for cid in CAPEX_COST_LINE_IDS
    }
    stressed = base.with_overrides(stressed_overrides)

    print(f"=== CAPEX overrun stress test: +{CAPEX_OVERRUN_FRACTION:.0%} on equipment + "
          f"installation + one-time costs ===")
    print("Illustrative only -- no manufacturer/EPC quote currently supports this number.\n")

    _summarize("Base case (today's assumptions):", base)
    _summarize(f"Stress case (+{CAPEX_OVERRUN_FRACTION:.0%} CAPEX):", stressed)

    print(f"=== Does the grant close the gap even under the +{CAPEX_OVERRUN_FRACTION:.0%} CAPEX stress? ===")
    print("Loan held at today's proposed amount throughout -- grant assumed received (grant_expected=1).\n")
    stressed_with_grant = stressed.with_overrides({"grant_expected": 1})
    df = one_variable_sensitivity(stressed_with_grant, "grant_rate", GRANT_RATE_VALUES)
    print(df[["value", "funding_gap", "min_dscr", "project_npv"]].to_string(index=False))
    print("\nfunding_gap: positive = still short, negative = fully covered with surplus.\n")

    print(f"=== If the residual gap (after grant) is topped up with more debt, is it still safe? ===\n")
    for rate in GRANT_RATE_VALUES:
        scenario = stressed.with_overrides({"grant_expected": 1, "grant_rate": rate})
        opt = close_gap_with_loan(scenario)
        print(f"  grant_rate={rate:.0%}: needed loan = {opt.needed_loan_amount:,.0f} DKK "
              f"(+{opt.additional_loan_needed:,.0f} vs today's proposed loan), "
              f"min DSCR = {opt.resulting_min_dscr:.2f}x (period {opt.resulting_min_dscr_period}), "
              f"whole-period DSCR = {opt.resulting_whole_period_dscr:.2f}x")


if __name__ == "__main__":
    main()
