import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from examples.example_inputs import build_example_inputs


def test_default_inputs_still_have_real_gaps_and_engine_reports_that_plainly():
    inputs = build_default_inputs()
    missing_ids = [i.id for i in inputs.missing()]
    # The default inputs fill in a full
    # batch, but the inventory still ships with genuine open gaps, not
    # fabricated numbers. loan_tenor_years was set on 2026-09-28 (10 years);
    # corporate_overhead (portfolio-share method still undecided) is now the
    # canonical still-open gap used by this test.
    assert missing_ids
    assert "corporate_overhead" in missing_ids
    result = run_projection(inputs)
    assert result.periods == []
    assert result.errors  # names exactly what's missing, doesn't crash
    assert any("corporate_overhead" in e for e in result.errors)


def test_example_inputs_run_cleanly_end_to_end():
    inputs = build_example_inputs()
    # Inputs that are None by design (e.g. grid_emission_factor_override:
    # empty = use the location-based projection) are not gaps.
    from heatpump_model.engine import NULLABLE_BY_DESIGN
    assert [i.id for i in inputs.missing() if i.id not in NULLABLE_BY_DESIGN] == []
    result = run_projection(inputs)
    assert result.errors == []
    assert len(result.periods) == 16  # period 0..15


def test_funding_sources_equal_uses_by_construction_in_the_example():
    result = run_projection(build_example_inputs())
    assert result.funding.funding_gap == pytest.approx(0.0, abs=1.0)


def test_cash_rolls_forward_period_to_period():
    result = run_projection(build_example_inputs())
    periods = result.periods
    for prev, cur in zip(periods, periods[1:]):
        assert cur.opening_cash == pytest.approx(prev.closing_cash)


def test_debt_rolls_forward_period_to_period():
    result = run_projection(build_example_inputs())
    periods = result.periods
    for p in periods:
        assert p.debt_opening + p.debt_drawdown - p.debt_principal_repayment == pytest.approx(p.debt_closing)
    for prev, cur in zip(periods, periods[1:]):
        assert cur.debt_opening == pytest.approx(prev.debt_closing)


def test_revenue_stops_exactly_at_contract_expiry():
    inputs = build_example_inputs()
    contract_years = int(inputs.require("contract_duration_years"))
    result = run_projection(inputs)
    for p in result.periods:
        if p.period == 0:
            continue
        if p.period <= contract_years:
            assert p.provider_service_revenue > 0
        else:
            assert p.provider_service_revenue == 0.0
            assert p.provider_paid_operating_costs == 0.0


def test_loan_principal_is_never_counted_as_an_operating_expense():
    """EBITDA must be unaffected by principal repayment — only interest
    (via taxable_profit) touches the P&L; principal only appears in the
    financing cash-flow lines."""
    result = run_projection(build_example_inputs())
    p1 = result.periods[1]
    assert p1.ebitda == pytest.approx(
        p1.provider_service_revenue - p1.provider_paid_operating_costs - p1.corporate_overhead
    )


def test_negative_savings_zero_fee_rule_can_be_switched_off():
    base = build_example_inputs()
    # Push electricity price far above baseline fuel cost equivalent so
    # savings_before_fee goes negative for the customer.
    stressed = base.with_overrides({"electricity_price": 20000.0, "zero_fee_on_negative_savings": 0})
    result = run_projection(stressed)
    p1 = result.periods[1]
    assert p1.savings_before_fee < 0
    assert p1.provider_service_revenue < 0  # zero-fee rule off -> a negative fee is allowed through

    stressed_zero_fee = base.with_overrides({"electricity_price": 20000.0, "zero_fee_on_negative_savings": 1})
    result2 = run_projection(stressed_zero_fee)
    p1b = result2.periods[1]
    assert p1b.savings_before_fee < 0
    assert p1b.provider_service_revenue == 0.0


def test_grant_not_included_unless_expected():
    base = build_example_inputs()
    not_expected = base.with_overrides({"grant_expected": 0})
    result = run_projection(not_expected)
    assert result.funding.grant_receipt == 0.0
    # funding gap now widens by the grant amount that's no longer counted
    base_result = run_projection(base)
    expected_gap = base_result.funding.funding_gap + base_result.grant.expected_cash
    assert result.funding.funding_gap == pytest.approx(expected_gap, abs=1.0)


