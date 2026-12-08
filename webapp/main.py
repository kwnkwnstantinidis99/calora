"""FastAPI application: authentication, model API, scenarios, admin."""
from __future__ import annotations

import os

import threading
import traceback
from datetime import datetime, timezone
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
import re
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import crm as crmlib
from . import market_service as mks
from . import model_service as ms
from .config import Settings, load_settings
from .market import AREAS, MarketDataError, MarketStore, TariffStore
from .db import Database
from .security import (ROLES, SESSION_COOKIE, LoginThrottle, SessionSigner, burn_time,
                       hash_password, verify_password)

STATIC_DIR = Path(__file__).resolve().parent / "static"

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
       "base-uri 'self'; form-action 'self'")


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------
class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class RunBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    size_loan_to_gap: bool = True


class SensitivityBody(RunBody):
    variable: str = Field(max_length=80)
    values: List[float] = Field(min_length=1, max_length=ms.MAX_GRID_POINTS)


class GrantGridBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    rates: List[float] = Field(default_factory=lambda: [0.0, 0.4, 0.45, 0.5, 0.55, 0.6], max_length=11)


class NoGrantBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    contract_years: List[float] = Field(default_factory=lambda: [10, 12, 15], min_length=1, max_length=8)
    tenor_years: List[float] = Field(default_factory=lambda: [10, 12, 15], min_length=1, max_length=8)
    tier1_years: List[float] = Field(default_factory=lambda: [5, 7, 8, 9], min_length=1, max_length=8)
    tier2_shares: List[float] = Field(default_factory=lambda: [0.5, 0.55], min_length=1, max_length=4)


class TornadoBody(RunBody):
    swing: float = Field(default=0.15, ge=0.01, le=0.5)
    metric: str = Field(default="npv", max_length=20)


class ScenarioBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    shared: bool = False
    overrides: Dict[str, Any] = Field(default_factory=dict)
    size_loan_to_gap: bool = True
    folder: str = Field(default="", max_length=80)


class GrantSizeBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    program: str = Field(max_length=40)
    rates: List[float] = Field(default_factory=list, max_length=11)
    sizes_mw: List[float] = Field(default_factory=list, min_length=1, max_length=12)
    capex_curve: List[List[float]] = Field(default_factory=list, max_length=12)


class MonteCarloVariable(BaseModel):
    key: str
    enabled: bool = False
    low: Optional[float] = None
    high: Optional[float] = None
    mode: Optional[float] = None
    source: str = Field("", max_length=80)


class MonteCarloDefaultsBody(BaseModel):
    scenario_id: Optional[int] = None
    overrides: Dict[str, Any] = Field(default_factory=dict)


class MonteCarloBody(MonteCarloDefaultsBody):
    size_loan_to_gap: bool = True
    n_runs: int = 10_000
    seed: Optional[int] = None
    variables: Optional[List[MonteCarloVariable]] = None
    price_correlation: float = Field(default=0.0, ge=-0.99, le=0.99)


class MarketRefreshBody(BaseModel):
    areas: List[Literal["DK1", "DK2"]] = Field(default_factory=lambda: ["DK1", "DK2"], min_length=1, max_length=2)


class BillBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    area: Literal["DK1", "DK2"] = "DK2"
    period: Literal["30d", "12m", "3y", "5y", "model", "custom"] = "12m"
    use: Literal["process", "space"] = "process"
    year: int = Field(default=2026, ge=2025, le=2040)
    rates: Dict[str, Optional[float]] = Field(default_factory=dict)
    spot_price: Optional[float] = Field(default=None, ge=-5000, le=20000)
    gas_price: Optional[float] = Field(default=None, ge=0, le=20000)
    gln: Optional[str] = Field(default=None, max_length=13)
    code: Optional[str] = Field(default=None, max_length=40)


class FlexBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    area: Literal["DK1", "DK2"] = "DK2"
    storage_hours: List[float] = Field(default_factory=lambda: [0, 2, 4, 8, 12, 24], min_length=1, max_length=8)
    gln: Optional[str] = Field(default=None, max_length=13)
    code: Optional[str] = Field(default=None, max_length=40)


