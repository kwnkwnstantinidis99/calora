"""Project pipeline, CSV export and the HubSpot connector (with a fake HubSpot)."""
from __future__ import annotations

import pytest

from webapp import crm as crmlib
from webapp.db import Database
from webapp.main import create_app
from webapp.security import hash_password
from webapp.tests.test_api import ADMIN, ANALYST, H, VIEWER, _client, _settings


class FakeHubSpot:
    def __init__(self):
        self.calls = []
        self.deals = {}
        self.companies = {"77": "Existing Co"}
        self.contacts = {}
        self.next = 100

    def __call__(self, method, url, body, token):
        assert token == "tok"
        path = url.replace(crmlib.HUBSPOT_API, "")
        self.calls.append((method, path, body))
        if path == "/crm/v3/objects/deals?limit=1":
            return 200, {"results": []}
        if method == "POST" and path == "/crm/v3/objects/deals":
            self.next += 1
            self.deals[str(self.next)] = body["properties"]
            return 201, {"id": str(self.next)}
        if method == "PATCH" and path.startswith("/crm/v3/objects/deals/"):
            self.deals[path.rsplit("/", 1)[1]].update(body["properties"])
            return 200, {}
        if path.endswith("/search"):
            obj = path.split("/")[4]
            val = body["filterGroups"][0]["filters"][0]["value"]
            store = self.companies if obj == "companies" else self.contacts
            hit = [k for k, v in store.items() if v == val]
            return 200, {"results": [{"id": hit[0]}] if hit else []}
        if method == "POST" and path in ("/crm/v3/objects/companies", "/crm/v3/objects/contacts"):
            self.next += 1
            store = self.companies if "companies" in path else self.contacts
            store[str(self.next)] = body["properties"].get("name") or body["properties"].get("email")
            return 201, {"id": str(self.next)}
        if method == "PUT" and "/associations/" in path:
            return 200, {}
        if method == "GET" and path.startswith("/crm/v3/objects/deals?limit=100"):
            return 200, {"results": [{"id": "900", "properties": {"dealname": "Dairy plant", "dealstage": "qualifiedtobuy"},
                                      "associations": {"companies": {"results": [{"id": "77"}]}}}]}
        if path == "/crm/v3/objects/companies/batch/read":
            return 200, {"results": [{"id": i["id"], "properties": {"name": self.companies.get(i["id"], "")}} for i in body["inputs"]]}
        return 404, {"message": "unexpected " + method + " " + path}


@pytest.fixture()
def papp(tmp_path, monkeypatch):
    fake = FakeHubSpot()
    monkeypatch.setattr(crmlib, "_http", fake)
    settings = _settings(tmp_path, hubspot_token="tok")
    db = Database(settings.database_path)
    app = create_app(settings, db)
    db.create_user(ANALYST[0], "Analyst", hash_password(ANALYST[1]), "analyst")
    db.create_user(VIEWER[0], "Viewer", hash_password(VIEWER[1]), "viewer")
    app.state.fake_hubspot = fake
    return app


def _project(c, **kw):
    body = {"name": "Nordic Foods heat pump", "company": "Nordic Foods A/S", "contact_name": "Mette Hansen",
            "contact_email": "mette@example.com", "stage": "lead", "checklist": {"gas_use": True}}
    body.update(kw)
    r = c.post("/api/pipeline", json=body, headers=H)
    assert r.status_code == 201, r.text
    return r.json()


def test_viewers_cannot_see_the_pipeline(papp):
    v = _client(papp, VIEWER)
    assert v.get("/api/pipeline").status_code == 403
    assert v.post("/api/pipeline", json={"name": "x"}, headers=H).status_code == 403
    assert _client(papp).get("/api/pipeline").status_code == 401