def test_dscr_not_applicable_outside_debt_service_periods():
    result = run_projection(build_example_inputs())
    tenor = 10
    for p in result.periods:
        if p.period == 0 or p.period > tenor:
            assert p.dscr is None
        else:
            assert p.dscr is not None


def test_whole_period_dscr_is_aggregate_not_a_per_year_average():
    """The headline DSCR figure is one number for the whole debt-service
    period -- sum(CFADS) / sum(total_debt_service) across every period debt
    service actually applies to -- not a year-by-year table and not a simple
    arithmetic mean of the yearly ratios (those two are NOT the same number
    in general, since a plain average weights every year equally regardless
    of how much cash it actually represents)."""
    result = run_projection(build_example_inputs())
    tenor = 10
    applicable_periods = [p for p in result.periods if p.dscr is not None]
    assert applicable_periods  # sanity: the example does have debt service
    expected = (
        sum(p.cfads for p in applicable_periods)
        / sum(p.total_debt_service for p in applicable_periods)
    )
    assert result.whole_period_dscr == pytest.approx(expected)
    # and it must differ from a naive average-of-ratios in this example,
    # proving the two are genuinely different calculations
    naive_average = sum(p.dscr for p in applicable_periods) / len(applicable_periods)
    assert result.whole_period_dscr != pytest.approx(naive_average, rel=1e-6)


def test_commissioning_year_dscr_is_reported_but_not_covenant_tested():
    """Changed 2026-12-14: debt service paid during commissioning (before any
    revenue) now gets a DSCR like any other year -- negative or low by
    construction -- and enters min_dscr_all and avg_dscr. The covenant view
    (min_dscr, covenant breaches) still covers operating years only."""
    inputs = build_example_inputs().with_overrides({"commissioning_delay_months": 12})
    result = run_projection(inputs)
    delay_period = result.periods[1]
    assert delay_period.is_operating is False
    assert delay_period.total_debt_service > 0
    assert delay_period.dscr is not None and delay_period.dscr < 1.0
    assert result.min_dscr_all == pytest.approx(delay_period.dscr)
    assert result.min_dscr_all_period == 1
    # covenant view unchanged: commissioning year excluded
    assert result.min_dscr_period != 1 and result.min_dscr > 0
    assert 1 not in result.covenant_breach_periods
    yearly = [p.dscr for p in result.periods if p.dscr is not None]
    assert result.avg_dscr == pytest.approx(sum(yearly) / len(yearly))
    assert result.avg_dscr < result.avg_dscr_operating
    assert any("before any revenue" in w for w in result.warnings)


def test_declining_balance_depreciation_shrinks_and_fully_clears_at_disposal():
    # Nominal mechanics: no inflation, grant not deducted from the base.
    base = build_example_inputs().with_overrides({"inflation_rate": 0.0, "grant_tax_treatment": "exempt"})
    depreciable_base = (
        base.require("capex_equipment") + base.require("capex_installation_integration")
        + base.require("capex_one_time_project_costs")
    ) * (1 + base.require("contingency_rate"))
    result = run_projection(base)
    horizon = int(base.require("analysis_horizon_years"))

    dep_by_period = {p.period: p.depreciation for p in result.periods}
    assert dep_by_period[1] > dep_by_period[5] > 0
    rate = base.require("depreciation_declining_rate")
    assert dep_by_period[1] == pytest.approx(depreciable_base * rate, rel=1e-6)
    remaining_after_1 = depreciable_base - dep_by_period[1]
    assert dep_by_period[2] == pytest.approx(remaining_after_1 * rate, rel=1e-6)
    total_dep = sum(dep_by_period[n] for n in range(1, horizon + 1))
    assert total_dep == pytest.approx(depreciable_base, rel=1e-6)
    assert not any("un-depreciated book value" in w for w in result.warnings)


def test_straight_line_depreciation_still_works_when_selected():
    base = build_example_inputs().with_overrides({"inflation_rate": 0.0, "grant_tax_treatment": "exempt"})
    stressed = base.with_overrides({
        "depreciation_method": "straight_line",
        "depreciation_years": 10,
    })
    result = run_projection(stressed)
    assert result.errors == []
    depreciable_base = (
        base.require("capex_equipment") + base.require("capex_installation_integration")
        + base.require("capex_one_time_project_costs")
    ) * (1 + base.require("contingency_rate"))
    expected_annual = depreciable_base / 10
    dep_by_period = {p.period: p.depreciation for p in result.periods}
    assert dep_by_period[1] == pytest.approx(expected_annual, rel=1e-6)
    assert dep_by_period[10] == pytest.approx(expected_annual, rel=1e-6)
    assert dep_by_period[11] == 0.0


