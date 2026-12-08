/* Heat pump feasibility model — project pipeline and CRM link.
 * Admins and analysts only (the server enforces it). DOM via textContent only.
 */
(function () {
  "use strict";
  const X = window.ENX;
  if (!X) return;
  const { $, el, api, toast, state, hooks, kpi, fmtM, fmtPct } = X;
  const P = { meta: null, list: [], scenarios: [], editing: null };
  const nf0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
  const errText = (e) => e.detail && e.detail.fields ? Object.entries(e.detail.fields).map(([k, v]) => k.replace(/_/g, " ") + ": " + v).join(" · ") : e.message;
  const OPEN = ["lead", "qualified", "feasibility", "proposal", "negotiation"];

  async function load() {
    try {
      if (!P.meta) P.meta = await api("/api/pipeline/meta");
      [P.list, P.scenarios] = await Promise.all([api("/api/pipeline"), api("/api/scenarios")]);
      render();
    } catch (e) { toast(e.message); }
  }

  function render() {
    const crm = P.meta.crm;
    $("pl-crm").textContent = crm.configured ? "HubSpot connected" : "No CRM connected";
    $("pl-crm").className = "status-chip" + (crm.configured ? "" : " busy");
    $("pl-crm").title = crm.configured ? "Projects can be pushed to HubSpot as deals." : "Set HUBSPOT_TOKEN on the server to link HubSpot. Until then, use Export CSV (HubSpot, Pipedrive and Salesforce can import it).";
    $("pl-import").hidden = !crm.configured;
    const open = P.list.filter((p) => OPEN.includes(p.stage));
    const sum = (rows, f) => rows.reduce((a, p) => a + (p.results ? (p.results[f] || 0) : 0), 0);
    const won = P.list.filter((p) => p.stage === "won");
    $("pl-kpis").replaceChildren(
      kpi("Open projects", String(open.length), open.filter((p) => p.results).length + " with a feasibility scenario"),
      kpi("Provider fees in the pipeline", fmtM(sum(open, "provider_total"), 1) + " mDKK", "over the contracts, open projects with a scenario"),
      kpi("Customer savings in the pipeline", fmtM(sum(open, "customer_total"), 1) + " mDKK", "what the customers keep"),
      kpi("CO₂ in the pipeline", nf0.format(sum(open, "co2_total_t")) + " t", won.length + " contract(s) signed"));
    const cols = P.meta.stages.map((st) => {
      const items = P.list.filter((p) => p.stage === st.key);
      return el("div", { class: "pl-col" }, el("h4", null, el("span", { text: st.label }), el("span", { text: String(items.length) })), items.map(card));
    });
    $("pl-board").replaceChildren(...cols);
  }

  function card(p) {
    const n = P.meta.checklist.length, done = P.meta.checklist.filter((c) => p.checklist[c.key]).length;
    const r = p.results;
    const size = r ? r.size_kw : p.size_kw;
    const b = el("button", { class: "pl-card", type: "button", onclick: () => edit(p) },
      el("b", { text: p.name }),
      p.company ? el("span", { class: "meta", text: p.company + (p.site ? " · " + p.site : "") }) : null,
      size ? el("span", { class: "meta", text: nf0.format(size) + " kW" + (r ? " · " + r.verdict : "") }) : null,
      r ? el("span", { class: "meta", text: "Customer keeps " + fmtM(r.customer_total, 1) + "m · CO₂ " + (r.co2_total_t !== null ? nf0.format(r.co2_total_t) + " t" : "–") }) : null,
      el("span", { class: "meta", text: "Checklist " + done + "/" + n }), el("span", { class: "bar" }, el("span", { style: "width:" + Math.round(done / n * 100) + "%" })),
      p.next_step ? el("span", { class: "meta", text: "Next: " + p.next_step + (p.next_date ? " · " + p.next_date : "") }) : null,
      el("span", { class: "tags" }, p.crm_id ? el("span", { class: "pill pass", text: "HubSpot" }) : null, el("span", { class: "pill", text: p.owner_name })));
    return b;
  }

  function field(label, input, flex) { return el("div", { class: "field", style: flex ? "flex:" + flex : null }, el("label", { text: label }), input); }
  function input(id, value, attrs) { const i = el("input", Object.assign({ type: "text", id }, attrs || {})); i.value = value ?? ""; return i; }

  function edit(p) {
    P.editing = p || null;
    const v = p || { name: "", company: "", cvr: "", site: "", contact_name: "", contact_email: "", contact_phone: "", stage: "lead", size_kw: null,
      annual_gas_mwh: null, next_step: "", next_date: "", notes: "", checklist: {}, scenario_ids: [] };
    const stage = el("select", { id: "pe-stage" }, P.meta.stages.map((s) => el("option", { value: s.key, text: s.label }))); stage.value = v.stage;
    const notes = el("textarea", { id: "pe-notes", maxlength: "5000" }); notes.value = v.notes || "";
    const checks = el("div", { class: "pl-check" }, P.meta.checklist.map((c) => el("label", null,
      (() => { const cb = el("input", { type: "checkbox", "data-key": c.key, class: "pe-check" }); cb.checked = !!v.checklist[c.key]; return cb; })(), el("span", { text: c.label }))));
    const groups = {};
    for (const s of P.scenarios) (groups[s.folder || "Unfiled"] = groups[s.folder || "Unfiled"] || []).push(s);
    const scen = el("div", { class: "pl-scen" }, Object.keys(groups).sort().flatMap((f) => [el("div", { class: "folder", text: f }),
      ...groups[f].map((s) => el("label", null, (() => { const cb = el("input", { type: "checkbox", class: "pe-scen", value: String(s.id) }); cb.checked = v.scenario_ids.includes(s.id); return cb; })(),
        el("span", { text: s.name })))]));
    const r = p && p.results;
    const buttons = el("div", { class: "row" },
      el("button", { class: "btn primary", text: p ? "Save" : "Create", onclick: save }),
      el("button", { class: "btn", text: "Close", onclick: () => { $("pl-editor").hidden = true; P.editing = null; } }),
      p && r ? el("button", { class: "btn", text: "Open scenario in the model", onclick: () => openLinked(p, false) }) : null,
      p && r ? el("button", { class: "btn", text: "Customer proposal…", onclick: () => openLinked(p, true) }) : null,
      p && P.meta.crm.configured ? el("button", { class: "btn", text: p.crm_id ? "Update in HubSpot" : "Push to HubSpot", onclick: (ev) => push(p, ev.currentTarget) }) : null,
      p ? el("button", { class: "btn danger", text: "Delete", onclick: (ev) => del(p, ev.currentTarget) }) : null);
    $("pl-editor").replaceChildren(...[
      el("h3", { text: p ? p.name : "New project" }),
      p ? el("p", { class: "small muted", text: "Owner " + p.owner_name + " · updated " + String(p.updated_at).replace("T", " ").slice(0, 16) + (p.crm_id ? " · HubSpot deal " + p.crm_id + (p.crm_synced_at ? ", last pushed " + p.crm_synced_at.replace("T", " ").slice(0, 16) : "") : "") }) : null,
      el("div", { class: "row" }, field("Project name", input("pe-name", v.name, { maxlength: "120" }), "2 1 240px"), field("Stage", stage), field("Heat pump (kW, if no scenario yet)", input("pe-size", v.size_kw, { type: "number", min: "0", step: "10" })),
        field("Annual gas use (MWh)", input("pe-gas", v.annual_gas_mwh, { type: "number", min: "0", step: "10" }))),
      el("div", { class: "row" }, field("Company", input("pe-company", v.company, { maxlength: "120" }), "2 1 220px"), field("CVR", input("pe-cvr", v.cvr, { maxlength: "20" })), field("Site", input("pe-site", v.site, { maxlength: "120" }), "1.5 1 200px")),
      el("div", { class: "row" }, field("Contact person", input("pe-contact", v.contact_name, { maxlength: "120" })), field("E-mail", input("pe-email", v.contact_email, { type: "email", maxlength: "254" })), field("Phone", input("pe-phone", v.contact_phone, { maxlength: "40" }))),
      el("div", { class: "row" }, field("Next step", input("pe-next", v.next_step, { maxlength: "300" }), "3 1 300px"), field("By", input("pe-date", v.next_date, { type: "date" }))),
      el("div", { class: "eyebrow", text: "Data checklist" }), checks,
      el("div", { class: "eyebrow", text: "Feasibility scenario(s) — the first one ticked feeds the results" }), scen,
      r ? el("p", { class: "small", text: "From “" + r.scenario_name + "”: " + nf0.format(r.size_kw) + " kW, " + r.verdict + " (IRR " + fmtPct(r.irr, 1) + ", min DSCR " + (r.min_dscr !== null ? r.min_dscr.toFixed(2) + "x" : "–") + "). Customer keeps " + fmtM(r.customer_total, 2) + " mDKK, provider fees " + fmtM(r.provider_total, 2) + " mDKK over the contract, CO₂ " + (r.co2_total_t !== null ? nf0.format(r.co2_total_t) + " t" : "–") + "." }) : null,
      field("Notes (stay on the platform; not sent to the CRM)", notes),
      buttons].filter(Boolean));
    $("pl-editor").hidden = false;
    $("pl-editor").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function formBody() {
    const num = (id) => { const x = $(id).value.trim(); return x === "" ? null : Number(x); };
    return { name: $("pe-name").value.trim(), stage: $("pe-stage").value, company: $("pe-company").value.trim(), cvr: $("pe-cvr").value.trim(),
      site: $("pe-site").value.trim(), contact_name: $("pe-contact").value.trim(), contact_email: $("pe-email").value.trim(), contact_phone: $("pe-phone").value.trim(),
      size_kw: num("pe-size"), annual_gas_mwh: num("pe-gas"), next_step: $("pe-next").value.trim(), next_date: $("pe-date").value, notes: $("pe-notes").value,
      checklist: Object.fromEntries([...document.querySelectorAll(".pe-check")].map((c) => [c.dataset.key, c.checked])),
      scenario_ids: [...document.querySelectorAll(".pe-scen:checked")].map((c) => Number(c.value)) };
  }
  async function save() {
    const body = formBody();
    if (!body.name) { toast("Give the project a name."); return; }
    try {
      const out = P.editing ? await api("/api/pipeline/" + P.editing.id, { method: "PUT", body }) : await api("/api/pipeline", { method: "POST", body });
      toast("Saved “" + out.name + "”."); await load(); edit(out);
    } catch (e) { toast(errText(e)); }
  }
  async function del(p, btn) {
    if (btn.dataset.confirm !== "1") { btn.dataset.confirm = "1"; btn.textContent = "Confirm delete"; setTimeout(() => { btn.dataset.confirm = ""; btn.textContent = "Delete"; }, 4000); return; }
    try { await api("/api/pipeline/" + p.id, { method: "DELETE" }); toast("Deleted “" + p.name + "”."); $("pl-editor").hidden = true; load(); } catch (e) { toast(e.message); }
  }
  async function push(p, btn) {
    btn.disabled = true; const label = btn.textContent; btn.textContent = "Pushing…";
    try { const out = await api("/api/pipeline/" + p.id + "/crm-push", { method: "POST" }); toast("Pushed to HubSpot (deal " + out.crm_id + ")."); await load(); edit(out); }
    catch (e) { toast(errText(e)); btn.disabled = false; btn.textContent = label; }
  }
  async function importDeals() {
    const b = $("pl-import"); b.disabled = true;
    try { const r = await api("/api/crm/import", { method: "POST" }); toast(r.deals + " deal(s) in HubSpot, " + r.created + " new project(s) added."); load(); }
    catch (e) { toast(errText(e)); } finally { b.disabled = false; }
  }
  async function openLinked(p, proposal) {
    try {
      const s = await api("/api/scenarios/" + p.results.scenario_id);
      X.openScenario(s);
      if (proposal) {
        X.selectTab("customer");
        $("pp-customer").value = p.company || p.name; $("pp-site").value = p.site || ""; $("pp-contact").value = p.contact_name || "";
        $("proposal-card").scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } catch (e) { toast(e.message); }
  }

  hooks.tab.pipeline = load;
  $("pl-new").addEventListener("click", () => edit(null));
  $("pl-import").addEventListener("click", importDeals);
})();
