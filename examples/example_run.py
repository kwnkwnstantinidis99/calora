"""Run the full pipeline end to end on the illustrative example inputs and
write out an Excel workbook. This is the fastest way to see the whole
scaffold work together.

    python3 examples/example_run.py [output_path.xlsx]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from examples.example_inputs import build_example_inputs
from heatpump_model.excel_export import export_workbook


def main() -> None:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "provider_feasibility_example.xlsx"
    inputs = build_example_inputs()

    print(f"Input inventory: {len(inputs)} inputs, {len(inputs.missing())} still TBD.")
    result = export_workbook(inputs, out_path)

    if result.errors:
        print("Could not compute a projection — missing inputs:")
        for e in result.errors:
            print(f"  - {e}")
        return

    print(f"Workbook written to: {out_path}")
    print(f"Funding requirement: {result.budget.total:,.0f} DKK")
    print(f"Funding gap: {result.funding.funding_gap:,.0f} DKK")
    print(f"Project NPV (post-grant): {result.project_npv_post_grant:,.0f} DKK")
    print(f"Project IRR (post-grant): "
          f"{result.project_irr_post_grant.value:.2%}" if result.project_irr_post_grant.value is not None
          else f"Project IRR (post-grant): not available — {result.project_irr_post_grant.explanation}")
    print(f"Minimum DSCR: {result.min_dscr:.2f} (period {result.min_dscr_period})"
          if result.min_dscr is not None else f"Minimum DSCR: n/a — {result.dscr_explanation}")
    print(f"Minimum cash balance: {result.min_cash_balance:,.0f} DKK "
          f"(period {result.min_cash_balance_period})")
    if result.warnings:
        print("\nWarnings:")
        for w in result.warnings:
            print(f"  - {w}")


if __name__ == "__main__":
    main()
