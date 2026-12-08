"""Market prices, customer bill, flexibility, market-based Monte Carlo ranges
and the grant check. Energi Data Service is replaced by a fake that answers
in the same record format, so the tests run offline."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest

from webapp import bill as bl
from webapp import market_service as mks
from webapp import model_service as ms
from webapp.flexibility import cheapest_cost, flexibility_table
from webapp.market import (MarketStore, TariffStore, correlation, monthly_means, percentile, rolling_annual,
                           tariff_hourly)
from webapp.tests.test_api import ADMIN, ANALYST, H, VIEWER, _client, _settings

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
GLN = "5790000000001"


def _spot(t: datetime, area: str) -> float:
    base = 600.0 if area == "DK2" else 560.0
    seasonal = 150.0 * math.cos(2 * math.pi * (t.timetuple().tm_yday - 15) / 365.0)
    daily = 200.0 * math.sin(2 * math.pi * (t.hour - 6) / 24.0)
    return base + seasonal + daily


def _gas(d: date) -> float:  # DKK/kWh
    return 0.45 + 0.08 * math.cos(2 * math.pi * (d.timetuple().tm_yday - 15) / 365.0)


class FakeEDS:
    def __init__(self):
        self.calls = []

    def __call__(self, dataset, params):
        self.calls.append((dataset, dict(params)))
        limit, offset = int(params["limit"]), int(params["offset"])
        recs = self._records(dataset, params)
        return {"total": len(recs), "records": recs[offset:offset + limit]}

    def _records(self, dataset, p):
        if dataset in ("Elspotprices", "DayAheadPrices"):
            area = "DK1" if "DK1" in p["filter"] else "DK2"
            t = datetime.fromisoformat(p["start"]).replace(tzinfo=timezone.utc)
            end = datetime.fromisoformat(p["end"]).replace(tzinfo=timezone.utc)
            end = min(end, NOW + timedelta(hours=12))
            step = timedelta(hours=1) if dataset == "Elspotprices" else timedelta(minutes=15)
            out = []
            while t < end:
                if dataset == "Elspotprices":
                    out.append({"HourUTC": t.strftime("%Y-%m-%dT%H:%M:%S"), "SpotPriceDKK": _spot(t, area), "SpotPriceEUR": None})
                else:
                    out.append({"TimeUTC": t.strftime("%Y-%m-%dT%H:%M:%S"), "DayAheadPriceDKK": _spot(t, area)})
                t += step
            return out
        if dataset == "GasDailyBalancingPrice":
            d = date.fromisoformat(p["start"][:10])
            end = min(date.fromisoformat(p["end"][:10]), NOW.date())
            out = []
            while d <= end:
                out.append({"GasDay": d.isoformat() + "T00:00:00", "NeutralGasPriceDKK_kWh": _gas(d)})
                d += timedelta(days=1)
            return out
        if dataset == "DatahubPricelist":
            if "GLN_Number" in p["filter"]:
                low = {f"Price{i}": 0.05 for i in range(1, 25)}
                peak = dict(low, **{f"Price{i}": 0.30 for i in range(18, 22)})
                return [
                    {"ChargeTypeCode": "TOU_C", "Note": "Nettarif C", "Description": "", "ValidFrom": "2026-04-01T00:00:00",
                     "ValidTo": None, **peak},
                    {"ChargeTypeCode": "TOU_C", "Note": "Nettarif C", "Description": "", "ValidFrom": "2025-01-01T00:00:00",
                     "ValidTo": "2026-04-01T00:00:00", **peak},
                    {"ChargeTypeCode": "FLAT_B", "Note": "Nettarif B lav", "Description": "", "ValidFrom": "2025-01-01T00:00:00",
                     "ValidTo": None, "Price1": 0.02, **{f"Price{i}": None for i in range(2, 25)}},
                ]
            return [{"ChargeOwner": "Test Elnet A/S", "GLN_Number": GLN}, {"ChargeOwner": "Test Elnet A/S", "GLN_Number": GLN}]
        raise AssertionError(dataset)


@pytest.fixture()
def store(tmp_path):
    fake = FakeEDS()
    m = MarketStore(tmp_path / "market", fetcher=fake, now=lambda: NOW)
    m.refresh(("DK2",), years=4)
    return m


@pytest.fixture()
def tariffs(tmp_path):
    return TariffStore(tmp_path / "market", fetcher=FakeEDS(), now=lambda: NOW)


# ---------------------------------------------------------------------------
# pure statistics
# ---------------------------------------------------------------------------
def test_percentile_and_correlation():
    assert percentile([1, 2, 3, 4, 5], 0.5) == 3
    assert percentile([0, 10], 0.05) == pytest.approx(0.5)
    assert correlation([1, 2, 3, 4], [2, 4, 6, 8]) == pytest.approx(1.0)
    assert correlation([1, 2, 3], [3, 2, 1]) == pytest.approx(-1.0)


def test_rolling_annual_needs_twelve_consecutive_months():
    months = [(f"2025-{m:02d}", float(m), 30) for m in range(1, 13)] + [("2026-01", 13.0, 30)]
    roll = rolling_annual(months)
    assert [m for m, _ in roll] == ["2025-12", "2026-01"]
    assert roll[0][1] == pytest.approx(6.5)
    gap = [x for x in months if x[0] != "2025-06"]
    assert rolling_annual(gap) == []


def test_tariff_hourly_uses_local_time_and_flat_rows():
    rows = [{"ValidFrom": "2026-01-01T00:00:00", "ValidTo": None, "Price1": 0.1,
             **{f"Price{i}": (0.5 if i == 18 else None) for i in range(2, 25)}}]
    # 16:00 UTC in January = 17:00 local = Price18
    t = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)
    assert tariff_hourly(rows, [t, t - timedelta(hours=5)]) == [pytest.approx(500.0), pytest.approx(100.0)]
    assert tariff_hourly(rows, [datetime(2025, 12, 31, 12, tzinfo=timezone.utc)]) == [None]


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------
def test_refresh_merges_spot_and_day_ahead_into_hours(store):
    h = store.electricity("DK2")
    t_old = datetime(2024, 3, 1, 10, tzinfo=timezone.utc)
    t_new = datetime(2026, 3, 1, 10, tzinfo=timezone.utc)  # from 15-minute data
    assert h[t_old] == pytest.approx(_spot(t_old, "DK2"))
    expected = sum(_spot(t_new + timedelta(minutes=15 * k), "DK2") for k in range(4)) / 4
    assert h[t_new] == pytest.approx(expected, abs=1e-3)
    g = store.gas()
    assert g[date(2026, 1, 1)] == pytest.approx(_gas(date(2026, 1, 1)) * 1000, abs=1e-3)


def test_refresh_is_incremental(tmp_path):
    fake = FakeEDS()
    m = MarketStore(tmp_path / "m", fetcher=fake, now=lambda: NOW)
    m.refresh(("DK2",), years=2)
    n_first = len(fake.calls)
    m2 = MarketStore(tmp_path / "m", fetcher=fake, now=lambda: NOW)
    m2.refresh(("DK2",), years=2)
    second = fake.calls[n_first:]
    starts = [datetime.fromisoformat(p["start"][:16]) for d, p in second if d == "DayAheadPrices"]
    assert starts and min(starts) > datetime(2026, 9, 1)  # only the last few days again
    assert len(m2.electricity("DK2")) == len(m.electricity("DK2"))


def test_summary_and_ranges(store):
    s = store.summary("DK2")
    assert s["available"] is True
    assert s["averages"]["12m"]["electricity"] == pytest.approx(600.0, abs=15)
    assert s["averages"]["5y"]["electricity"] is None  # only 4 years loaded
    r = s["ranges"]["3"]
    assert r["electricity"]["delta_low"] <= 0 <= r["electricity"]["delta_high"]
    assert s["daily"] and s["monthly"]
    assert store.summary("DK1")["available"] is False


# ---------------------------------------------------------------------------
# bill
# ---------------------------------------------------------------------------
def test_bill_lines_add_up_and_taxes_follow_use():
    common = dict(heat_mwh=5800, cop=3.5, boiler_efficiency=0.9, thermal_capacity_kw=1000, spot_price=600,
                  gas_price=450, year=2026)
    p = bl.build_bill(**common, use="process")
    s = bl.build_bill(**common, use="space")
    el = p["electricity"]
    assert el["annual"] == pytest.approx(sum(x["annual"] for x in el["items"]))
    assert el["per_mwh"] == pytest.approx(600 + 15 + 43 + 72 + 50 + 4)
    co2_p = next(x for x in p["gas"]["items"] if x["key"] == "gas_co2_tax")["per_mwh"]
    assert co2_p == pytest.approx(1.942 / 11 * 1000 * (1 - 0.4267))
    assert next(x for x in p["gas"]["items"] if x["key"] == "gas_energy_tax")["per_mwh"] == 0
    assert next(x for x in s["gas"]["items"] if x["key"] == "gas_energy_tax")["per_mwh"] == pytest.approx(1383 / 11)
    assert s["gas"]["annual"] > p["gas"]["annual"]
    assert p["saving"] == pytest.approx(p["gas"]["annual"] - p["electricity"]["annual"])
    assert p["tier1"]["provider_fee"] + p["tier1"]["customer_keeps"] == pytest.approx(p["saving"])
    later = bl.build_bill(**dict(common, year=2030), use="process")
    assert next(x for x in later["gas"]["items"] if x["key"] == "gas_co2_tax")["per_mwh"] == pytest.approx(1942 / 11)


def test_bill_backed_out_of_the_model_reproduces_the_model_prices(tmp_path, tariffs):
    empty = MarketStore(tmp_path / "none", fetcher=FakeEDS(), now=lambda: NOW)
    res = mks.customer_bill(empty, tariffs, overrides={}, period="12m", year=2025)
    base = ms.build_inputs({})
    assert res["period"] == "model" and res["warnings"]
    assert res["electricity"]["per_mwh"] == pytest.approx(base.require("electricity_price"))
    assert res["apply"]["baseline_fuel_price"] == pytest.approx(base.require("baseline_fuel_price"), abs=1)


def test_bill_from_market_and_grid_tariff(store, tariffs):
    res = mks.customer_bill(store, tariffs, overrides={}, area="DK2", period="12m", gln=GLN, code="TOU_C")
    assert res["period"] == "12m"
    dso = next(x for x in res["electricity"]["items"] if x["key"] == "el_dso")
    assert 50 < dso["per_mwh"] < 300 and "Test Elnet" in dso["note"]
    assert res["apply"]["electricity_price"] == pytest.approx(round(res["electricity"]["per_mwh"]))
    with pytest.raises(ms.ValidationError):
        mks.customer_bill(store, tariffs, overrides={}, gln=GLN, code="NOPE")


# ---------------------------------------------------------------------------
# flexibility
# ---------------------------------------------------------------------------
def test_cheapest_cost_small_case():
    assert cheapest_cost([10, 1, 10, 1], 1, 2, 1, 1) == pytest.approx(13)
    assert cheapest_cost([10, 1, 10, 1], 1, 2, 0, 1) == pytest.approx(22)


def test_flexibility_saves_more_with_a_bigger_store(store, tariffs):
    t = mks.flexibility(store, tariffs, overrides={}, area="DK2", storage_hours=[0, 4, 12])
    s = [r["saving"] for r in t["rows"]]
    assert s[0] == pytest.approx(0, abs=1e-6) and 0 < s[1] < s[2]
    assert t["rows"][1]["tank_m3"] == pytest.approx(4 * t["demand_mw"] * 1000 / 34.9)
    with_tou = mks.flexibility(store, tariffs, overrides={}, area="DK2", storage_hours=[0, 4], gln=GLN, code="TOU_C")
    assert with_tou["rows"][1]["saving"] > t["rows"][1]["saving"]


def test_flexibility_table_rejects_short_history():
    with pytest.raises(ValueError):
        flexibility_table([1.0] * 100, heat_mwh=1000, capacity_kw=500, cop=3)


# ---------------------------------------------------------------------------
# Monte Carlo ranges and grant check
# ---------------------------------------------------------------------------
def test_mc_ranges_centre_on_model_values(store):
    r = mks.mc_ranges(store, overrides={}, area="DK2", window=3)
    e = r["variables"]["electricity_price"]
    assert e["low"] < e["current"] < e["high"]
    assert e["current"] == ms.build_inputs({}).require("electricity_price")
    assert r["correlation_monthly"] is not None


def test_grant_check_readings():
    r = ms.grant_check({}, "large", "heat_pump")
    ep = next(p for p in r["programmes"] if p["key"] == "erhvervspuljen")
    assert ep["reading_b"]["grant"] >= ep["reading_a"]["grant"]
    assert ep["requested"] == pytest.approx(0.45 * r["eligible_cost"])
    inf = next(p for p in r["programmes"] if p["key"] == "innovation_fund")
    assert inf["eligible"] is False  # the 1.5 MW small case is below EUR 2.5M
    big = ms.grant_check(ms.LARGE_CASE_OVERRIDES, "large", "heat_pump")
    assert next(p for p in big["programmes"] if p["key"] == "innovation_fund")["eligible"] is True
    with pytest.raises(ms.ValidationError):
        ms.grant_check({}, "huge")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@pytest.fixture()
def mapp(tmp_path, monkeypatch):
    from webapp.db import Database
    from webapp.main import create_app
    from webapp.security import hash_password
    import webapp.market as mk
    settings = _settings(tmp_path)
    db = Database(settings.database_path)
    fake = FakeEDS()
    application = create_app(settings, db, market_fetcher=fake)
    application.state.market.now = lambda: NOW
    db.create_user(ANALYST[0], "Analyst", hash_password(ANALYST[1]), "analyst")
    db.create_user(VIEWER[0], "Viewer", hash_password(VIEWER[1]), "viewer")
    return application


def test_market_api_flow(mapp):
    v = _client(mapp, VIEWER)
    assert v.get("/api/market/summary?area=DK2").json()["available"] is False
    assert v.post("/api/market/refresh", json={"areas": ["DK2"]}, headers=H).status_code == 403
    bill = v.post("/api/market/bill", json={"overrides": {}, "period": "12m"}, headers=H).json()
    assert bill["period"] == "model"
    a = _client(mapp, ANALYST)
    r = a.post("/api/market/refresh", json={"areas": ["DK2"]}, headers=H)
    assert r.status_code == 202, r.text
    import time
    for _ in range(200):
        st = a.get("/api/market/refresh").json()
        if st["status"] != "running":
            break
        time.sleep(0.05)
    assert st["status"] == "done", st
    s = v.get("/api/market/summary?area=DK2").json()
    assert s["available"] is True
    bill = v.post("/api/market/bill", json={"overrides": {}, "period": "12m", "use": "space"}, headers=H).json()
    assert bill["period"] == "12m" and bill["use"] == "space"
    assert v.post("/api/market/bill", json={"overrides": {}, "rates": {"bogus": 1}}, headers=H).status_code == 422
    flex = v.post("/api/market/flexibility", json={"overrides": {}, "storage_hours": [0, 4]}, headers=H)
    assert flex.status_code == 200 and len(flex.json()["rows"]) == 2
    mc = v.post("/api/monte-carlo/market-ranges", json={"overrides": {}, "window": 3}, headers=H).json()
    assert "electricity_price" in mc["variables"]
    owners = v.get("/api/market/grid-owners").json()
    assert owners == [{"gln": GLN, "name": "Test Elnet A/S"}]
    codes = v.get("/api/market/tariff-codes?gln=" + GLN).json()
    assert {c["code"] for c in codes} == {"TOU_C", "FLAT_B"}
    assert v.get("/api/market/tariff-codes?gln=abc").status_code == 422
    g = v.post("/api/grant-check", json={"overrides": {}, "enterprise": "medium"}, headers=H).json()
    assert g["ok"] is True


def test_market_api_requires_sign_in(mapp):
    c = _client(mapp)
    assert c.get("/api/market/summary").status_code == 401
    assert c.post("/api/market/bill", json={}, headers=H).status_code == 401


def test_refresh_failure_is_reported(tmp_path):
    from webapp.db import Database
    from webapp.main import create_app
    from webapp.market import MarketDataError
    import time

    def broken(dataset, params):
        raise MarketDataError("Energi Data Service could not be reached for Elspotprices (URLError: test).")
    settings = _settings(tmp_path)
    app = create_app(settings, Database(settings.database_path), market_fetcher=broken)
    adm = _client(app, ADMIN)
    assert adm.post("/api/market/refresh", json={"areas": ["DK1"]}, headers=H).status_code == 202
    for _ in range(100):
        st = adm.get("/api/market/refresh").json()
        if st["status"] != "running":
            break
        time.sleep(0.05)
    assert st["status"] == "failed" and "could not be reached" in st["error"]
