"""How much of the funding gap does the grant close on its own, across its
plausible rate range -- holding today's proposed loan amount fixed (i.e.
NOT the "close the gap with a bigger loan" option in funding_gap.py, the
"close the gap with the grant we actually expect" question instead).

Uses the existing sensitivity.one_variable_sensitivity -- no new engine
logic, just a rerun of run_projection across a few grant_rate values with
grant_expected forced to 1 (grant actually received).

    python3 examples/grant_rate_sensitivity.py
"""
from __future__ import annotations

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.sensitivity import one_variable_sensitivity
from examples.draft_run_with_placeholders import _with_placeholder_values

# Illustrative check range -- adjust to match whatever grant-rate range is
# actually confirmed (default_inputs.py currently documents the provider's
# stated EUDP range as 40-60%; update this list, or grant_rate's own
# source note, if that has since changed).
GRANT_RATE_VALUES = [0.50, 0.55, 0.60]


def main() -> None:
    inputs = _with_placeholder_values(build_default_inputs())
    inputs = inputs.with_overrides({"grant_expected": 1})  # assume the grant is received

    df = one_variable_sensitivity(inputs, "grant_rate", GRANT_RATE_VALUES)
    print(df[["value", "funding_gap", "min_dscr", "project_npv"]].to_string(index=False))
    print()
    print("funding_gap: positive = still short, negative = fully covered with surplus.")
    print("min_dscr unchanged across rows by construction -- the loan amount is not varied here.")


if __name__ == "__main__":
    main()