def test_savings_share_tier_switches_after_tier1_years_in_full_projection():
    # full_indexation: the fee base equals the actual saving, so revenue / saving
    # is exactly the tier share (other deal bases split the two on purpose).
    result = run_projection(build_example_inputs().with_overrides({"baseline_price_basis": "full_indexation"}))
    tier1_years = 6
    for p in result.periods:
        if p.period == 0 or not p.contract_active or p.savings_before_fee is None or p.savings_before_fee <= 0:
            continue
        implied_share = p.provider_service_revenue / p.savings_before_fee
        expected_share = 0.95 if p.period <= tier1_years else 0.55
        assert implied_share == pytest.approx(expected_share, rel=1e-6)



def _example_with(**overrides):
    import dataclasses
    from heatpump_model.schema import InputSet
    base = build_example_inputs()
    ids = {i.id for i in base}
    extra = [i for i in build_default_inputs() if i.id in overrides and i.id not in ids]
    inputs = InputSet(list(base) + extra)
    return inputs.with_overrides(overrides)


def test_dscr_covenant_breaches_are_reported():
    inputs = _example_with(dscr_covenant=99.0)
    result = run_projection(inputs)
    assert result.dscr_covenant == 99.0
    operating_with_ds = [p.period for p in result.periods if p.dscr is not None]
    assert operating_with_ds
    assert result.covenant_breach_periods == operating_with_ds
    assert any("covenant" in w for w in result.warnings)


def test_grant_covers_contingency_switch_adds_contingency_to_eligible_base():
    from heatpump_model.investment import compute_grant
    g_off = compute_grant(_example_with(grant_covers_contingency=0), contingency=1000.0)
    g_on = compute_grant(_example_with(grant_covers_contingency=1), contingency=1000.0)
    assert g_on.eligible_cost == g_off.eligible_cost + 1000.0


def test_sculpted_repayment_hits_target_and_clears_loan():
    import dataclasses
    from heatpump_model.schema import InputSet
    inputs = build_default_inputs().with_overrides(
        {"corporate_overhead": 100000.0, "loan_repayment_method": "sculpted"})
    r = run_projection(inputs)
    assert r.errors == []
    target = inputs.value("sculpting_target_dscr")
    op = [p for p in r.periods if p.is_operating and p.total_debt_service > 0]
    # every operating year before maturity is sized exactly at the target
    for p in op:
        if p.debt_closing > 1.0:
            assert abs(p.dscr - target) < 1e-6
    # loan fully repaid by the end of the tenor
    tenor = int(inputs.value("loan_tenor_years"))
    assert r.periods[tenor].debt_closing < 1.0
    # no cash debt service during commissioning (interest capitalised)
    p1 = r.periods[1]
    assert not p1.is_operating and p1.total_debt_service == 0.0
    assert p1.debt_closing > p1.debt_opening
    # roll-forward holds every period
    for p in r.periods[1:]:
        assert abs(p.debt_opening - p.debt_principal_repayment - p.debt_closing) < 1e-6


def test_equal_principal_is_still_the_default():
    inputs = build_default_inputs().with_overrides({"corporate_overhead": 100000.0})
    r = run_projection(inputs)
    op = [p for p in r.periods if p.debt_principal_repayment > 0]
    assert len({round(p.debt_principal_repayment, 2) for p in op}) == 1


def test_payroll_starts_with_revenue_and_escalates():
    inputs = build_default_inputs().with_overrides(
        {"corporate_overhead": 100000.0, "payroll_annual": 500000.0, "payroll_escalation": 0.02})
    r = run_projection(inputs)
    assert r.errors == []
    p1 = r.periods[1]
    assert not p1.is_operating and p1.payroll == 0.0
    ops = [p for p in r.periods if p.contract_active]
    assert abs(ops[0].payroll - 500000.0) < 1e-6
    assert abs(ops[1].payroll - 510000.0) < 1e-6
    base = run_projection(build_default_inputs().with_overrides({"corporate_overhead": 100000.0}))
    assert abs((base.periods[2].ebitda - ops[0].ebitda) - 500000.0) < 1e-6
