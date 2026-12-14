"""Tests for heatpump_model.monte_carlo."""
import math

import numpy as np
import pytest

from heatpump_model.default_inputs import build_default_inputs
from heatpump_model.engine import run_projection
from heatpump_model.funding_gap import close_gap_with_loan
from heatpump_model import monte_carlo as mc
from heatpump_model.monte_carlo import VariableSpec


@pytest.fixture(scope="module")
def base():
    # corporate_overhead is deliberately blank in the defaults; fill it the way
    # the website does so the engine can run.
    return build_default_inputs().with_overrides({"corporate_overhead": 100000.0})


def _specs(base, **ranges):
    """All six variables, switched on only where a range is given."""
    out = []
    for key, meta in mc.VARIABLES.items():
        lo, hi = ranges.get(key, (None, None))
        out.append(VariableSpec(key=key, label=meta["label"], distribution=meta["distribution"],
                                low=lo, high=hi, mode=mc.current_value(base, key),
                                enabled=lo is not None, unit=meta["unit"]))
    return out


FULL = dict(electricity_price=(550.0, 850.0), gas_price=(380.0, 560.0), capex=(22.5e6, 27.5e6),
            cop=(2.8, 4.2), useful_heat=(6500.0, 8000.0), grant=(0.30, 0.50))


# --- samplers ---------------------------------------------------------------
@pytest.mark.parametrize("dist", ["normal", "normal_clipped", "triangular", "uniform"])
def test_samplers_finite(dist):
    rng = np.random.default_rng(1)
    spec = VariableSpec("x", "x", dist, 2.0, 4.0, mode=3.0)
    x = mc.sample(spec, 20_000, rng, centre=3.0)
    assert x.shape == (20_000,)
    assert np.all(np.isfinite(x))


def test_uniform_and_triangular_stay_in_bounds():
    rng = np.random.default_rng(2)
    for dist in ("uniform", "triangular"):
        x = mc.sample(VariableSpec("x", "x", dist, 10.0, 20.0, mode=12.0), 50_000, rng, 12.0)
        assert x.min() >= 10.0 and x.max() <= 20.0


def test_triangular_mode_is_clamped_into_range():
    rng = np.random.default_rng(3)
    x = mc.sample(VariableSpec("x", "x", "triangular", 10.0, 20.0, mode=99.0), 1000, rng, 99.0)
    assert x.min() >= 10.0 and x.max() <= 20.0


def test_normal_reads_low_high_as_p5_p95():
    rng = np.random.default_rng(4)
    x = mc.sample(VariableSpec("x", "x", "normal", 80.0, 120.0, mode=100.0), 200_000, rng, 100.0)
    assert np.percentile(x, 5) == pytest.approx(80.0, abs=0.5)
    assert np.percentile(x, 95) == pytest.approx(120.0, abs=0.5)


def test_cop_is_clipped_at_floor():
    rng = np.random.default_rng(5)
    x = mc.sample(VariableSpec("cop", "COP", "normal_clipped", 0.5, 3.5, mode=2.0), 50_000, rng, 2.0)
    assert x.min() >= mc.COP_FLOOR


def test_prices_never_negative():
    rng = np.random.default_rng(6)
    x = mc.sample(VariableSpec("p", "p", "normal", -100.0, 200.0, mode=50.0), 50_000, rng, 50.0)
    assert x.min() >= 0.0


def test_bad_range_rejected():
    with pytest.raises(ValueError):
        mc.sample(VariableSpec("x", "x", "uniform", 5.0, 5.0), 10, np.random.default_rng(0), 5.0)


# --- specs ------------------------------------------------------------------
def test_default_specs_never_invent_ranges(base):
    specs = {s.key: s for s in mc.default_specs(base)}
    assert set(specs) == set(mc.VARIABLES)
    for s in specs.values():
        if s.enabled:
            assert s.low is not None and s.high is not None
            assert s.source != "no range supplied"
        else:
            assert s.low is None and s.high is None
    # Inputs with low/high today (prices, hours, O&M, interest, inflation added 2026-12-14)
    for k in ("cop", "capex", "electricity_price", "gas_price", "useful_heat", "opex", "interest_rate", "inflation"):
        assert specs[k].enabled, k


def test_energy_sale_price_documented_as_not_implemented():
    assert "energy_sale_price" in mc.SPEC_NOT_IMPLEMENTED
    assert "energy_sale_price" not in mc.VARIABLES


# --- loan sizing ------------------------------------------------------------
@pytest.mark.parametrize("ov", [{}, {"grant_rate": 0.3}, {"grant_expected": 0},
                                {"capex_equipment": 14e6, "financing_fees_rate": 0.02}])
def test_closed_form_loan_matches_iteration(base, ov):
    inputs = base.with_overrides(ov) if ov else base
    closed = mc.loan_to_close_gap(inputs)
    iterated = close_gap_with_loan(inputs).needed_loan_amount
    assert closed == pytest.approx(max(0.0, iterated), abs=2.0)
    r = run_projection(inputs.with_overrides({"loan_amount": closed}))
    if closed > 0:
        assert abs(r.funding.funding_gap) <= 2.0


