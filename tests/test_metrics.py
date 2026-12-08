import pytest

from heatpump_model.metrics import npv, irr, compute_dscr


def test_npv_matches_hand_calculation():
    # -100 now, +110 in one year, at 10% discount -> NPV = 0
    assert npv(0.10, [-100.0, 110.0]) == pytest.approx(0.0, abs=1e-9)


def test_irr_simple_two_period_case():
    result = irr([-100.0, 110.0])
    assert result.value == pytest.approx(0.10, abs=1e-4)
    assert result.explanation is None


def test_irr_undefined_when_no_sign_change():
    result = irr([100.0, 100.0, 100.0])  # all inflows, never negative
    assert result.value is None
    assert "never change sign" in result.explanation


def test_irr_undefined_for_all_zero_cashflows():
    result = irr([0.0, 0.0, 0.0])
    assert result.value is None


def test_irr_finds_root_even_when_bracket_endpoints_share_a_sign():
    # -100, then ten years of +12, then a final -30: raw sum is positive but
    # NPV(-99%) and NPV(1000%) are both negative (the classic case a naive
    # two-endpoint check misses).
    flows = [-100.0] + [12.0] * 10 + [-30.0]
    result = irr(flows)
    assert result.value is not None
    assert npv(result.value, flows) == pytest.approx(0.0, abs=1e-3)


def test_compute_dscr_marks_zero_debt_service_periods_as_not_applicable():
    result = compute_dscr(cfads=[100.0, 200.0, 300.0], total_debt_service=[0.0, 100.0, 150.0])
    assert result.per_period == [None, pytest.approx(2.0), pytest.approx(2.0)]
    assert result.minimum == pytest.approx(2.0)


def test_compute_dscr_no_applicable_periods():
    result = compute_dscr(cfads=[100.0, 200.0], total_debt_service=[0.0, 0.0])
    assert result.minimum is None
    assert "not applicable" in result.explanation