class McRangesBody(BaseModel):
    scenario_id: Optional[int] = None
    overrides: Dict[str, Any] = Field(default_factory=dict)
    area: Literal["DK1", "DK2"] = "DK2"
    window: Literal[3, 5] = 5


class GrantCheckBody(BaseModel):
    overrides: Dict[str, Any] = Field(default_factory=dict)
    enterprise: Literal["small", "medium", "large"] = "large"
    category: str = Field(default="heat_pump", max_length=40)


class ProjectBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    company: str = Field(default="", max_length=120)
    cvr: str = Field(default="", max_length=20)
    site: str = Field(default="", max_length=120)
    contact_name: str = Field(default="", max_length=120)
    contact_email: str = Field(default="", max_length=254)
    contact_phone: str = Field(default="", max_length=40)
    stage: str = Field(default="lead", max_length=20)
    size_kw: Optional[float] = Field(default=None, ge=0, le=1_000_000)
    annual_gas_mwh: Optional[float] = Field(default=None, ge=0, le=100_000_000)
    next_step: str = Field(default="", max_length=300)
    next_date: str = Field(default="", max_length=10)
    notes: str = Field(default="", max_length=5000)
    checklist: Dict[str, bool] = Field(default_factory=dict)
    scenario_ids: List[int] = Field(default_factory=list, max_length=10)


class CompareBody(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=6)


class NewUserBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=72)
    role: Literal["admin", "analyst", "viewer"] = "viewer"


class UpdateUserBody(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    role: Optional[Literal["admin", "analyst", "viewer"]] = None
    active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=12, max_length=72)


class PasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=12, max_length=72)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------
def create_app(settings: Optional[Settings] = None, database: Optional[Database] = None,
               market_fetcher=None) -> FastAPI:
    settings = settings or load_settings()
    db = database or Database(settings.database_path)
    market_dir = Path(settings.database_path).parent / "market"
    market = MarketStore(market_dir, fetcher=market_fetcher)
    tariffs = TariffStore(market_dir, fetcher=market_fetcher)
    refresh_lock = threading.Lock()
    signer = SessionSigner(settings.secret_key, settings.session_hours * 3600)
    throttle = LoginThrottle(settings.login_attempts_per_window, settings.login_window_seconds)

    if db.count_users() == 0 and settings.admin_email and settings.admin_password:
        db.create_user(settings.admin_email, "Administrator", hash_password(settings.admin_password), "admin")

    # Optional public demo login (read-only viewer), e.g. set by start.sh.
    demo_email, demo_pw = os.environ.get("DEMO_VIEWER_EMAIL"), os.environ.get("DEMO_VIEWER_PASSWORD")
    if demo_email and demo_pw and db.get_user_by_email(demo_email) is None:
        db.create_user(demo_email, "Demo viewer", hash_password(demo_pw), "viewer")

    for preset in ms.PRESET_SCENARIOS:
        ms.build_inputs(preset["overrides"])  # a broken preset fails loudly at start-up
        db.seed_preset_scenario(preset["name"], preset["description"], preset["overrides"],
                                preset["options"], ms.model_version(), folder=preset.get("folder", ""))

    app = FastAPI(title="Calora", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db = db
    app.state.settings = settings
    app.state.market = market

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # State-changing API calls must carry the custom header that only our
        # own front-end sends (cross-site forms cannot set it): CSRF defence
        # in addition to the SameSite=Strict session cookie.
        if request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.headers.get("x-requested-with") != "heatpump-web":
                return JSONResponse({"detail": "Missing request header."}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if settings.cookie_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    # ---- auth dependencies -------------------------------------------------
    def current_user(request: Request) -> Dict[str, Any]:
        token = request.cookies.get(SESSION_COOKIE)
        parsed = signer.loads(token) if token else None
        if not parsed:
            raise HTTPException(401, "Please sign in.")
        uid, epoch = parsed
        row = db.get_user(uid)
        if row is None or not row["active"] or row["session_epoch"] != epoch:
            raise HTTPException(401, "Please sign in.")
        return {"id": row["id"], "email": row["email"], "name": row["name"], "role": row["role"]}

    def require_role(*roles: str):
        def dep(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
            if user["role"] not in roles:
                raise HTTPException(403, "Your role does not allow this action.")
            return user
        return dep

    def _set_session(response: Response, uid: int, epoch: int) -> None:
        response.set_cookie(SESSION_COOKIE, signer.dumps(uid, epoch), max_age=signer.max_age,
                            httponly=True, secure=settings.cookie_secure, samesite="strict", path="/")

    def _validation(e: ms.ValidationError) -> HTTPException:
        return HTTPException(422, {"message": "Some inputs are not valid.", "fields": e.errors})

    # ---- auth routes -------------------------------------------------------
    @app.post("/api/auth/login")
    def login(body: LoginBody, request: Request, response: Response):
        ip = request.client.host if request.client else "unknown"
        if throttle.blocked(ip, body.email):
            raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
        row = db.get_user_by_email(body.email)
        if row is None:
            burn_time()
            ok = False
        else:
            ok = verify_password(body.password, row["password_hash"]) and bool(row["active"])
        if not ok:
            throttle.record_failure(ip, body.email)
            raise HTTPException(401, "E-mail or password is incorrect.")
        throttle.reset(ip, body.email)
        _set_session(response, row["id"], row["session_epoch"])
        return {"id": row["id"], "email": row["email"], "name": row["name"], "role": row["role"]}

    @app.post("/api/auth/logout")
    def logout(response: Response):
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user=Depends(current_user)):
        return user

    @app.post("/api/auth/password")
    def change_password(body: PasswordBody, response: Response, user=Depends(current_user)):
        row = db.get_user(user["id"])
        if not verify_password(body.current_password, row["password_hash"]):
            raise HTTPException(400, "Current password is incorrect.")
        try:
            db.update_user(user["id"], password_hash=hash_password(body.new_password))
        except ValueError as e:
            raise HTTPException(422, str(e))
        row = db.get_user(user["id"])
        _set_session(response, row["id"], row["session_epoch"])
        return {"ok": True}

    # ---- model -------------------------------------------------------------
    @app.get("/api/health")
    def health():
        return {"ok": True, "model_version": ms.model_version()}

    @app.get("/api/inputs")
    def inputs(user=Depends(current_user)):
        # Notes are internal working notes (decisions, open questions); only
        # the people who build scenarios see them. Viewers (bank, customers)
        # get the value, status and source.
        return ms.describe_inputs(include_notes=user["role"] in ("admin", "analyst"))

    @app.post("/api/run")
    def run(body: RunBody, user=Depends(current_user)):
        try:
            return ms.run(body.overrides, body.size_loan_to_gap)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/sensitivity")
    def sensitivity(body: SensitivityBody, user=Depends(current_user)):
        try:
            return ms.sensitivity(body.overrides, body.variable, body.values, body.size_loan_to_gap)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/grant-scenarios")
    def grant_grid(body: GrantGridBody, user=Depends(current_user)):
        try:
            return ms.grant_scenarios(body.overrides, body.rates)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.get("/api/grant-programs")
    def grant_programs(user=Depends(current_user)):
        return ms.grant_programs()

    @app.post("/api/analysis/grant-size")
    def grant_size(body: GrantSizeBody, user=Depends(current_user)):
        try:
            return ms.grant_size_grid(body.overrides, body.program, body.rates, body.sizes_mw,
                                      body.capex_curve or None)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/no-grant")
    def no_grant(body: NoGrantBody, user=Depends(current_user)):
        try:
            return ms.no_grant_grid(body.overrides, body.contract_years, body.tenor_years,
                                    body.tier1_years, body.tier2_shares)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/debt-capacity")
    def debt_capacity(body: RunBody, user=Depends(current_user)):
        try:
            return ms.debt_capacity(body.overrides, body.size_loan_to_gap)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/break-even")
    def break_even(body: RunBody, user=Depends(current_user)):
        try:
            return ms.break_even(body.overrides, body.size_loan_to_gap)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/analysis/tornado")
    def tornado(body: TornadoBody, user=Depends(current_user)):
        try:
            return ms.tornado(body.overrides, body.swing, body.metric, body.size_loan_to_gap)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/grant-check")
    def grant_check(body: GrantCheckBody, user=Depends(current_user)):
        try:
            return ms.grant_check(body.overrides, body.enterprise, body.category)
        except ms.ValidationError as e:
            raise _validation(e)

    # ---- market prices, customer bill, flexibility --------------------------
    def _market_error(e: MarketDataError) -> HTTPException:
        return HTTPException(502, str(e))

    @app.get("/api/market/summary")
    def market_summary(area: str = "DK2", user=Depends(current_user)):
        if area not in AREAS:
            raise HTTPException(422, "area must be DK1 or DK2")
        return market.summary(area)

    # Fetching runs in the background (the first time it loads 5 years and can
    # take longer than a proxy or tunnel lets one request live); the page polls.
    refresh_state: Dict[str, Any] = {"status": "idle"}

    def _refresh_job(areas: List[str]) -> None:
        def say(msg: str) -> None:
            refresh_state["message"] = msg
        try:
            done = market.refresh(areas, progress=say)
            refresh_state.update({"status": "done", "new_records": done, "message": "",
                                  "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        except Exception as e:  # noqa: BLE001 -- always end in a readable state
            traceback.print_exc()
            msg = str(e) if isinstance(e, MarketDataError) else f"{type(e).__name__}: {e}"
            refresh_state.update({"status": "failed", "error": msg, "message": "",
                                  "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        finally:
            refresh_lock.release()

    @app.post("/api/market/refresh", status_code=202)
    def market_refresh(body: MarketRefreshBody, user=Depends(require_role("admin", "analyst"))):
        if not refresh_lock.acquire(blocking=False):
            return {"status": "running"}
        refresh_state.clear()
        refresh_state.update({"status": "running", "message": "Starting…",
                              "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        threading.Thread(target=_refresh_job, args=(list(body.areas),), daemon=True, name="market-refresh").start()
        return {"status": "running"}

    @app.get("/api/market/refresh")
    def market_refresh_status(user=Depends(current_user)):
        return dict(refresh_state)

    @app.get("/api/market/grid-owners")
    def grid_owners(user=Depends(current_user)):
        try:
            return tariffs.grid_owners()
        except MarketDataError as e:
            raise _market_error(e)

    @app.get("/api/market/tariff-codes")
    def tariff_codes(gln: str, user=Depends(current_user)):
        try:
            return tariffs.codes(gln)
        except ValueError as e:
            raise HTTPException(422, str(e))
        except MarketDataError as e:
            raise _market_error(e)

    @app.post("/api/market/bill")
    def market_bill(body: BillBody, user=Depends(current_user)):
        try:
            return mks.customer_bill(market, tariffs, overrides=body.overrides, area=body.area, period=body.period,
                                     use=body.use, year=body.year, rates=body.rates, spot_price=body.spot_price,
                                     gas_price=body.gas_price, gln=body.gln, code=body.code)
        except ms.ValidationError as e:
            raise _validation(e)
        except MarketDataError as e:
            raise _market_error(e)

    @app.post("/api/market/flexibility")
    def market_flexibility(body: FlexBody, user=Depends(current_user)):
        try:
            return mks.flexibility(market, tariffs, overrides=body.overrides, area=body.area,
                                   storage_hours=body.storage_hours, gln=body.gln, code=body.code)
        except ms.ValidationError as e:
            raise _validation(e)
        except MarketDataError as e:
            raise _market_error(e)

    # ---- project pipeline and CRM --------------------------------------------
    # Internal sales data: admins and analysts only (viewers may be banks or customers).
    team = require_role("admin", "analyst")
    result_cache: Dict[Any, Any] = {}

    def _hubspot() -> Optional[crmlib.HubSpot]:
        if not settings.hubspot_token:
            return None
        return crmlib.HubSpot(settings.hubspot_token, settings.hubspot_stage_map)

    def _project_fields(body: ProjectBody, user: Dict[str, Any]) -> Dict[str, Any]:
        errors: Dict[str, str] = {}
        if body.stage not in crmlib.STAGE_KEYS:
            errors["stage"] = "unknown stage"
        bad = [k for k in body.checklist if k not in crmlib.CHECKLIST_KEYS]
        if bad:
            errors["checklist"] = "unknown item(s): " + ", ".join(bad)
        if body.next_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body.next_date):
            errors["next_date"] = "YYYY-MM-DD"
        if body.contact_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", body.contact_email):
            errors["contact_email"] = "not an e-mail address"
        for sid in body.scenario_ids:
            sc = db.get_scenario(sid)
            if sc is None or not _can_view(sc, user):
                errors["scenario_ids"] = f"scenario {sid} not found"
        if errors:
            raise HTTPException(422, {"message": "Some fields are not valid.", "fields": errors})
        d = body.model_dump()
        d["checklist"] = {k: bool(v) for k, v in body.checklist.items() if v}
        d["name"] = d["name"].strip()
        return d

    def _project_results(p: Dict[str, Any], user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Headline results of the project's first linked scenario (cached)."""
        for sid in p["scenario_ids"]:
            sc = db.get_scenario(sid)
            if sc is None or not _can_view(sc, user):
                continue
            key = (sid, sc["updated_at"], ms.model_version())
            if key not in result_cache:
                try:
                    r = ms.run(sc["overrides"], sc["options"].get("size_loan_to_gap", True))
                except ms.ValidationError:
                    r = {"ok": False}
                if not r.get("ok"):
                    result_cache[key] = None
                else:
                    rows = [x for x in r["periods"] if x["contract_active"]]
                    e = r.get("emissions") or {}
                    result_cache[key] = {
                        "scenario_id": sid, "scenario_name": sc["name"], "verdict": r["viability"]["verdict"],
                        "size_kw": float(ms.build_inputs(sc["overrides"]).require("thermal_capacity_kw")),
                        "heat_mwh": r["energy"]["useful_heat_mwh"],
                        "customer_total": sum(x["customer_net_saving"] or 0 for x in rows),
                        "provider_total": sum(x["revenue"] or 0 for x in rows),
                        "co2_total_t": e.get("total_saved_t") if e.get("ok") else None,
                        "irr": r["summary"]["irr_post_grant"], "min_dscr": r["summary"]["min_dscr"]}
            return result_cache[key]
        return None

    def _project_out(p: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        return {**p, "results": _project_results(p, user)}

    def _get_project(pid: int) -> Dict[str, Any]:
        p = db.get_project(pid)
        if p is None:
            raise HTTPException(404, "Project not found.")
        return p

    def _crm_error(e: crmlib.CRMError) -> HTTPException:
        return HTTPException(502, str(e))

    @app.get("/api/pipeline/meta")
    def pipeline_meta(user=Depends(team)):
        return {"stages": [{"key": k, "label": v} for k, v in crmlib.STAGES],
                "checklist": [{"key": k, "label": v} for k, v in crmlib.CHECKLIST],
                "crm": {"configured": bool(settings.hubspot_token), "system": "hubspot" if settings.hubspot_token else None}}

    @app.get("/api/pipeline")
    def pipeline_list(user=Depends(team)):
        return [_project_out(p, user) for p in db.list_projects()]

    @app.post("/api/pipeline", status_code=201)
    def pipeline_create(body: ProjectBody, user=Depends(team)):
        pid = db.create_project(user["id"], _project_fields(body, user))
        return _project_out(db.get_project(pid), user)

    @app.put("/api/pipeline/{pid}")
    def pipeline_update(pid: int, body: ProjectBody, user=Depends(team)):
        _get_project(pid)
        db.update_project(pid, _project_fields(body, user))
        return _project_out(db.get_project(pid), user)

    @app.delete("/api/pipeline/{pid}")
    def pipeline_delete(pid: int, user=Depends(team)):
        p = _get_project(pid)
        if user["role"] != "admin" and p["owner_id"] != user["id"]:
            raise HTTPException(403, "Only the owner or an admin can delete a project.")
        db.delete_project(pid)
        return {"ok": True}

    @app.get("/api/pipeline/export.csv")
    def pipeline_csv(user=Depends(team)):
        projects = db.list_projects()
        text = crmlib.export_csv(projects, {p["id"]: _project_results(p, user) for p in projects})
        return Response(content="\ufeff" + text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="provider_pipeline.csv"'})

    @app.post("/api/crm/check")
    def crm_check(user=Depends(require_role("admin"))):
        hs = _hubspot()
        if hs is None:
            raise HTTPException(400, "No CRM connected: set HUBSPOT_TOKEN on the server.")
        try:
            return hs.check()
        except crmlib.CRMError as e:
            raise _crm_error(e)

    @app.post("/api/pipeline/{pid}/crm-push")
    def pipeline_push(pid: int, user=Depends(team)):
        hs = _hubspot()
        if hs is None:
            raise HTTPException(400, "No CRM connected: set HUBSPOT_TOKEN on the server.")
        p = _get_project(pid)
        try:
            deal = hs.push(p, _project_results(p, user))
        except crmlib.CRMError as e:
            raise _crm_error(e)
        db.set_project_crm(pid, hs.system, deal)
        return _project_out(db.get_project(pid), user)

    @app.post("/api/crm/import")
    def crm_import(user=Depends(team)):
        hs = _hubspot()
        if hs is None:
            raise HTTPException(400, "No CRM connected: set HUBSPOT_TOKEN on the server.")
        try:
            deals = hs.list_deals()
        except crmlib.CRMError as e:
            raise _crm_error(e)
        created = 0
        for d in deals:
            if db.find_project_by_crm(hs.system, d["id"]):
                continue
            pid = db.create_project(user["id"], {"name": d["name"][:120], "company": d["company"][:120], "stage": d["stage"],
                                                 "checklist": {}, "scenario_ids": []})
            db.set_project_crm(pid, hs.system, d["id"])
            created += 1
        return {"ok": True, "deals": len(deals), "created": created}

    # ---- scenarios ---------------------------------------------------------
    def _can_view(s: Dict[str, Any], user: Dict[str, Any]) -> bool:
        return user["role"] == "admin" or s["owner_id"] == user["id"] or s["shared"]

    def _can_edit(s: Dict[str, Any], user: Dict[str, Any]) -> bool:
        return user["role"] == "admin" or (user["role"] == "analyst" and s["owner_id"] == user["id"])

    @app.get("/api/scenarios")
    def list_scenarios(user=Depends(current_user)):
        items = db.list_scenarios(user["id"], include_all=user["role"] == "admin")
        for s in items:
            s["can_edit"] = _can_edit(s, user)
        return items

    @app.post("/api/scenarios", status_code=201)
    def create_scenario(body: ScenarioBody, user=Depends(require_role("admin", "analyst"))):
        try:
            ms.build_inputs(body.overrides)
        except ms.ValidationError as e:
            raise _validation(e)
        sid = db.create_scenario(user["id"], body.name.strip(), body.description.strip(), body.shared,
                                 body.overrides, {"size_loan_to_gap": body.size_loan_to_gap},
                                 ms.model_version(), folder=body.folder.strip())
        return db.get_scenario(sid)

    def _load(sid: int, user: Dict[str, Any]) -> Dict[str, Any]:
        s = db.get_scenario(sid)
        if s is None or not _can_view(s, user):
            raise HTTPException(404, "Scenario not found.")
        return s

    @app.get("/api/scenarios/{sid}")
    def get_scenario(sid: int, user=Depends(current_user)):
        s = _load(sid, user)
        s["can_edit"] = _can_edit(s, user)
        return s

    @app.put("/api/scenarios/{sid}")
    def update_scenario(sid: int, body: ScenarioBody, user=Depends(require_role("admin", "analyst"))):
        s = _load(sid, user)
        if not _can_edit(s, user):
            raise HTTPException(403, "You can only change your own scenarios.")
        try:
            ms.build_inputs(body.overrides)
        except ms.ValidationError as e:
            raise _validation(e)
        db.update_scenario(sid, name=body.name.strip(), description=body.description.strip(), shared=body.shared,
                           overrides=body.overrides, options={"size_loan_to_gap": body.size_loan_to_gap},
                           model_version=ms.model_version(), folder=body.folder.strip())
        return db.get_scenario(sid)

    @app.delete("/api/scenarios/{sid}")
    def delete_scenario(sid: int, user=Depends(require_role("admin", "analyst"))):
        s = _load(sid, user)
        if not _can_edit(s, user):
            raise HTTPException(403, "You can only delete your own scenarios.")
        db.delete_scenario(sid)
        return {"ok": True}

    @app.post("/api/scenarios/compare")
    def compare(body: CompareBody, user=Depends(current_user)):
        out = []
        for sid in body.ids:
            s = _load(sid, user)
            try:
                res = ms.run(s["overrides"], s["options"].get("size_loan_to_gap", True))
            except ms.ValidationError as e:
                res = {"ok": False, "errors": [str(e)]}
            out.append({"id": s["id"], "name": s["name"], "overrides": s["overrides"],
                        "saved_with_model": s["model_version"], "result": res})
        return {"model_version": ms.model_version(), "scenarios": out}

    # ---- Monte Carlo -------------------------------------------------------
    # One job at a time in a background thread (each job may use several
    # processes); progress lives in memory, results in the database.
    mc_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monte-carlo")
    mc_progress: Dict[int, float] = {}
    mc_lock = threading.Lock()
    app.state.mc_pool = mc_pool

    def _mc_source(body: MonteCarloDefaultsBody, user: Dict[str, Any]):
        """(overrides, size_loan_to_gap or None, scenario) for the request."""
        if body.scenario_id is not None:
            s = _load(body.scenario_id, user)
            return s["overrides"], s["options"].get("size_loan_to_gap", True), s
        return body.overrides, None, None

    def _mc_can_view(run: Dict[str, Any], user: Dict[str, Any]) -> bool:
        if user["role"] == "admin" or run["owner_id"] == user["id"]:
            return True
        if run["scenario_id"] is not None:
            s = db.get_scenario(run["scenario_id"])
            return s is not None and _can_view(s, user)
        return False

    def _mc_job(run_id: int, req: Dict[str, Any]) -> None:
        def progress(i: int, n: int) -> None:
            with mc_lock:
                mc_progress[run_id] = i / n
        try:
            result = ms.monte_carlo_run(req, workers=settings.mc_workers, progress=progress)
            db.finish_mc_run(run_id, result=result)
        except Exception as e:  # noqa: BLE001 -- the job must always end in a stored state
            db.finish_mc_run(run_id, error=f"{type(e).__name__}: {e}")
        finally:
            with mc_lock:
                mc_progress.pop(run_id, None)

    def _mc_public(run: Dict[str, Any]) -> Dict[str, Any]:
        with mc_lock:
            prog = mc_progress.get(run["id"])
        out = {k: run.get(k) for k in ("id", "status", "label", "n_runs", "seed", "scenario_id", "scenario_name",
                                       "model_version", "created_at", "finished_at", "error", "result")}
        out["request"] = {k: run["request"].get(k) for k in ("size_loan_to_gap", "variables", "price_correlation")}
        out["progress"] = 1.0 if run["status"] == "done" else (prog or 0.0)
        out["current_model"] = run["model_version"] == ms.model_version()
        return out

    @app.post("/api/monte-carlo/defaults")
    def monte_carlo_defaults(body: MonteCarloDefaultsBody, user=Depends(current_user)):
        overrides, _, _ = _mc_source(body, user)
        try:
            return ms.monte_carlo_defaults(overrides)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/monte-carlo/market-ranges")
    def monte_carlo_market_ranges(body: McRangesBody, user=Depends(current_user)):
        overrides, _, _ = _mc_source(body, user)
        try:
            return mks.mc_ranges(market, overrides=overrides, area=body.area, window=body.window)
        except ms.ValidationError as e:
            raise _validation(e)

    @app.post("/api/monte-carlo", status_code=202)
    def monte_carlo_start(body: MonteCarloBody, user=Depends(current_user)):
        overrides, saved_loan_opt, scenario = _mc_source(body, user)
        size_loan = saved_loan_opt if saved_loan_opt is not None else body.size_loan_to_gap
        variables = [v.model_dump() for v in body.variables] if body.variables is not None else None
        try:
            req = ms.monte_carlo_request(overrides, variables, body.n_runs, body.seed, size_loan, body.price_correlation)
        except ms.ValidationError as e:
            raise _validation(e)
        sid = scenario["id"] if scenario else None
        label = scenario["name"] if scenario else "Current inputs"
        stored_request = {"overrides": overrides, "size_loan_to_gap": size_loan,
                          "variables": [asdict(s) for s in req["specs"]], "price_correlation": req["price_correlation"]}
        if body.seed is not None:  # unseeded runs are new draws by definition: never served from cache
            mine = db.find_mc_run(req["cache_key"], owner_id=user["id"], scenario_id=sid, statuses=("done", "running"))
            if mine is not None:
                return {"run_id": mine["id"], "status": mine["status"], "cached": True}
            other = db.find_mc_run(req["cache_key"])
            if other is not None:
                rid = db.create_mc_run(cache_key=req["cache_key"], owner_id=user["id"], scenario_id=sid, label=label,
                                       n_runs=req["n_runs"], seed=req["seed"], request=stored_request,
                                       model_version=ms.model_version(), status="done", result=other["result"])
                return {"run_id": rid, "status": "done", "cached": True}
        rid = db.create_mc_run(cache_key=req["cache_key"], owner_id=user["id"], scenario_id=sid, label=label,
                               n_runs=req["n_runs"], seed=req["seed"], request=stored_request,
                               model_version=ms.model_version())
        with mc_lock:
            mc_progress[rid] = 0.0
        mc_pool.submit(_mc_job, rid, req)
        return {"run_id": rid, "status": "running", "cached": False}

    @app.get("/api/monte-carlo/{run_id}")
    def monte_carlo_get(run_id: int, user=Depends(current_user)):
        run = db.get_mc_run(run_id)
        if run is None or not _mc_can_view(run, user):
            raise HTTPException(404, "Monte Carlo run not found.")
        return _mc_public(run)

    @app.get("/api/monte-carlo")
    def monte_carlo_list(scenario_id: Optional[int] = None, user=Depends(current_user)):
        if scenario_id is not None:
            _load(scenario_id, user)
        runs = db.list_mc_runs(scenario_id=scenario_id, owner_id=user["id"], include_all=user["role"] == "admin")
        out = []
        for r in runs:
            p = _mc_public(r)
            summ = (p.pop("result") or {}).get("summary") or {}
            p["headline"] = {"npv_mean": (summ.get("npv_post_grant") or {}).get("mean"),
                             "p_npv_positive": summ.get("p_npv_positive"),
                             "p_both_tests": summ.get("p_both_tests")}
            out.append(p)
        return out

    # ---- admin -------------------------------------------------------------
    @app.get("/api/admin/users")
    def users(user=Depends(require_role("admin"))):
        return db.list_users()

    @app.post("/api/admin/users", status_code=201)
    def add_user(body: NewUserBody, user=Depends(require_role("admin"))):
        if db.get_user_by_email(body.email):
            raise HTTPException(409, "A user with that e-mail already exists.")
        try:
            uid = db.create_user(body.email, body.name, hash_password(body.password), body.role)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"id": uid}

    @app.patch("/api/admin/users/{uid}")
    def edit_user(uid: int, body: UpdateUserBody, user=Depends(require_role("admin"))):
        if db.get_user(uid) is None:
            raise HTTPException(404, "User not found.")
        if uid == user["id"] and (body.active is False or (body.role and body.role != "admin")):
            raise HTTPException(400, "You cannot deactivate or demote yourself.")
        try:
            ph = hash_password(body.password) if body.password else None
        except ValueError as e:
            raise HTTPException(422, str(e))
        db.update_user(uid, name=body.name, role=body.role,
                       active=None if body.active is None else int(body.active), password_hash=ph)
        return {"ok": True}

    # ---- pages -------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def index(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        if not token or not signer.loads(token):
            return RedirectResponse("/login", status_code=303)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/login", include_in_schema=False)
    def login_page():
        return FileResponse(STATIC_DIR / "login.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def get_app() -> FastAPI:  # uvicorn --factory webapp.main:get_app
    return create_app()
