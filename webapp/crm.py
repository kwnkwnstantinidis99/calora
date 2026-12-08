"""Project pipeline and the link to a CRM (HubSpot first).

What leaves the platform: the project's name, company, contact, stage and a
short summary of RESULTS (heat-pump size, customer saving, CO2, verdict).
Never inputs, notes on assumptions, or anything of the model itself.

HubSpot is reached with a private-app token (env HUBSPOT_TOKEN) over its
public CRM v3/v4 REST API. Without a token the pipeline works on its own and
can be exported as CSV, which HubSpot, Pipedrive and Salesforce all import.
"""
from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

STAGES: List[Tuple[str, str]] = [
    ("lead", "Lead"), ("qualified", "Site data"), ("feasibility", "Feasibility"), ("proposal", "Proposal sent"),
    ("negotiation", "Negotiation"), ("won", "Contract signed"), ("lost", "Lost"),
]
STAGE_KEYS = [k for k, _ in STAGES]
CHECKLIST: List[Tuple[str, str]] = [
    ("gas_use", "Hourly gas use, last 12 months"),
    ("temperatures", "Heat demand and temperature levels"),
    ("site_power", "Electrical connection capacity on site"),
    ("space", "Space and location for the heat pump"),
    ("boiler", "Existing boiler: age, efficiency, maintenance cost"),
    ("company_size", "Company size (SME test, for grants)"),
    ("decision_maker", "Decision maker identified"),
    ("nda", "NDA / data-sharing agreement signed"),
]
CHECKLIST_KEYS = [k for k, _ in CHECKLIST]

# HubSpot's default sales pipeline. Override with HUBSPOT_STAGE_MAP for a custom pipeline.
HUBSPOT_DEFAULT_STAGES = {
    "lead": "appointmentscheduled", "qualified": "qualifiedtobuy", "feasibility": "presentationscheduled",
    "proposal": "decisionmakerboughtin", "negotiation": "contractsent", "won": "closedwon", "lost": "closedlost",
}
HUBSPOT_API = "https://api.hubapi.com"

Http = Callable[[str, str, Optional[Dict[str, Any]], str], Tuple[int, Any]]


class CRMError(RuntimeError):
    pass


def _http(method: str, url: str, body: Optional[Dict[str, Any]], token: str) -> Tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        from .market import _ssl_context
        with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as r:  # noqa: S310 -- fixed https host
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except ValueError:
            detail = {}
        return e.code, detail
    except Exception as e:  # network
        raise CRMError(f"HubSpot did not answer ({type(e).__name__}).") from e


def summary_text(project: Dict[str, Any], results: Optional[Dict[str, Any]]) -> str:
    """The results that may go to the CRM, as plain text."""
    lines = [f"Heat pump feasibility platform — project #{project['id']}: {project['name']}"]
    if project.get("site"):
        lines.append(f"Site: {project['site']}")
    if results:
        lines.append(f"Scenario: {results.get('scenario_name', '')}")
        lines.append(f"Heat pump: {results['size_kw']:,.0f} kW · heat {results['heat_mwh']:,.0f} MWh/yr")
        lines.append(f"Verdict: {results['verdict']}")
        lines.append(f"Customer keeps over the contract: DKK {results['customer_total']:,.0f}")
        lines.append(f"Provider fee over the contract: DKK {results['provider_total']:,.0f}")
        if results.get("co2_total_t") is not None:
            lines.append(f"CO2 avoided over the contract: {results['co2_total_t']:,.0f} t")
    if project.get("next_step"):
        lines.append(f"Next step: {project['next_step']}" + (f" ({project['next_date']})" if project.get("next_date") else ""))
    return "\n".join(lines)


