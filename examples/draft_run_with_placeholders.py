"""Generate a DRAFT feasibility workbook using default_inputs.py plus a
small set of clearly-labeled illustrative placeholder values for the
inputs the provider hasn't confirmed yet.

Nothing here is written back into default_inputs.py, and nothing here is
silently treated as a real, sourced number: every placeholder is applied
as a `.with_overrides()`/`dataclasses.replace()` copy of the existing
InputSet, so default_inputs.py's own status/source/notes fields (still
TBD, still saying so) are completely untouched. The exported workbook also
carries a highlighted "DRAFT" banner on its Summary sheet naming exactly
which inputs are placeholders, and every one of them is visible on the
Inputs sheet with its real status column (nothing here upgrades a TBD to
CONFIRMED). Re-run this after more of the provider's numbers are folded into
default_inputs.py -- the set of things this script has to guess at will
shrink automatically as the real input inventory fills in.

    python3 examples/draft_run_with_placeholders.py [output_path.xlsx]
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.excel_export import export_workbook
from heatpump_model.schema import InputSet

# ---------------------------------------------------------------------------
# 1) Fill the inputs that are still genuinely TBD in default_inputs.py with
#    illustrative placeholder VALUES ONLY -- clearly a draft, never written
#    back into default_inputs.py. Check `inputs.missing()` at the top of
#    main() if this list and the file's actual TBD set have drifted apart.
# ---------------------------------------------------------------------------
PLACEHOLDER_VALUES = {
    "corporate_overhead": 100000.0,  # single-project placeholder
}

# depreciation_years and grant_cap are intentionally left unset (None): depreciation_method
# is "declining_balance" (see depreciation_declining_rate=0.25 instead), so depreciation_years
# is not used by the engine at all; grant_cap=None is itself a legitimate "no cap supplied"
# value, not a gap. See engine.NULLABLE_BY_DESIGN.
PLACEHOLDER_EXEMPT_FROM_TBD_CHECK = {"grant_cap", "depreciation_years"}

# ---------------------------------------------------------------------------
# 2) Illustrative +/-15% sensitivity ranges for the Sensitivity sheet.
#    default_inputs.py sets no low/high on any Input today (The provider has
#    not given ranges), so without this the Sensitivity sheet would show
#    every variable as "skipped -- no range set". These ranges are
#    ILLUSTRATIVE ONLY (a flat +/-15%, not sourced from the provider) and
#    exist so the chart/table shapes can be reviewed before real ranges
#    are available -- replace SENSITIVITY_RANGE_FRACTION or set explicit
#    per-variable ranges once the provider (or the bank) gives real ones.
# ---------------------------------------------------------------------------
SENSITIVITY_RANGE_FRACTION = 0.15

SENSITIVITY_VAR_IDS = [
    "system_cop", "equivalent_full_load_hours", "electricity_price", "baseline_fuel_price",
    "capex_equipment", "provider_paid_maintenance_cost", "savings_share_tier1", "grant_rate",
    "loan_interest_rate", "loan_tenor_years", "commissioning_delay_months",
]


def _with_placeholder_values(inputs: InputSet) -> InputSet:
    return inputs.with_overrides(PLACEHOLDER_VALUES)


def _with_illustrative_ranges(inputs: InputSet, ids: List[str], fraction: float) -> InputSet:
    """Return a new InputSet with low/high set on the given input ids, as
    +/-`fraction` of their current value. Bypasses with_overrides (which
    only ever touches `value`) via dataclasses.replace on copies -- a
    sensitivity range is display/analysis metadata, not a change to the
    input's own value, source, or status."""
    new_inputs = []
    for inp in inputs:
        if inp.id in ids and inp.value is not None and isinstance(inp.value, (int, float)):
            spread = abs(inp.value) * fraction
            new_inputs.append(dataclasses.replace(inp, low=inp.value - spread, high=inp.value + spread))
        else:
            new_inputs.append(inp)
    return InputSet(new_inputs)


def main() -> None:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "provider_feasibility_DRAFT.xlsx"

    inputs = build_default_inputs()
    still_tbd_before = [i.id for i in inputs.missing()]
    inputs = _with_placeholder_values(inputs)
    inputs = _with_illustrative_ranges(inputs, SENSITIVITY_VAR_IDS, SENSITIVITY_RANGE_FRACTION)

    # grant_cap is deliberately nullable (NULLABLE_BY_DESIGN in engine.py --
    # "no cap supplied" is a legitimate value, not a gap) so it's excluded
    # from this check even though it still shows as TBD on the Inputs sheet.
    unaccounted = [i for i in inputs.missing() if i.id not in PLACEHOLDER_EXEMPT_FROM_TBD_CHECK]
    if unaccounted:
        print("NOTE: default_inputs.py has TBD inputs this script does not have a placeholder "
              "for (it will fail below) -- update PLACEHOLDER_VALUES:")
        for i in unaccounted:
            print(f"  - {i.id}")

    draft_notice = (
        "DRAFT -- built from default_inputs.py's current working values (contingency 12.5%, "
        "maintenance reserve 2% of CAPEX, financing fees 1.5%, discount rate 8%, company setup "
        "9,300 DKK, liquidity reserve 0, all sourced/flagged in default_inputs.py and "
        "default_inputs.py) plus illustrative placeholder values for the 3 inputs still "
        "genuinely TBD (grant-eligible cost base, loan tenor, corporate overhead) and "
        "illustrative +/-15% sensitivity ranges. See the Inputs sheet's Status column for "
        "exactly which numbers are confirmed vs. estimated vs. assumed vs. still placeholder. "
        "Not for external circulation until the remaining TBD items are replaced with real figures."
    )

    print(f"Input inventory: {len(inputs)} inputs, {len(still_tbd_before)} were TBD before "
          f"placeholders ({len(PLACEHOLDER_VALUES)} filled in here).")
    result = export_workbook(inputs, out_path, draft_notice=draft_notice)

    if result.errors:
        print("Could not compute a projection -- missing inputs:")
        for e in result.errors:
            print(f"  - {e}")
        return

    print(f"Workbook written to: {out_path}")
    print(f"Funding requirement: {result.budget.total:,.0f} DKK")
    print(f"Funding gap: {result.funding.funding_gap:,.0f} DKK")
    print(f"Project NPV (post-grant): {result.project_npv_post_grant:,.0f} DKK")
    if result.project_irr_post_grant.value is not None:
        print(f"Project IRR (post-grant): {result.project_irr_post_grant.value:.2%}")
    else:
        print(f"Project IRR (post-grant): not available -- {result.project_irr_post_grant.explanation}")
    if result.whole_period_dscr is not None:
        print(f"Whole-period DSCR: {result.whole_period_dscr:.2f}x")
    if result.min_dscr is not None:
        print(f"Minimum DSCR: {result.min_dscr:.2f}x (period {result.min_dscr_period})")
    print(f"Minimum cash balance: {result.min_cash_balance:,.0f} DKK (period {result.min_cash_balance_period})")
    if result.warnings:
        print("\nWarnings:")
        for w in result.warnings:
            print(f"  - {w}")


if __name__ == "__main__":
    main()
