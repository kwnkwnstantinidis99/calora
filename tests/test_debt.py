import pytest

from heatpump_model.debt import build_debt_schedule


def test_roll_forward_invariant_holds_every_period():
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=5, horizon_years=8,
    )
    for p in schedule:
        assert p.opening_debt + p.drawdown - p.principal_repayment == pytest.approx(p.closing_debt)


def test_principal_sums_to_loan_amount():
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=5, horizon_years=8,
    )
    assert sum(p.principal_repayment for p in schedule) == pytest.approx(1_000_000.0)
    assert schedule[-1].closing_debt == pytest.approx(0.0)
    # fully repaid by the end of the tenor — nothing left outstanding afterwards
    for p in schedule:
        if p.period > 5:
            assert p.closing_debt == pytest.approx(0.0)


def test_drawdown_period_charges_no_interest():
    """The drawdown period is a point in time, not a year of accrual — interest
    starts from the following period, otherwise the first year would be
    double-counted (charged once in the drawdown period, once in period 1)."""
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=5, horizon_years=5,
    )
    assert schedule[0].interest == 0.0
    assert schedule[0].closing_debt == pytest.approx(1_000_000.0)
    assert schedule[1].interest == pytest.approx(1_000_000.0 * 0.05)


def test_zero_interest_loan():
    schedule = build_debt_schedule(
        loan_amount=500_000.0, interest_rate=0.0, tenor_years=5, horizon_years=5,
    )
    assert all(p.interest == 0.0 for p in schedule)
    assert sum(p.principal_repayment for p in schedule) == pytest.approx(500_000.0)
    assert schedule[-1].closing_debt == pytest.approx(0.0)


def test_grace_period_defers_principal_but_not_interest():
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=5, horizon_years=5,
        grace_period_years=2,
    )
    # periods 1 and 2 are within the grace period: no principal, but interest
    # keeps accruing on the full outstanding balance.
    assert schedule[1].principal_repayment == 0.0
    assert schedule[2].principal_repayment == 0.0
    assert schedule[1].interest == pytest.approx(1_000_000.0 * 0.05)
    assert schedule[2].interest == pytest.approx(1_000_000.0 * 0.05)
    # remaining 3 years amortise the full balance
    assert schedule[3].principal_repayment == pytest.approx(1_000_000.0 / 3)
    assert schedule[-1].closing_debt == pytest.approx(0.0, abs=1e-6)


def test_balloon_payment_due_in_final_amortising_year():
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=5, horizon_years=5,
        balloon_payment=200_000.0,
    )
    amortising = 1_000_000.0 - 200_000.0
    for p in schedule[1:5]:
        assert p.principal_repayment == pytest.approx(amortising / 5)
    assert schedule[5].principal_repayment == pytest.approx(amortising / 5 + 200_000.0)
    assert schedule[-1].closing_debt == pytest.approx(0.0, abs=1e-6)


def test_drawdown_can_be_delayed_to_a_later_period():
    schedule = build_debt_schedule(
        loan_amount=1_000_000.0, interest_rate=0.05, tenor_years=3, horizon_years=6,
        drawdown_period=2,
    )
    assert schedule[0].closing_debt == 0.0
    assert schedule[1].closing_debt == 0.0
    assert schedule[2].drawdown == pytest.approx(1_000_000.0)
    assert schedule[2].interest == 0.0
    assert schedule[3].interest == pytest.approx(1_000_000.0 * 0.05)
    assert schedule[5].closing_debt == pytest.approx(0.0, abs=1e-6)  # tenor 3 -> repaid by period 2+3=5
