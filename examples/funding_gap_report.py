"""Print the current funding gap (if any) and, if there is one, the two
independent ways to close it that funding_gap.py computes: a bigger loan,
or a bigger grant. Equity is held fixed throughout (see funding_gap.py's
module docstring for why), and the loan interest rate is deliberately not
offered as a lever -- it does not affect the funding gap at all.

Uses the same illustrative placeholder values as draft_run_with_placeholders.py
(grant_eligible_cost, loan_tenor_years, corporate_overhead) so the numbers
here are directly comparable to that report.

    python3 examples/funding_gap_report.py
"""
from __future__ import annotations

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.funding_gap import suggest_gap_closures
from examples.draft_run_with_placeholders import _with_placeholder_values


def main() -> None:
    inputs = _with_placeholder_values(build_default_inputs())
    report = suggest_gap_closures(inputs)

    print(f"Current funding gap: {report.current_funding_gap:,.0f} DKK\n")

    if report.loan_option is not None:
        lo = report.loan_option
        print("Option 1 -- close it with a bigger loan (grant & equity unchanged):")
        print(f"  Current loan:        {lo.current_loan_amount:,.0f} DKK")
        print(f"  Needed loan:         {lo.needed_loan_amount:,.0f} DKK "
              f"(+{lo.additional_loan_needed:,.0f} DKK)")
        if lo.resulting_min_dscr is not None:
            print(f"  Resulting min DSCR:  {lo.resulting_min_dscr:.2f}x "
                  f"(period {lo.resulting_min_dscr_period})")
        if lo.resulting_whole_period_dscr is not None:
            print(f"  Whole-period DSCR:   {lo.resulting_whole_period_dscr:.2f}x")
        print()

    if report.grant_option is not None:
        go = report.grant_option
        print("Option 2 -- close it with a bigger grant (loan & equity unchanged):")
        print(f"  Current grant cash:      {go.current_grant_cash:,.0f} DKK")
        print(f"  Needed grant cash:       {go.needed_grant_cash:,.0f} DKK")
        print(f"  Implied eligible cost:   {go.needed_grant_eligible_cost:,.0f} DKK "
              f"(at {go.grant_rate_used:.0%} grant rate)")
        if go.grant_cap_would_block:
            print(f"  WARNING: grant_cap of {go.grant_cap_value:,.0f} DKK would block this "
                  f"-- the cap would need to be raised too.")
        print()

    print("Notes:")
    for n in report.notes:
        print(f"  - {n}")


if __name__ == "__main__":
    main()
