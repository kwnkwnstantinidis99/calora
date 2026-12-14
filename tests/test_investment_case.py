"""Tests for heatpump_model.investment_case: each metric is checked against
an independent hand calculation from the engine's own period records, and
the solvers against the engine itself."""
import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import real_discount_rate, run_projection
from heatpump_model.funding_gap import close_gap_with_loan
from heatpump_model.investment_case import (
    break_even,
    debt_capacity,
    levelized_cost_of_heat,
    payback,
    sources_and_uses,
    tornado,
)


def _inputs():
    base = build_default_inputs().with_overrides({"corporate_overhead": 100_000.0})
    loan = close_gap_with_loan(base).needed_loan_amount
    return base.with_overrides({"loan_amount": round(loan)})


# ---- sources & uses ----------------------------------------------------------
def test_sources_and_uses_balance():
    r = run_projection(_inputs())
    su = sources_and_uses(r)
    assert sum(v for _, v in su.uses) == pytest.approx(su.total_uses, abs=1.0)
    assert su.total_uses == pytest.approx(r.budget.total)
    funded = sum(v for k, v in su.sources if k != "Unfunded")
    assert funded + su.unfunded - su.surplus == pytest.approx(su.total_uses, abs=1.0)


def test_sources_and_uses_shows_shortfall_as_unfunded():
    r = run_projection(_inputs().with_overrides({"loan_amount": 1_000_000.0}))
    su = sources_and_uses(r)
    assert su.unfunded == pytest.approx(r.funding.funding_gap)
    assert ("Unfunded", su.unfunded) in su.sources
    assert su.surplus == 0.0


# ---- payback -----------------------------------------------------------------
def test_payback_matches_cumulative_cash_flow():
    inputs = _inputs()
    r = run_projection(inputs)
    pb = payback(r, r.discount_rate_used)
    flows = [p.unlevered_cash_flow_post_grant for p in r.periods]
    assert pb.cumulative[-1] == pytest.approx(sum(flows))
    assert pb.simple_years is not None
    n = int(pb.simple_years)
    assert pb.cumulative[n] < 0 <= pb.cumulative[n + 1]
    assert pb.discounted_years >= pb.simple_years
    # discounted cumulative at the end equals the post-grant NPV
    assert pb.cumulative_discounted[-1] == pytest.approx(r.project_npv_post_grant, rel=1e-9)


def test_payback_none_when_never_recovered():
    inputs = _inputs().with_overrides({"electricity_price": 5_000.0})
    r = run_projection(inputs)
    pb = payback(r, 0.08)
    assert pb.simple_years is None
    assert "not paid back" in pb.note


# ---- LCOH ----------------------------------------------------------------------
def test_lcoh_components_add_up_and_gas_reference_is_independent():
    inputs = _inputs()
    rate = inputs.require("discount_rate_project")
    r = run_projection(inputs)
    l = levelized_cost_of_heat(r, rate)
    assert sum(v for _, v in l.components_post_grant) == pytest.approx(l.heat_pump_post_grant)
    assert l.heat_pump_pre_grant > l.heat_pump_post_grant  # grant lowers it
    # independent calc of the gas reference from the period records
    act = [p for p in r.periods if p.contract_active]
    pv_heat = sum(p.useful_heat_mwh / (1 + rate) ** p.period for p in act)
    pv_gas = sum(p.baseline_comparable_cost / (1 + rate) ** p.period for p in act)
    assert l.gas_boiler == pytest.approx(pv_gas / pv_heat)
    # electricity component equals price / COP when prices are flat
    flat = inputs.with_overrides({"electricity_price_escalation": 0.0})
    lf = levelized_cost_of_heat(run_projection(flat), rate)
    elec = dict(lf.components_post_grant)["Electricity"]
    assert elec == pytest.approx(inputs.require("electricity_price") / inputs.require("system_cop"), rel=1e-9)


def test_lcoh_rises_with_capex():
    inputs = _inputs()
    rate = inputs.require("discount_rate_project")
    a = levelized_cost_of_heat(run_projection(inputs), rate).heat_pump_pre_grant
    b = levelized_cost_of_heat(run_projection(inputs.with_overrides(
        {"capex_equipment": inputs.require("capex_equipment") * 1.2})), rate).heat_pump_pre_grant
    assert b > a


# ---- debt capacity -------------------------------------------------------------
@pytest.mark.parametrize("method", ["equal_principal", "sculpted"])
def test_debt_capacity_is_the_largest_serviceable_loan(method):
    inputs = _inputs().with_overrides({"loan_repayment_method": method, "sculpting_target_dscr": 1.2})
    cap = debt_capacity(inputs, 1.2)
    assert cap.max_loan > 0
    at = run_projection(inputs.with_overrides({"loan_amount": cap.max_loan}))
    assert at.min_dscr >= 1.2 - 1e-9 and at.periods[-1].debt_closing < 1.0
    above = run_projection(inputs.with_overrides({"loan_amount": cap.max_loan + 50_000}))
    assert (above.min_dscr is not None and above.min_dscr < 1.2) or above.periods[-1].debt_closing >= 1.0
    assert cap.headroom == pytest.approx(cap.max_loan - cap.current_loan)


def test_debt_capacity_is_not_capped_at_the_funding_need():
    inputs = _inputs().with_overrides({"loan_repayment_method": "sculpted", "sculpting_target_dscr": 1.2})
    cap = debt_capacity(inputs, 1.2)
    assert cap.max_loan > inputs.require("loan_amount")


# ---- break-even ----------------------------------------------------------------
def test_break_even_finds_npv_zero_cop():
    inputs = _inputs()
    rate = real_discount_rate(inputs)  # IRRs are real

    def npv_at(cop):
        r = run_projection(inputs.with_overrides({"system_cop": cop}))
        return r.project_npv_post_grant

    be = break_even(npv_at, 0.0, 1.0, inputs.require("system_cop"))
    assert be.status == "found"
    assert npv_at(be.value) == pytest.approx(0.0, abs=5_000)
    assert be.value < inputs.require("system_cop")
    # NPV = 0 is the same as IRR = discount rate
    r = run_projection(inputs.with_overrides({"system_cop": be.value}))
    assert r.project_irr_post_grant.value == pytest.approx(rate, abs=1e-3)


def test_break_even_reports_no_crossing():
    be = break_even(lambda x: 10.0 + x, 0.0, 0.0, 5.0)
    assert be.status == "always_above" and be.value is None
    be = break_even(lambda x: -10.0 - x, 0.0, 0.0, 5.0)
    assert be.status == "always_below"
    be = break_even(lambda x: None, 0.0, 0.0, 5.0)
    assert be.status == "not_computable"


# ---- tornado -------------------------------------------------------------------
def test_tornado_sorts_by_swing():
    bars = tornado(lambda k, x: {"a": 1.0, "b": 10.0}[k] * x, [("a", -1, 1), ("b", -1, 1)])
    assert [b.key for b in bars] == ["b", "a"]
    assert bars[0].swing == pytest.approx(20.0)
