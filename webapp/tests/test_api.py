"""API tests for the web layer.

Three kinds of checks:
  * parity  — the numbers the website shows are the engine's numbers;
  * security — sign-in, sessions, roles, CSRF header, throttling;
  * behaviour — validation, scenarios, comparison, admin.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from heatpump_model.engine import run_projection
from heatpump_model.funding_gap import close_gap_with_loan
from webapp import model_service as ms
from webapp.config import Settings
from webapp.db import Database
from webapp.main import create_app
from webapp.security import SESSION_COOKIE, hash_password

H = {"X-Requested-With": "heatpump-web"}
ADMIN = ("admin@example.com", "admin-password-123")
ANALYST = ("analyst@example.com", "analyst-password-123")
VIEWER = ("viewer@example.com", "viewer-password-123")


def _settings(tmp_path, **kw):
    base = dict(env="test", secret_key="test-secret-key-not-for-production", database_path=tmp_path / "t.db",
                cookie_secure=False, session_hours=1, admin_email=ADMIN[0], admin_password=ADMIN[1],
                login_attempts_per_window=5, login_window_seconds=60)
    base.update(kw)
    return Settings(**base)


@pytest.fixture()
def app(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.database_path)
    application = create_app(settings, db)
    db.create_user(ANALYST[0], "Analyst", hash_password(ANALYST[1]), "analyst")
    db.create_user(VIEWER[0], "Viewer", hash_password(VIEWER[1]), "viewer")
    return application


def _client(app, who=None) -> TestClient:
    c = TestClient(app)
    if who:
        r = c.post("/api/auth/login", json={"email": who[0], "password": who[1]}, headers=H)
        assert r.status_code == 200, r.text
    return c


# ---------------------------------------------------------------------------
# Parity with the engine
# ---------------------------------------------------------------------------
def _engine_reference(overrides=None, size=True):
    inputs = ms.build_inputs(overrides or {})
    if size:
        inputs = inputs.with_overrides({"loan_amount": max(0.0, round(close_gap_with_loan(inputs).needed_loan_amount, 0))})
    return run_projection(inputs)


@pytest.mark.parametrize("overrides", [
    {},
    {"loan_repayment_method": "sculpted"},
    {"grant_rate": 0.4, "loan_repayment_method": "sculpted"},
    {"system_cop": 2.9, "savings_share_tier2": 0.5},
])
def test_api_numbers_equal_the_engine(app, overrides):
    c = _client(app, VIEWER)
    body = c.post("/api/run", json={"overrides": overrides}, headers=H).json()
    ref = _engine_reference(overrides)
    assert body["ok"] is True
    s = body["summary"]
    assert s["loan"] == pytest.approx(ref.funding.debt_drawdown)
    assert s["grant"] == pytest.approx(ref.funding.grant_receipt)
    assert s["npv_post_grant"] == pytest.approx(ref.project_npv_post_grant)
    assert s["irr_post_grant"] == pytest.approx(ref.project_irr_post_grant.value)
    assert s["min_dscr"] == pytest.approx(ref.min_dscr)
    assert s["covenant_breach_periods"] == ref.covenant_breach_periods
    assert len(body["periods"]) == len(ref.periods)
    for got, p in zip(body["periods"], ref.periods):
        assert got["cfads"] == pytest.approx(p.cfads)
        assert got["debt_service"] == pytest.approx(p.total_debt_service)
        assert got["closing_cash"] == pytest.approx(p.closing_cash)


def test_funding_gap_is_closed_when_sizing_the_loan(app):
    body = _client(app, VIEWER).post("/api/run", json={"overrides": {}}, headers=H).json()
    assert abs(body["summary"]["funding_gap"]) < 2.0


def test_known_base_case_verdicts(app):
    """Guards the headline results of the demonstration cases (4 MW large case and the 1.5 MW small
    case that the website opens on)."""
    c = _client(app, VIEWER)
    mw3 = dict(ms.LARGE_CASE_OVERRIDES)
    base = c.post("/api/run", json={"overrides": mw3}, headers=H).json()
    assert base["viability"]["verdict"] == "Viable"
    assert base["summary"]["loan"] == pytest.approx(18_455_696, rel=0.02)
    nogrant = c.post("/api/run", json={"overrides": {**mw3, "grant_rate": 0.0}}, headers=H).json()
    assert nogrant["viability"]["verdict"] == "Not viable"
    small = c.post("/api/run", json={"overrides": {}}, headers=H).json()
    assert small["viability"]["verdict"] == "Viable"
    assert small["summary"]["loan"] == pytest.approx(8_177_215, rel=0.02)


def test_placeholder_is_flagged_in_the_input_description(app):
    d = _client(app, VIEWER).get("/api/inputs").json()
    flat = {i["id"]: i for g in d["groups"] for i in g["inputs"]}
    assert flat["corporate_overhead"]["placeholder"] is True
    assert flat["baseline_fuel_type"]["spec"]["editable"] is False


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("overrides,field", [
    ({"grant_rate": 1.5}, "grant_rate"),
    ({"system_cop": "abc"}, "system_cop"),
    ({"not_an_input": 1}, "not_an_input"),
    ({"baseline_fuel_type": "coal"}, "baseline_fuel_type"),
    ({"loan_repayment_method": "bullet"}, "loan_repayment_method"),
    ({"loan_grace_period_years": 11, "loan_tenor_years": 10}, "loan_grace_period_years"),
    ({"savings_share_tier1_years": 14}, "savings_share_tier1_years"),
])
def test_invalid_inputs_return_422_with_the_field_named(app, overrides, field):
    r = _client(app, VIEWER).post("/api/run", json={"overrides": overrides}, headers=H)
    assert r.status_code == 422
    assert field in r.json()["detail"]["fields"]


def test_non_finite_numbers_are_rejected(app):
    r = _client(app, VIEWER).post("/api/run", content='{"overrides": {"system_cop": NaN}}',
                                  headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 422


def test_sensitivity_and_grant_grid(app):
    c = _client(app, VIEWER)
    r = c.post("/api/analysis/sensitivity", json={"overrides": {}, "variable": "system_cop",
                                                  "values": [2.8, 3.2, 3.6]}, headers=H)
    assert r.status_code == 200
    pts = r.json()["points"]
    assert [p["value"] for p in pts] == [2.8, 3.2, 3.6]
    assert pts[0]["npv_post_grant"] < pts[-1]["npv_post_grant"]  # higher COP, higher value
    g = c.post("/api/analysis/grant-scenarios", json={"overrides": {}, "rates": [0.0, 0.5]}, headers=H).json()
    assert g["rows"][1]["sculpted"]["min_dscr"] > g["rows"][0]["sculpted"]["min_dscr"]


def test_sensitivity_limits(app):
    c = _client(app, VIEWER)
    too_many = c.post("/api/analysis/sensitivity", json={"variable": "system_cop",
                                                         "values": [3.0] * 42}, headers=H)
    assert too_many.status_code == 422
    bad_var = c.post("/api/analysis/sensitivity", json={"variable": "baseline_fuel_type", "values": [1]}, headers=H)
    assert bad_var.status_code == 422


def test_virtual_capex_total_keeps_the_split(app):
    base = ms.build_inputs({})
    changed = ms._apply_variable(base, "capex_total", 30_000_000)
    eq, inst = changed.require("capex_equipment"), changed.require("capex_installation_integration")
    assert eq + inst == pytest.approx(30_000_000)
    assert eq / (eq + inst) == pytest.approx(base.require("capex_equipment") /
                                             (base.require("capex_equipment") + base.require("capex_installation_integration")))


# ---------------------------------------------------------------------------
# Authentication and security
# ---------------------------------------------------------------------------
def test_everything_but_health_requires_sign_in(app):
    c = _client(app)
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/inputs").status_code == 401
    assert c.post("/api/run", json={}, headers=H).status_code == 401
    assert c.get("/api/scenarios").status_code == 401
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_state_changing_calls_need_the_custom_header(app):
    c = _client(app, VIEWER)
    assert c.post("/api/run", json={}).status_code == 403
    assert c.post("/api/auth/login", json={"email": VIEWER[0], "password": VIEWER[1]}).status_code == 403


def test_wrong_password_and_unknown_user_give_the_same_answer(app):
    c = _client(app)
    a = c.post("/api/auth/login", json={"email": VIEWER[0], "password": "wrong-password-x"}, headers=H)
    b = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-x"}, headers=H)
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_is_throttled(app):
    c = _client(app)
    for _ in range(5):
        c.post("/api/auth/login", json={"email": VIEWER[0], "password": "wrong-password-x"}, headers=H)
    r = c.post("/api/auth/login", json={"email": VIEWER[0], "password": VIEWER[1]}, headers=H)
    assert r.status_code == 429


def test_session_cookie_flags(app):
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"email": VIEWER[0], "password": VIEWER[1]}, headers=H)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_tampered_cookie_is_rejected(app):
    c = _client(app, VIEWER)
    token = c.cookies.get(SESSION_COOKIE)
    c.cookies.set(SESSION_COOKIE, token[:-2] + ("AA" if token[-2:] != "AA" else "BB"))
    assert c.get("/api/auth/me").status_code == 401


def test_security_headers(app):
    r = _client(app).get("/api/health")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


def test_deactivating_a_user_ends_their_session(app):
    admin, viewer = _client(app, ADMIN), _client(app, VIEWER)
    uid = viewer.get("/api/auth/me").json()["id"]
    assert admin.patch(f"/api/admin/users/{uid}", json={"active": False}, headers=H).status_code == 200
    assert viewer.get("/api/auth/me").status_code == 401
    r = _client(app).post("/api/auth/login", json={"email": VIEWER[0], "password": VIEWER[1]}, headers=H)
    assert r.status_code == 401


def test_password_change(app):
    c = _client(app, VIEWER)
    bad = c.post("/api/auth/password", json={"current_password": "nope", "new_password": "a-new-password-456"}, headers=H)
    assert bad.status_code == 400
    ok = c.post("/api/auth/password", json={"current_password": VIEWER[1], "new_password": "a-new-password-456"}, headers=H)
    assert ok.status_code == 200
    assert c.get("/api/auth/me").status_code == 200  # this session was renewed
    again = _client(app).post("/api/auth/login", json={"email": VIEWER[0], "password": "a-new-password-456"}, headers=H)
    assert again.status_code == 200


def test_production_requires_a_secret(monkeypatch):
    from webapp.config import load_settings
    monkeypatch.setenv("ENV", "production")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        load_settings()


# ---------------------------------------------------------------------------
# Roles and scenarios
# ---------------------------------------------------------------------------
def _save(c, name, overrides=None, shared=False):
    return c.post("/api/scenarios", json={"name": name, "overrides": overrides or {}, "shared": shared}, headers=H)


def test_viewer_cannot_save_or_manage_users(app):
    v = _client(app, VIEWER)
    assert _save(v, "x").status_code == 403
    assert v.get("/api/admin/users").status_code == 403


def test_scenario_lifecycle_and_privacy(app):
    a, v, admin = _client(app, ANALYST), _client(app, VIEWER), _client(app, ADMIN)
    private = _save(a, "Private", {"grant_rate": 0.45}).json()
    shared = _save(a, "Shared", {"loan_repayment_method": "sculpted"}, shared=True).json()
    assert private["model_version"] == ms.model_version()

    presets = {p["name"] for p in ms.PRESET_SCENARIOS}
    assert {s["name"] for s in v.get("/api/scenarios").json()} == {"Shared"} | presets
    assert v.get(f"/api/scenarios/{private['id']}").status_code == 404
    assert {s["name"] for s in admin.get("/api/scenarios").json()} == {"Private", "Shared"} | presets

    upd = a.put(f"/api/scenarios/{private['id']}", json={"name": "Private v2", "overrides": {"grant_rate": 0.4}},
                headers=H)
    assert upd.status_code == 200 and upd.json()["overrides"] == {"grant_rate": 0.4}

    cmp_ = v.post("/api/scenarios/compare", json={"ids": [shared["id"]]}, headers=H).json()
    ref = _engine_reference({"loan_repayment_method": "sculpted"})
    assert cmp_["scenarios"][0]["result"]["summary"]["min_dscr"] == pytest.approx(ref.min_dscr)
    assert v.post("/api/scenarios/compare", json={"ids": [private["id"]]}, headers=H).status_code == 404

    assert a.delete(f"/api/scenarios/{private['id']}", headers=H).status_code == 200
    assert a.get(f"/api/scenarios/{private['id']}").status_code == 404


def test_saving_invalid_inputs_is_refused(app):
    r = _save(_client(app, ANALYST), "bad", {"grant_rate": 2})
    assert r.status_code == 422


def test_admin_cannot_lock_themselves_out(app):
    admin = _client(app, ADMIN)
    me = admin.get("/api/auth/me").json()
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"role": "viewer"}, headers=H).status_code == 400
    assert admin.patch(f"/api/admin/users/{me['id']}", json={"active": False}, headers=H).status_code == 400


def test_admin_adds_user_and_duplicates_are_refused(app):
    admin = _client(app, ADMIN)
    body = {"email": "new@example.com", "name": "New", "password": "new-password-123", "role": "viewer"}
    assert admin.post("/api/admin/users", json=body, headers=H).status_code == 201
    assert admin.post("/api/admin/users", json=body, headers=H).status_code == 409
    short = {**body, "email": "short@example.com", "password": "short"}
    assert admin.post("/api/admin/users", json=short, headers=H).status_code == 422


def test_no_absurd_dscr_from_rounding_residuals(app):
    body = _client(app, VIEWER).post("/api/run", json={"overrides": {}}, headers=H).json()
    shown = [p["dscr"] for p in body["periods"] if p["dscr"] is not None]
    assert shown and max(shown) < 100
    for p in body["periods"]:
        if p["debt_service"] < 1:
            assert p["dscr"] is None


def test_internal_notes_are_not_sent_to_viewers(app):
    def notes(who):
        d = _client(app, who).get("/api/inputs").json()
        return [i["notes"] for g in d["groups"] for i in g["inputs"] if i["notes"]]
    assert notes(VIEWER) == []
    assert notes(ANALYST)


def test_warnings_use_the_same_year_labels_as_the_page(app):
    body = _client(app, VIEWER).post("/api/run", json={"overrides": {**ms.LARGE_CASE_OVERRIDES, "grant_rate": 0.0, "gas_price_co2_tax_path": 0}}, headers=H).json()
    # Large case pinned; CO2-tax step-up off (pricing before 2026-10-01) so a Year 1 breach exists to label.
    dscr_w = [w for w in body["warnings"] if "covenant" in w]
    assert dscr_w and "period(s)" not in dscr_w[0] and "Year 1" in dscr_w[0]


def test_no_rounding_only_funding_warning_when_sizing(app):
    c = _client(app, VIEWER)
    for ov in ({}, {"grant_rate": 0.0}, {"grant_rate": 0.4}):
        body = c.post("/api/run", json={"overrides": ov}, headers=H).json()
        assert not [w for w in body["warnings"] if w.startswith(("Funding gap", "Funding surplus"))]


# ---------------------------------------------------------------------------
# No-grant grid and debt capacity
# ---------------------------------------------------------------------------
def test_debt_capacity_meets_the_target_and_reports_the_rest():
    from heatpump_model.funding_gap import max_loan_at_dscr
    inputs = ms.build_inputs({"grant_rate": 0.0, "loan_repayment_method": "sculpted"})
    cap = max_loan_at_dscr(inputs, 1.4)
    assert not cap.covers_full_need
    assert 0 < cap.max_loan < cap.loan_needed_to_close_gap
    assert cap.resulting_min_dscr >= 1.4 - 1e-6
    ref = run_projection(inputs.with_overrides({"loan_amount": cap.max_loan}))
    assert cap.remaining_funding_need == pytest.approx(ref.funding.funding_gap)
    # 20k more loan would break the target
    worse = run_projection(inputs.with_overrides({"loan_amount": cap.max_loan + 20_000}))
    assert worse.min_dscr < 1.4 or worse.periods[-1].debt_closing >= 1.0


def test_debt_capacity_covers_need_when_it_can():
    from heatpump_model.funding_gap import max_loan_at_dscr
    cap = max_loan_at_dscr(ms.build_inputs({**ms.LARGE_CASE_OVERRIDES, "loan_repayment_method": "sculpted"}), 1.4)
    assert cap.covers_full_need and cap.remaining_funding_need == pytest.approx(0, abs=2)


def test_no_grant_grid(app):
    c = _client(app, VIEWER)
    # Pinned to the pricing before 2026-10-01 (CO2-tax step-up off) -- the IRR anchor below.
    r = c.post("/api/analysis/no-grant", json={"overrides": {**ms.LARGE_CASE_OVERRIDES, "gas_price_co2_tax_path": 0}, "contract_years": [10, 15], "tenor_years": [10, 15],
                                               "tier1_years": [5, 9], "tier2_shares": [0.55]}, headers=H)
    assert r.status_code == 200
    body = r.json()
    rows = {(x["contract_years"], x["tenor_years"], x["tier1_years"]): x for x in body["rows"]}
    assert (10, 15, 5) not in rows and body["skipped_longer_tenor"] == 1   # tenor > contract skipped
    base = rows[(10, 10, 5)]
    # the 0% grant case; real IRR since 2026-12-14 (was 4.0% nominal-basis before the
    # real-terms, residual-value and end-of-contract changes)
    assert base["irr"] == pytest.approx(0.0587, abs=0.002)
    assert rows[(15, 15, 9)]["remaining_need"] < rows[(10, 10, 5)]["remaining_need"]
    assert rows[(15, 15, 9)]["irr"] > base["irr"]
    for x in body["rows"]:
        assert x["overrides"]["grant_rate"] == 0.0
        assert x["overrides"]["analysis_horizon_years"] == x["contract_years"] + body["delay_years"]


def test_no_grant_grid_limits(app):
    c = _client(app, VIEWER)
    big = c.post("/api/analysis/no-grant", json={"contract_years": [10, 11, 12, 13, 14, 15, 16, 17], "tenor_years": [5, 6, 7, 8, 9, 10],
                                                 "tier1_years": [3, 4, 5, 6], "tier2_shares": [0.5]}, headers=H)
    assert big.status_code == 422
    bad = c.post("/api/analysis/no-grant", json={"contract_years": [10.5], "tenor_years": [10], "tier1_years": [5], "tier2_shares": [0.5]}, headers=H)
    assert bad.status_code == 422


def test_dev_secret_survives_restart(tmp_path, monkeypatch):
    from webapp.config import load_settings
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "d" / "x.db"))
    assert load_settings().secret_key == load_settings().secret_key


# ---------------------------------------------------------------------------
# Investment case, break-even, tornado
# ---------------------------------------------------------------------------
def test_run_includes_investment_case_matching_the_engine(app):
    c = _client(app, VIEWER)
    body = c.post("/api/run", json={"overrides": {}}, headers=H).json()
    ref = _engine_reference()
    ic = body["investment_case"]
    su = ic["sources_uses"]
    assert su["total_uses"] == pytest.approx(ref.budget.total)
    assert sum(x["value"] for x in su["uses"]) == pytest.approx(ref.budget.total, abs=1.0)
    assert {x["label"] for x in su["sources"]} >= {"Grant", "Loan"}
    assert ic["payback"]["cumulative_discounted"][-1] == pytest.approx(ref.project_npv_post_grant, rel=1e-9)
    assert ic["lcoh"]["heat_pump_post_grant"] < ic["lcoh"]["heat_pump_pre_grant"]
    # customer view: gas bill = heat-pump cost + fee + what the customer keeps
    for p in body["periods"]:
        if p["contract_active"]:
            assert p["baseline_cost"] == pytest.approx(p["hp_cost"] + p["revenue"] + p["customer_net_saving"], abs=1.0)


def test_debt_capacity_endpoint(app):
    c = _client(app, VIEWER)
    r = c.post("/api/analysis/debt-capacity", json={"overrides": {}}, headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    methods = {x["method"]: x for x in d["rows"]}
    assert set(methods) == {"equal_principal", "sculpted"}
    for x in d["rows"]:
        assert x["min_dscr_at_max"] >= d["covenant"] - 1e-9
    assert methods["sculpted"]["max_loan"] >= methods["equal_principal"]["max_loan"]


def test_break_even_endpoint_values_hit_the_target(app):
    c = _client(app, VIEWER)
    r = c.post("/api/analysis/break-even", json={"overrides": {}}, headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    cop = next(x for x in d["rows"] if x["key"] == "system_cop")
    assert cop["npv"]["status"] == "found" and cop["npv"]["value"] < cop["current"]
    at = _engine_reference({"system_cop": cop["npv"]["value"]})
    assert at.project_npv_post_grant == pytest.approx(0.0, abs=50_000)
    rate = next(x for x in d["rows"] if x["key"] == "loan_interest_rate")
    assert rate["npv"]["status"] == "no_effect"  # project NPV is before financing


def test_tornado_endpoint_and_validation(app):
    c = _client(app, VIEWER)
    r = c.post("/api/analysis/tornado", json={"overrides": {}, "metric": "npv", "swing": 0.15}, headers=H)
    assert r.status_code == 200, r.text
    bars = r.json()["bars"]
    assert [b["swing"] for b in bars] == sorted((b["swing"] for b in bars), reverse=True)
    assert r.json()["base"] == pytest.approx(_engine_reference().project_npv_post_grant)
    assert c.post("/api/analysis/tornado", json={"metric": "nope"}, headers=H).status_code == 422
    assert c.post("/api/analysis/tornado", json={"swing": 0.9}, headers=H).status_code == 422


def test_new_endpoints_require_sign_in_and_header(app):
    anon = _client(app)
    for path in ("/api/analysis/debt-capacity", "/api/analysis/break-even", "/api/analysis/tornado"):
        assert anon.post(path, json={}, headers=H).status_code == 401
        assert _client(app, VIEWER).post(path, json={}).status_code == 403


# ---------------------------------------------------------------------------
# Preset scenarios
# ---------------------------------------------------------------------------
def test_small_case_preset_is_seeded_shared_and_runs(app):
    v = _client(app, VIEWER)
    small = next(s for s in v.get("/api/scenarios").json() if s["name"] == "Small case")
    assert small["shared"] and small["model_version"] == ms.model_version()
    r = v.post("/api/run", json={"overrides": small["overrides"], "size_loan_to_gap": True}, headers=H).json()
    s = r["summary"]
    assert s["grant"] == pytest.approx(0.40 * 11_500_000)
    assert s["funding_gap"] == pytest.approx(0.0, abs=5.0)
    assert s["min_dscr"] >= s["dscr_covenant"] and not s["covenant_breach_periods"]
    assert s["irr_post_grant"] > s["discount_rate"] and s["npv_post_grant"] > 0
    assert s["min_cash"] < -3_000_000  # bridge financing until the grant is paid after completion


def test_preset_is_seeded_once_and_deletion_sticks(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.database_path)
    create_app(settings, db)
    admin = db.get_user_by_email(ADMIN[0])
    ids = [s["id"] for s in db.list_scenarios(admin["id"], include_all=True) if s["name"] == "Small case"]
    assert len(ids) == 1
    create_app(settings, db)  # restart: no duplicate
    assert [s["name"] for s in db.list_scenarios(admin["id"], include_all=True)].count("Small case") == 1
    db.delete_scenario(ids[0])
    create_app(settings, db)  # restart after deleting: not re-created
    assert "Small case" not in [s["name"] for s in db.list_scenarios(admin["id"], include_all=True)]


# ---------------------------------------------------------------------------
# Grant programmes x heat-pump size, scenario folders
# ---------------------------------------------------------------------------
def test_grant_programs_endpoint(app):
    v = _client(app, VIEWER)
    p = v.get("/api/grant-programs").json()
    assert set(p["programs"]) == {"erhvervspuljen", "innovation_fund", "none"}
    assert p["programs"]["erhvervspuljen"]["categories"]["conversion"]["rates"]["large"] == 0.40


def test_capex_curve_interpolates_and_extrapolates():
    curve = ms.DEFAULT_CAPEX_CURVE
    assert ms.capex_for_size(1.0, curve) == pytest.approx(8.5e6)
    assert ms.capex_for_size(1.25, curve) == pytest.approx(10e6)     # halfway 1 -> 1.5 MW
    assert ms.capex_for_size(7.0, curve) == pytest.approx(44.5e6)    # 5.5 mDKK/MW beyond 6 MW


def test_grant_size_grid_erhvervspuljen(app):
    v = _client(app, VIEWER)
    res = v.post("/api/analysis/grant-size", json={"program": "erhvervspuljen", "rates": [0.3, 0.45], "sizes_mw": [0.5, 1.5, 4.0]},
                 headers=H).json()
    cell = {(c["mw"], c["rate"]): c for c in res["cells"]}
    # 4 MW: the 2-year payback floor caps the grant below 45%
    four = next(z for z in res["sizes"] if z["mw"] == 4.0)
    assert 0.3 < four["max_rate"] < 0.45 and cell[(4.0, 0.45)]["capped"]
    assert cell[(4.0, 0.45)]["effective_rate"] == pytest.approx(four["max_rate"])
    # 1.5 MW at 45%: passes only with sculpted repayment; 0.5 MW fails the investor test
    assert cell[(1.5, 0.45)]["verdict"] == "pass_sculpted"
    assert cell[(0.5, 0.45)]["verdict"] == "fail_investor"
    # the cell's overrides reproduce its numbers through the normal run endpoint
    c = cell[(1.5, 0.45)]
    r = v.post("/api/run", json={"overrides": c["overrides"], "size_loan_to_gap": True}, headers=H).json()["summary"]
    assert r["irr_post_grant"] == pytest.approx(c["irr"], abs=1e-6) and r["min_dscr"] >= res["covenant"]


def test_grant_size_grid_innovation_fund_band_and_tranches(app):
    v = _client(app, VIEWER)
    res = v.post("/api/analysis/grant-size", json={"program": "innovation_fund", "rates": [0.6], "sizes_mw": [1.0, 4.0]},
                 headers=H).json()
    cell = {c["mw"]: c for c in res["cells"]}
    assert cell[1.0]["verdict"] == "not_eligible"        # 8.5 mDKK is below EUR 2.5M
    assert cell[4.0]["verdict"] == "pass" and cell[4.0]["overrides"]["grant_upfront_share"] == 0.4
    assert cell[4.0]["grant"] == pytest.approx(0.6 * 28_000_000)


def test_grant_size_grid_validation(app):
    v = _client(app, VIEWER)
    assert v.post("/api/analysis/grant-size", json={"program": "nope", "rates": [0.4], "sizes_mw": [1]}, headers=H).status_code == 422
    assert v.post("/api/analysis/grant-size", json={"program": "erhvervspuljen", "rates": [1.5], "sizes_mw": [1]}, headers=H).status_code == 422


def test_scenario_folders(app):
    a = _client(app, ANALYST)
    s = a.post("/api/scenarios", json={"name": "F1", "overrides": {}, "folder": "Erhvervspuljen"}, headers=H).json()
    assert s["folder"] == "Erhvervspuljen"
    upd = a.put(f"/api/scenarios/{s['id']}", json={"name": "F1", "overrides": {}, "folder": "Innovation Fund"}, headers=H).json()
    assert upd["folder"] == "Innovation Fund"
    presets = {p["name"]: p["folder"] for p in ms.PRESET_SCENARIOS}
    listed = {x["name"]: x["folder"] for x in _client(app, VIEWER).get("/api/scenarios").json()}
    assert all(listed[n] == f for n, f in presets.items())


def test_presets_all_run_and_match_their_descriptions(app):
    for p in ms.PRESET_SCENARIOS:
        s = ms.run(p["overrides"], True)["summary"]
        assert s["funding_gap"] == pytest.approx(0.0, abs=5.0), p["name"]
    erh3 = next(p for p in ms.PRESET_SCENARIOS if p["name"].startswith("4 MW, Erhvervspuljen"))
    grid = ms.grant_size_grid({}, "erhvervspuljen", [0.4], [4.0])
    assert erh3["overrides"]["grant_rate"] <= grid["sizes"][0]["max_rate"]  # stays under the payback cap


def test_folder_column_added_to_an_old_database(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript("""CREATE TABLE scenarios (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        owner_id INTEGER NOT NULL, shared INTEGER NOT NULL DEFAULT 0, overrides TEXT NOT NULL, options TEXT NOT NULL,
        model_version TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);""")
    c.execute("INSERT INTO scenarios (name, owner_id, overrides, options, model_version, created_at, updated_at) VALUES ('old', 1, '{}', '{}', 'x', 't', 't')")
    c.commit(); c.close()
    db = Database(path)
    with db.tx() as conn:
        assert conn.execute("SELECT folder FROM scenarios WHERE id = 1").fetchone()[0] == ""


# ---------------------------------------------------------------------------
# Monte Carlo
# ---------------------------------------------------------------------------
def _mc_wait(c, run_id, timeout=60.0):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = c.get(f"/api/monte-carlo/{run_id}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.05)
    raise AssertionError("Monte Carlo job did not finish")


MC_VARS = [{"key": "cop", "enabled": True, "low": 2.8, "high": 4.2},
           {"key": "capex", "enabled": True, "low": 25.2e6, "high": 30.8e6, "mode": 28e6},
           {"key": "gas_price", "enabled": True, "low": 500, "high": 700, "source": "illustrative ±15%"}]


def test_monte_carlo_defaults_switch_on_every_variable_with_a_range(app):
    c = _client(app, VIEWER)
    # Large case pinned: its CAPEX range (25.2-30.8 mDKK) does not contain the small case's 11.5 mDKK.
    d = c.post("/api/monte-carlo/defaults", json={"overrides": dict(ms.LARGE_CASE_OVERRIDES)}, headers=H).json()
    by = {v["key"]: v for v in d["variables"]}
    # Since 2026-12-14 prices, hours, O&M, interest and inflation carry default ranges, so
    # they are on; the grant still has no range and stays off.
    for k in ("cop", "capex", "electricity_price", "gas_price", "useful_heat", "opex", "interest_rate", "inflation"):
        assert by[k]["enabled"], k
    assert not by["grant"]["enabled"] and by["grant"]["low"] is None
    assert "energy_sale_price" in d["not_implemented"]


def test_monte_carlo_job_runs_and_matches_the_module(app):
    from heatpump_model import monte_carlo as mc
    c = _client(app, ANALYST)
    r = c.post("/api/monte-carlo", json={"overrides": {}, "n_runs": 200, "seed": 5, "variables": MC_VARS}, headers=H)
    assert r.status_code == 202, r.text
    run = _mc_wait(c, r.json()["run_id"])
    assert run["status"] == "done" and run["progress"] == 1.0 and run["current_model"]
    s = run["result"]["summary"]
    assert 0 <= s["p_npv_positive"] <= 1 and sum(s["histogram_npv_post_grant"]["counts"]) == 200
    req = ms.monte_carlo_request({}, MC_VARS, 200, 5, True)
    ref = mc.run_monte_carlo(req["inputs"], n_runs=200, seed=5, specs=req["specs"])
    assert s["npv_post_grant"]["mean"] == pytest.approx(ref.summary["npv_post_grant"]["mean"])
    src = {v["key"]: v["source"] for v in run["request"]["variables"]}
    assert src["gas_price"] == "illustrative ±15%"


def test_monte_carlo_cache_and_seed(app):
    c = _client(app, ANALYST)
    body = {"overrides": {}, "n_runs": 100, "seed": 9, "variables": MC_VARS}
    a = c.post("/api/monte-carlo", json=body, headers=H).json()
    _mc_wait(c, a["run_id"])
    b = c.post("/api/monte-carlo", json=body, headers=H).json()
    assert b["cached"] and b["run_id"] == a["run_id"]
    # another user gets the stored result without a rerun
    v = _client(app, VIEWER).post("/api/monte-carlo", json=body, headers=H).json()
    assert v["cached"] and v["status"] == "done" and v["run_id"] != a["run_id"]
    # no seed: a fresh draw with a recorded seed
    u = c.post("/api/monte-carlo", json={**body, "seed": None}, headers=H).json()
    assert not u["cached"]
    assert isinstance(_mc_wait(c, u["run_id"])["seed"], int)


def test_monte_carlo_for_a_saved_scenario_is_stored_with_it(app):
    c = _client(app, ANALYST)
    sid = c.post("/api/scenarios", json={"name": "MC", "overrides": {"grant_rate": 0.4}}, headers=H).json()["id"]
    r = c.post("/api/monte-carlo", json={"scenario_id": sid, "n_runs": 100, "seed": 1, "variables": MC_VARS},
               headers=H).json()
    run = _mc_wait(c, r["run_id"])
    assert run["scenario_id"] == sid and run["scenario_name"] == "MC"
    listed = c.get(f"/api/monte-carlo?scenario_id={sid}").json()
    assert [x["id"] for x in listed] == [r["run_id"]] and listed[0]["headline"]["p_npv_positive"] is not None
    # private scenario: another non-admin user can see neither the scenario's runs nor the run
    v = _client(app, VIEWER)
    assert v.get(f"/api/monte-carlo/{r['run_id']}").status_code == 404
    assert v.get(f"/api/monte-carlo?scenario_id={sid}").status_code == 404
    # deleting the scenario deletes its runs
    c.delete(f"/api/scenarios/{sid}", headers=H)
    assert c.get(f"/api/monte-carlo/{r['run_id']}").status_code == 404


@pytest.mark.parametrize("body,field", [
    ({"n_runs": 10}, "n_runs"),
    ({"n_runs": 100, "variables": [{"key": "cop", "enabled": True, "low": 3.0, "high": 2.0}]}, "cop"),
    ({"n_runs": 100, "variables": [{"key": "gas_price", "enabled": True}]}, "gas_price"),
    ({"n_runs": 100, "variables": [{"key": "energy_sale_price", "enabled": True, "low": 1, "high": 2}]},
     "energy_sale_price"),
    ({"n_runs": 100, "variables": [{"key": k, "enabled": False} for k in
                                   ("cop", "capex", "electricity_price", "gas_price", "useful_heat",
                                    "opex", "interest_rate", "inflation")]},
     "variables"),
])
def test_monte_carlo_validation(app, body, field):
    c = _client(app, VIEWER)
    r = c.post("/api/monte-carlo", json={"overrides": {}, **body}, headers=H)
    assert r.status_code == 422 and field in r.json()["detail"]["fields"], r.text


def test_monte_carlo_requires_sign_in_and_header(app):
    assert _client(app).post("/api/monte-carlo", json={}, headers=H).status_code == 401
    assert _client(app, VIEWER).post("/api/monte-carlo", json={}).status_code == 403


def test_running_mc_jobs_are_marked_failed_after_restart(tmp_path):
    db = Database(tmp_path / "r.db")
    uid = db.create_user("a@b.c", "A", "x", "admin")
    rid = db.create_mc_run(cache_key="k", owner_id=uid, scenario_id=None, label="", n_runs=100, seed=1,
                           request={}, model_version="m")
    db2 = Database(tmp_path / "r.db")
    assert db2.get_mc_run(rid)["status"] == "failed"