def export_csv(projects: List[Dict[str, Any]], results: Dict[int, Optional[Dict[str, Any]]]) -> str:
    """CSV with column names the common CRMs map automatically."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Deal Name", "Deal Stage", "Company Name", "CVR", "Contact Name", "Email", "Phone", "Site",
                "Heat pump (kW)", "Annual gas use (MWh)", "Amount (Provider fee over contract, DKK)",
                "Customer saving over contract (DKK)", "CO2 avoided (t)", "Verdict", "Next Step", "Next Step Date",
                "Checklist done", "Platform project id"])
    labels = dict(STAGES)
    for p in projects:
        r = results.get(p["id"]) or {}
        done = sum(1 for k in CHECKLIST_KEYS if p["checklist"].get(k))
        w.writerow([p["name"], labels.get(p["stage"], p["stage"]), p["company"], p["cvr"], p["contact_name"],
                    p["contact_email"], p["contact_phone"], p["site"], p["size_kw"] or "", p["annual_gas_mwh"] or "",
                    round(r["provider_total"]) if r else "", round(r["customer_total"]) if r else "",
                    round(r["co2_total_t"]) if r and r.get("co2_total_t") is not None else "",
                    r.get("verdict", "") if r else "", p["next_step"], p["next_date"],
                    f"{done}/{len(CHECKLIST_KEYS)}", p["id"]])
    return out.getvalue()


class HubSpot:
    system = "hubspot"

    def __init__(self, token: str, stage_map: Optional[str] = None, http: Optional[Http] = None):
        if not token:
            raise CRMError("No HubSpot token configured.")
        self.token = token
        self.http = http or _http
        self.stages = dict(HUBSPOT_DEFAULT_STAGES)
        if stage_map:
            try:
                m = json.loads(stage_map)
                self.stages.update({k: str(v) for k, v in m.items() if k in STAGE_KEYS})
            except ValueError:
                raise CRMError("HUBSPOT_STAGE_MAP is not valid JSON.")
        self.reverse = {v: k for k, v in self.stages.items()}

    def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        status, data = self.http(method, HUBSPOT_API + path, body, self.token)
        if status == 401:
            raise CRMError("HubSpot refused the token (401). Check HUBSPOT_TOKEN and its scopes.")
        if status == 403:
            raise CRMError("The HubSpot token lacks a scope (403): it needs crm.objects.deals, companies and contacts read/write.")
        if status >= 400:
            raise CRMError(f"HubSpot error {status}: {(data or {}).get('message', '')[:200]}")
        return data

    def check(self) -> Dict[str, Any]:
        data = self._call("GET", "/crm/v3/objects/deals?limit=1")
        return {"ok": True, "deals_visible": len((data or {}).get("results", []))}

    def _find(self, obj: str, prop: str, value: str) -> Optional[str]:
        data = self._call("POST", f"/crm/v3/objects/{obj}/search", {
            "filterGroups": [{"filters": [{"propertyName": prop, "operator": "EQ", "value": value}]}], "limit": 1})
        res = (data or {}).get("results") or []
        return str(res[0]["id"]) if res else None

    def _upsert_company(self, name: str) -> Optional[str]:
        if not name:
            return None
        cid = self._find("companies", "name", name)
        if cid:
            return cid
        return str(self._call("POST", "/crm/v3/objects/companies", {"properties": {"name": name}})["id"])

    def _upsert_contact(self, email: str, full_name: str, phone: str) -> Optional[str]:
        if not email:
            return None
        cid = self._find("contacts", "email", email)
        first, _, last = (full_name or "").partition(" ")
        props = {"email": email, "firstname": first, "lastname": last}
        if phone:
            props["phone"] = phone
        if cid:
            return cid
        return str(self._call("POST", "/crm/v3/objects/contacts", {"properties": props})["id"])

    def push(self, project: Dict[str, Any], results: Optional[Dict[str, Any]]) -> str:
        """Create or update the deal for a project; returns the deal id."""
        props = {"dealname": project["name"], "dealstage": self.stages[project["stage"]], "pipeline": "default",
                 "description": summary_text(project, results)[:5000]}
        if results:
            props["amount"] = str(round(results["provider_total"]))
        if project.get("next_date"):
            props["closedate"] = project["next_date"]
        if project.get("crm_id"):
            deal_id = str(project["crm_id"])
            self._call("PATCH", f"/crm/v3/objects/deals/{deal_id}", {"properties": props})
        else:
            deal_id = str(self._call("POST", "/crm/v3/objects/deals", {"properties": props})["id"])
        company = self._upsert_company(project.get("company", ""))
        if company:
            self._call("PUT", f"/crm/v4/objects/deals/{deal_id}/associations/default/companies/{company}")
        contact = self._upsert_contact(project.get("contact_email", ""), project.get("contact_name", ""),
                                       project.get("contact_phone", ""))
        if contact:
            self._call("PUT", f"/crm/v4/objects/deals/{deal_id}/associations/default/contacts/{contact}")
        return deal_id

    def list_deals(self, limit: int = 200) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        after = None
        while len(out) < limit:
            q = "/crm/v3/objects/deals?limit=100&properties=dealname,dealstage,amount&associations=companies"
            if after:
                q += "&after=" + str(after)
            data = self._call("GET", q) or {}
            for d in data.get("results", []):
                comp = [str(a["id"]) for a in (((d.get("associations") or {}).get("companies") or {}).get("results") or [])]
                out.append({"id": str(d["id"]), "name": (d.get("properties") or {}).get("dealname") or f"Deal {d['id']}",
                            "stage": self.reverse.get((d.get("properties") or {}).get("dealstage"), "lead"),
                            "company_ids": comp})
            after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                break
        ids = sorted({c for d in out for c in d["company_ids"]})
        names: Dict[str, str] = {}
        for i in range(0, len(ids), 100):
            data = self._call("POST", "/crm/v3/objects/companies/batch/read",
                              {"inputs": [{"id": x} for x in ids[i:i + 100]], "properties": ["name"]}) or {}
            for c in data.get("results", []):
                names[str(c["id"])] = (c.get("properties") or {}).get("name") or ""
        for d in out:
            d["company"] = next((names[c] for c in d["company_ids"] if names.get(c)), "")
        return out[:limit]
