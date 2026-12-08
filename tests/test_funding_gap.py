import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.funding_gap import (
    close_gap_with_loan,
    close_gap_with_grant,
    suggest_gap_closures,
)


def _inputs_with_placeholders():
    base = build_default_inputs()
    return base.with_overrides({
        "grant_eligible_cost": 17_000_000.0,
        "loan_tenor_years": 10,
        "corporate_overhead": 100_000.0,
    })


def test_close_gap_with_loan_actually_closes_it():
    inputs = _inputs_with_placeholders()
    option = close_gap_with_loan(inputs)
    assert option.needed_loan_amount > option.current_loan_amount
    assert option.resulting_funding_gap == pytest.approx(0.0, abs=1.0)


def test_close_gap_with_grant_actually_closes_it():
    inputs = _inputs_with_placeholders()
    option = close_gap_with_grant(inputs)
    assert option.needed_grant_cash > option.current_grant_cash
    assert option.resulting_funding_gap == pytest.approx(0.0, abs=1.0)
    assert option.needed_grant_eligible_cost == pytest.approx(
        option.needed_grant_cash / option.grant_rate_used
    )


def test_close_gap_with_grant_flags_a_binding_cap():
    inputs = _inputs_with_placeholders().with_overrides({"grant_cap": 1_000_000.0})
    option = close_gap_with_grant(inputs)
    assert option.grant_cap_would_block is True
    assert option.grant_cap_value == 1_000_000.0


def test_suggest_gap_closures_reports_both_options_when_gap_exists():
    inputs = _inputs_with_placeholders()
    report = suggest_gap_closures(inputs)
    assert report.current_funding_gap > 0
    assert report.loan_option is not None
    assert report.grant_option is not None
    assert len(report.notes) >= 2


def test_suggest_gap_closures_reports_no_options_when_gap_is_closed():
    inputs = _inputs_with_placeholders().with_overrides({"loan_amount": 30_000_000.0})
    report = suggest_gap_closures(inputs)
    assert report.current_funding_gap <= 0
    assert report.loan_option is None
    assert report.grant_option is None


def test_suggest_gap_closures_handles_missing_inputs():
    # A required id present but still TBD (value=None) is the real-world
    # "missing input" shape (see _tbd() in default_inputs.py) -- run_projection
    # handles this gracefully via its early-return branch. An id absent from
    # the InputSet entirely is a different, pre-existing engine.py edge case
    # (raises KeyError rather than reporting missing_inputs) -- not something
    # this module changes, so it is not exercised here.
    inputs = _inputs_with_placeholders().with_overrides({"loan_amount": None})
    report = suggest_gap_closures(inputs)
    assert report.loan_option is None
    assert report.grant_option is None
