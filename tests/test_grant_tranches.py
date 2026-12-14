"""Grant paid in tranches (Innovation Fund style) vs one payment."""
import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from heatpump_model.metrics import npv


def _inputs(**ov):
    # inflation 0: the grant is a fixed kroner amount, so with inflation its
    # later tranches are worth less in real terms (tested separately below).
    base = build_default_inputs().with_overrides({"corporate_overhead": 100_000.0, "grant_expected": 1,
                                                 "inflation_rate": 0.0, "grant_tax_treatment": "exempt"})
    return base.with_overrides(ov)


def test_default_is_one_payment_unchanged():
    r = run_projection(_inputs())
    paid = [p.grant_cash_receipt for p in r.periods]
    assert paid[0] == pytest.approx(r.grant.expected_cash) and sum(paid[1:]) == 0


def test_tranches_add_up_and_land_in_the_right_periods():
    r = run_projection(_inputs(grant_upfront_share=0.4, grant_balance_payment_years=3))
    g = r.grant.expected_cash
    paid = [p.grant_cash_receipt for p in r.periods]
    assert sum(paid) == pytest.approx(g)
    assert paid[0] == pytest.approx(0.4 * g)
    first_op = next(p.period for p in r.periods if p.is_operating)
    for k in range(3):
        assert paid[first_op + k] == pytest.approx(0.6 * g / 3)
    assert paid[1:first_op] == [0.0] * (first_op - 1)
    # the funding plan still counts the whole grant; the timing shows up in cash
    assert r.funding.grant_receipt == pytest.approx(g)


def test_later_payment_lowers_npv_by_exactly_the_discounting():
    one = run_projection(_inputs())
    tr = run_projection(_inputs(grant_upfront_share=0.4, grant_balance_payment_years=3))
    rate = _inputs().require("discount_rate_project")
    diff = npv(rate, [p.grant_cash_receipt for p in tr.periods]) - npv(rate, [p.grant_cash_receipt for p in one.periods])
    assert tr.project_npv_post_grant - one.project_npv_post_grant == pytest.approx(diff, abs=1.0)
    assert tr.project_npv_pre_grant == pytest.approx(one.project_npv_pre_grant)


def test_tranches_beyond_horizon_are_flagged():
    r = run_projection(_inputs(grant_upfront_share=0.1, grant_balance_payment_years=20))
    assert any("beyond the analysis horizon" in w for w in r.warnings)


def test_no_grant_expected_means_no_tranches():
    r = run_projection(_inputs(grant_expected=0, grant_upfront_share=0.4))
    assert sum(p.grant_cash_receipt for p in r.periods) == 0


def test_later_tranches_lose_real_value_with_inflation():
    r = run_projection(_inputs(inflation_rate=0.02, grant_upfront_share=0.4, grant_balance_payment_years=3))
    g = r.grant.expected_cash
    first_op = next(p.period for p in r.periods if p.is_operating)
    assert r.periods[0].grant_cash_receipt == pytest.approx(0.4 * g)
    assert r.periods[first_op].grant_cash_receipt == pytest.approx(0.6 * g / 3 / 1.02 ** first_op)