def test_create_update_link_scenario_and_results(papp):
    a = _client(papp, ANALYST)
    p = _project(a)
    assert p["results"] is None and p["checklist"] == {"gas_use": True}
    sid = next(s["id"] for s in a.get("/api/scenarios").json())
    body = {**{k: p[k] for k in ("name", "company", "contact_name", "contact_email")}, "stage": "feasibility",
            "scenario_ids": [sid], "checklist": {"gas_use": True, "space": True}, "next_step": "Site visit", "next_date": "2026-11-02"}
    r = a.put(f"/api/pipeline/{p['id']}", json=body, headers=H)
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    assert res["scenario_id"] == sid and res["customer_total"] != 0 and res["verdict"] in ("Viable", "Not viable")
    bad = a.put(f"/api/pipeline/{p['id']}", json={**body, "stage": "nope", "checklist": {"x": True}, "next_date": "2/11"}, headers=H)
    assert bad.status_code == 422 and set(bad.json()["detail"]["fields"]) == {"stage", "checklist", "next_date"}
    assert a.put(f"/api/pipeline/{p['id']}", json={**body, "scenario_ids": [99999]}, headers=H).status_code == 422


def test_only_owner_or_admin_deletes(papp):
    a = _client(papp, ANALYST)
    adm = _client(papp, ADMIN)
    p = _project(adm)
    assert a.delete(f"/api/pipeline/{p['id']}", headers=H).status_code == 403
    assert adm.delete(f"/api/pipeline/{p['id']}", headers=H).status_code == 200


def test_csv_export(papp):
    a = _client(papp, ANALYST)
    _project(a, name="Brewery, phase 1")
    r = a.get("/api/pipeline/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Deal Name,Deal Stage,Company Name")
    assert '"Brewery, phase 1",Lead,Nordic Foods A/S' in text


def test_push_to_hubspot_creates_then_updates_the_deal(papp):
    a = _client(papp, ANALYST)
    sid = next(s["id"] for s in a.get("/api/scenarios").json())
    p = _project(a, scenario_ids=[sid], stage="proposal")
    r = a.post(f"/api/pipeline/{p['id']}/crm-push", headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    fake = papp.state.fake_hubspot
    deal = fake.deals[out["crm_id"]]
    assert out["crm_system"] == "hubspot" and deal["dealstage"] == "decisionmakerboughtin"
    assert "Customer keeps over the contract" in deal["description"] and float(deal["amount"]) > 0
    # nothing of the model's inputs goes out
    assert "system_cop" not in deal["description"] and "electricity_price" not in deal["description"]
    assert "Nordic Foods A/S" in fake.companies.values() and "mette@example.com" in fake.contacts.values()
    n_deals = len(fake.deals)
    body = {**{k: p[k] for k in ("name", "company", "contact_name", "contact_email", "scenario_ids")}, "stage": "won", "checklist": {}}
    a.put(f"/api/pipeline/{p['id']}", json=body, headers=H)
    a.post(f"/api/pipeline/{p['id']}/crm-push", headers=H)
    assert len(fake.deals) == n_deals and fake.deals[out["crm_id"]]["dealstage"] == "closedwon"


def test_import_from_hubspot_once(papp):
    a = _client(papp, ANALYST)
    r = a.post("/api/crm/import", headers=H).json()
    assert r == {"ok": True, "deals": 1, "created": 1}
    assert a.post("/api/crm/import", headers=H).json()["created"] == 0
    p = a.get("/api/pipeline").json()[0]
    assert p["name"] == "Dairy plant" and p["company"] == "Existing Co" and p["stage"] == "qualified"


def test_without_token_the_crm_calls_explain(tmp_path):
    settings = _settings(tmp_path)
    app = create_app(settings, Database(settings.database_path))
    adm = _client(app, ADMIN)
    assert adm.get("/api/pipeline/meta").json()["crm"]["configured"] is False
    r = adm.post("/api/crm/import", headers=H)
    assert r.status_code == 400 and "HUBSPOT_TOKEN" in r.json()["detail"]


def test_hubspot_token_errors_are_readable():
    hs = crmlib.HubSpot("tok", http=lambda m, u, b, t: (401, {}))
    with pytest.raises(crmlib.CRMError, match="refused the token"):
        hs.check()
    with pytest.raises(crmlib.CRMError):
        crmlib.HubSpot("tok", stage_map="{not json")