def test_apply_draw_keeps_capex_split_and_ties_eligible_cost(base):
    eq = base.require("capex_equipment"); inst = base.require("capex_installation_integration")
    out = mc.apply_draw(base, {"capex": 30e6})
    assert out.require("capex_equipment") + out.require("capex_installation_integration") == pytest.approx(30e6)
    assert out.require("capex_equipment") / 30e6 == pytest.approx(eq / (eq + inst))


def test_apply_draw_zero_grant_switches_grant_off(base):
    out = mc.apply_draw(base, {"grant": 0.0})
    assert out.value("grant_expected") in (0, False)


# --- full runs --------------------------------------------------------------
def test_smoke_1000_runs(base):
    res = mc.run_monte_carlo(base, n_runs=1000, seed=42, specs=_specs(base, **FULL))
    assert res.n_runs == 1000 and len(res.npv_post_grant) == 1000
    vals = [v for v in res.npv_post_grant if v is not None]
    assert len(vals) == 1000 and all(math.isfinite(v) for v in vals)
    s = res.summary
    assert 0.0 <= s["p_npv_positive"] <= 1.0
    assert 0.0 <= s["p_dscr_meets_covenant"] <= 1.0
    assert 0.0 <= s["p_both_tests"] <= min(s["p_npv_positive"], s["p_dscr_meets_covenant"]) + 1e-12
    st = s["npv_post_grant"]
    assert st["p5"] <= st["median"] <= st["p95"]
    assert sum(s["histogram_npv_post_grant"]["counts"]) == 1000
    assert s["failed_runs"] == 0


def test_same_seed_same_result(base):
    specs = _specs(base, **FULL)
    a = mc.run_monte_carlo(base, n_runs=200, seed=7, specs=specs)
    b = mc.run_monte_carlo(base, n_runs=200, seed=7, specs=specs)
    c = mc.run_monte_carlo(base, n_runs=200, seed=8, specs=specs)
    assert a.npv_post_grant == b.npv_post_grant
    assert a.summary == b.summary
    assert a.npv_post_grant != c.npv_post_grant


def test_parallel_matches_serial(base):
    specs = _specs(base, **FULL)
    serial = mc.run_monte_carlo(base, n_runs=240, seed=11, specs=specs)
    par = mc.run_monte_carlo(base, n_runs=240, seed=11, specs=specs, workers=2)
    assert par.npv_post_grant == serial.npv_post_grant
    assert par.min_dscr == serial.min_dscr


def test_no_usable_variable_gives_base_case(base):
    res = mc.run_monte_carlo(base, n_runs=5, seed=1, specs=_specs(base))
    sized = base.with_overrides({"loan_amount": mc.loan_to_close_gap(base)})
    expected = run_projection(sized).project_npv_post_grant
    assert all(v == pytest.approx(expected) for v in res.npv_post_grant)


def test_cache_key_stable_and_sensitive():
    a = mc.cache_key({"n": 10, "seed": 1, "x": [1, 2]})
    assert a == mc.cache_key({"seed": 1, "x": [1, 2], "n": 10})
    assert a != mc.cache_key({"n": 10, "seed": 2, "x": [1, 2]})


def test_missing_input_runs_are_counted_as_failed():
    res = mc.run_monte_carlo(build_default_inputs(), n_runs=3, seed=1, size_loan_to_gap=False)
    assert res.summary["failed_runs"] == 3
    assert res.summary["p_npv_positive"] is None


def test_input_range_not_used_when_value_overridden_outside_it(base):
    small = base.with_overrides({"capex_equipment": 5.4e6, "capex_installation_integration": 6.1e6})
    specs = {s.key: s for s in mc.default_specs(small)}
    assert not specs["capex"].enabled and specs["capex"].low is None
    assert "does not contain" in specs["capex"].source
    assert specs["cop"].enabled


def test_price_correlation_links_electricity_and_gas():
    base = build_default_inputs()
    specs = [s if s.key not in ("electricity_price", "gas_price") else
             mc.VariableSpec(key=s.key, label=s.label, distribution=s.distribution, low=s.mode * 0.7, high=s.mode * 1.3,
                             mode=s.mode, enabled=True, unit=s.unit, source="test")
             for s in mc.default_specs(base)]
    ind = mc.draw_samples(base, specs, 4000, 3)
    cor = mc.draw_samples(base, specs, 4000, 3, price_correlation=0.8)
    r_ind = np.corrcoef(ind["electricity_price"], ind["gas_price"])[0, 1]
    r_cor = np.corrcoef(cor["electricity_price"], cor["gas_price"])[0, 1]
    assert abs(r_ind) < 0.06 and r_cor == pytest.approx(0.8, abs=0.04)
    # the spread of each price is unchanged
    assert np.std(cor["gas_price"]) == pytest.approx(np.std(ind["gas_price"]), rel=0.08)
    # rho = 0 draws exactly as before
    again = mc.draw_samples(base, specs, 4000, 3, price_correlation=0.0)
    assert np.array_equal(again["gas_price"], ind["gas_price"])
