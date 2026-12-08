/* Calora — front end.
 * All numbers come from the server (the Python model). This file only
 * collects input changes, calls the API and renders what comes back.
 * DOM is built with textContent / createElement only (no innerHTML with data).
 */
(function () {
  "use strict";

  // ---------------------------------------------------------------- helpers
  const $ = (id) => document.getElementById(id);
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return n;
  }
  const nfDKK = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
  const fmtDKK = (v) => (v === null || v === undefined) ? "–" : nfDKK.format(Math.round(v));
  const fmtM = (v, d = 2) => { if (v === null || v === undefined) return "–"; const t = (v / 1e6).toFixed(d); return /^-0\.?0*$/.test(t) ? t.slice(1) : t; };
  const fmtPct = (v, d = 1) => (v === null || v === undefined) ? "–" : (v * 100).toFixed(d) + "%";
  const fmtNum = (v) => String(+Number(v).toFixed(2));
  const fmtX = (v) => (v === null || v === undefined) ? "–" : v.toFixed(2) + "x";
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
    if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
    if (init.method !== "GET") init.headers["X-Requested-With"] = "heatpump-web";
    const r = await fetch(path, init);
    if (r.status === 401) { window.location.href = "/login"; throw new Error("signed out"); }
    const body = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(typeof body.detail === "string" ? body.detail : (body.detail && body.detail.message) || ("Request failed: " + r.status + " " + (r.statusText || "")).trim()); e.detail = body.detail; e.status = r.status; throw e; }
    return body;
  }
  let toastTimer = null;
  function toast(msg) { const t = $("toast"); t.textContent = msg; t.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 3500); }
  function setStatus(text, kind) { const s = $("status"); s.textContent = text; s.className = "status-chip" + (kind ? " " + kind : ""); }

  // ------------------------------------------------------------------ state
  const state = { tab: "results", me: null, meta: null, specs: {}, base: {}, overrides: {}, sizeLoan: true, result: null, charts: {}, fieldErrors: {}, scenarios: [], runSeq: 0 };

  // ---------------------------------------------------------------- inputs
  function toDisplay(spec, v) { if (v === null || v === undefined) return ""; return spec.display === "pct" ? +(v * 100).toFixed(6) : v; }
  function fromDisplay(spec, raw) {
    if (spec.kind === "bool") return raw ? 1 : 0;
    if (spec.kind === "enum") return raw;
    if (raw === "" || raw === null) return spec.nullable ? null : NaN;
    const n = Number(raw);
    return spec.display === "pct" ? n / 100 : n;
  }
  function currentValue(id) { return Object.prototype.hasOwnProperty.call(state.overrides, id) ? state.overrides[id] : state.base[id]; }

  function renderInputs() {
    const host = $("groups"); host.replaceChildren();
    const q = $("search").value.trim().toLowerCase();
    for (const g of state.meta.groups) {
      const rows = [];
      let changedInGroup = 0;
      for (const inp of g.inputs) {
        if (q && !(inp.label.toLowerCase().includes(q) || inp.id.includes(q))) continue;
        const spec = inp.spec;
        const changed = Object.prototype.hasOwnProperty.call(state.overrides, inp.id);
        if (changed) changedInGroup++;
        const lockedLoan = inp.id === "loan_amount" && state.sizeLoan;
        let control;
        const val = currentValue(inp.id);
        if (!spec.editable || lockedLoan) {
          const shown = lockedLoan && state.result && state.result.ok ? fmtDKK(state.result.summary.loan) + " (sized)" : (spec.display === "pct" ? fmtPct(val, 2) : (typeof val === "number" ? fmtDKK(val) : String(val ?? "–")));
          control = el("span", { class: "num small", text: shown, title: lockedLoan ? "Solved automatically. Untick 'Size the loan' to enter it yourself." : "Fixed in this version" });
        } else if (spec.kind === "bool") {
          control = el("select", { id: "in-" + inp.id, "aria-label": inp.label }, el("option", { value: "1", text: "Yes" }), el("option", { value: "0", text: "No" }));
          control.value = val ? "1" : "0";
          control.addEventListener("change", () => onChange(inp.id, spec, control.value === "1"));
        } else if (spec.kind === "enum") {
          control = el("select", { id: "in-" + inp.id, "aria-label": inp.label }, spec.options.map((o) => el("option", { value: o, text: o.replace(/_/g, " ") })));
          control.value = val;
          control.addEventListener("change", () => onChange(inp.id, spec, control.value));
        } else {
          control = el("input", { type: "number", id: "in-" + inp.id, "aria-label": inp.label, step: spec.display === "pct" ? "any" : (spec.step || "any") });
          control.value = toDisplay(spec, val);
          control.addEventListener("input", () => onChange(inp.id, spec, control.value));
        }
        if (state.fieldErrors[inp.id] && control.classList) control.classList.add("invalid");
        const unit = spec.display === "pct" ? "%" : (spec.display === "dkk" ? "DKK" : inp.unit);
        rows.push(el("div", { class: "inp" + (changed ? " changed" : "") },
          el("div", { class: "lbl" }, inp.label, " ", el("span", { class: "unit", text: "(" + unit + ")" })),
          control,
          el("div", { class: "meta" },
            el("span", { class: "pill " + (inp.placeholder ? "placeholder" : inp.status), text: inp.placeholder ? "placeholder" : inp.status }),
            changed ? el("span", { text: "base: " + (spec.display === "pct" ? fmtPct(state.base[inp.id], 2) : (typeof state.base[inp.id] === "number" ? fmtDKK(state.base[inp.id]) : state.base[inp.id])) }) : null,
            changed ? el("button", { class: "reset", type: "button", text: "reset", onclick: () => { delete state.overrides[inp.id]; delete state.fieldErrors[inp.id]; renderInputs(); scheduleRun(); } }) : null),
          state.fieldErrors[inp.id] ? el("div", { class: "err", text: state.fieldErrors[inp.id] }) : null));
      }
      if (!rows.length) continue;
      const d = el("details", { class: "group", open: q || changedInGroup ? true : null },
        el("summary", null, el("span", { text: g.name }), changedInGroup ? el("span", { class: "count", text: changedInGroup + " changed" }) : null), rows);
      if (g.name === state.openGroup) d.open = true;
      d.addEventListener("toggle", () => { if (d.open) state.openGroup = g.name; });
      host.append(d);
    }
    const n = Object.keys(state.overrides).length;
    $("changed-count").textContent = n ? n + " input" + (n > 1 ? "s" : "") + " changed from the base case" : "No changes from the base case (1.5 MW small case)";
    $("reset-all").disabled = !n;
  }

  function onChange(id, spec, raw) {
    const v = fromDisplay(spec, raw);
    if (spec.kind === "number" || spec.kind === "int") {
      if (v !== null && !Number.isFinite(v)) { state.fieldErrors[id] = "Enter a number."; markInvalid(id, true); return; }
    }
    const baseV = state.base[id];
    const same = (typeof baseV === "number" && typeof v === "number") ? Math.abs(baseV - v) < 1e-12 : baseV === v;
    if (same) delete state.overrides[id]; else state.overrides[id] = v;
    delete state.fieldErrors[id]; markInvalid(id, false);
    scheduleRun(true);
  }
  function markInvalid(id, bad) { const c = $("in-" + id); if (c) c.classList.toggle("invalid", bad); }

  // --------------------------------------------------------------------- run
  let runTimer = null;
  function scheduleRun(rerenderInputsAfter) {
    clearTimeout(runTimer);
    setStatus("Calculating…", "busy");
    runTimer = setTimeout(() => runModel(rerenderInputsAfter), 350);
  }
  async function runModel(rerenderInputsAfter) {
    const seq = ++state.runSeq;
    try {
      const res = await api("/api/run", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan } });
      if (seq !== state.runSeq) return;
      state.result = res; state.fieldErrors = {};
      renderResults();
      setStatus(res.ok ? "Up to date · model " + res.model_version : "Missing inputs", res.ok ? "" : "err");
    } catch (e) {
      if (seq !== state.runSeq) return;
      if (e.status === 422 && e.detail && e.detail.fields) {
        state.fieldErrors = e.detail.fields;
        for (const id of Object.keys(e.detail.fields)) markInvalid(id, true);
        setStatus("Check the highlighted inputs", "err");
      } else setStatus(e.message, "err");
    }
    if (rerenderInputsAfter) renderInputsKeepFocus();
  }
  function renderInputsKeepFocus() {
    const a = document.activeElement; const id = a && a.id; const pos = a && a.selectionStart;
    const scroll = document.querySelector(".rail").scrollTop;
    renderInputs();
    document.querySelector(".rail").scrollTop = scroll;
    if (id && $(id)) { const n = $(id); n.focus(); try { if (pos !== null && pos !== undefined) n.setSelectionRange(pos, pos); } catch (_) {} }
  }

  // ------------------------------------------------------------- results
  function kpi(label, value, note, cls) { return el("div", { class: "kpi" }, el("span", { class: "l", text: label }), el("span", { class: "v" + (cls ? " " + cls : ""), text: value }), note ? el("span", { class: "n", text: note }) : null); }

  function renderResults() {
    const r = state.result;
    if (!r.ok) { $("export-pdf").disabled = true; $("verdict").replaceChildren(el("span", { class: "big", text: "Cannot run" }), el("span", { text: (r.errors || []).join(" ") })); return; }
    const s = r.summary, v = r.viability;
    const vd = $("verdict"); vd.className = "verdict " + (v.investor_test && v.bank_test ? "good" : "bad");
    vd.replaceChildren(
      el("span", { class: "big", text: v.verdict }),
      el("span", { class: "pill " + (v.investor_test ? "pass" : "fail"), text: (v.investor_test ? "PASS" : "FAIL") + " investor test: IRR " + fmtPct(s.irr_post_grant) + " vs " + fmtPct(v.hurdle, 1) + " hurdle" }),
      el("span", { class: "pill " + (v.bank_test ? "pass" : "fail"), text: (v.bank_test ? "PASS" : "FAIL") + " bank test: min DSCR " + fmtX(s.min_dscr) + " vs " + fmtX(v.covenant) + " covenant" }),
      el("span", { class: "small muted", text: "Repayment: " + String(s.repayment_method).replace(/_/g, " ") }));
    const breach = s.covenant_breach_periods.length ? "Below covenant in " + s.covenant_breach_periods.map((p) => labelOf(p)).join(", ") : "No year below covenant";
    $("kpis").replaceChildren(
      kpi("Project NPV (post-grant)", fmtM(s.npv_post_grant) + " mDKK", "at " + fmtPct(s.discount_rate, 1), s.npv_post_grant > 0 ? "good" : "bad"),
      kpi("Project IRR (post-grant)", fmtPct(s.irr_post_grant), "pre-grant " + fmtPct(s.irr_pre_grant)),
      kpi("Min DSCR", fmtX(s.min_dscr), breach, v.bank_test ? "good" : "bad"),
      kpi("Whole-period DSCR", fmtX(s.whole_period_dscr), "sum CFADS ÷ sum debt service"),
      kpi("Loan", fmtM(s.loan) + " mDKK", s.loan_cleared ? "repaid by " + s.loan_cleared : ""),
      kpi("Grant", fmtM(s.grant) + " mDKK", "of " + fmtM(s.funding_requirement) + " mDKK requirement"),
      kpi("Lowest cash balance", fmtM(s.min_cash) + " mDKK", labelOf(s.min_cash_period), s.min_cash < 0 ? "bad" : ""),
      kpi("Cash after debt service", fmtM(s.cash_after_debt_service_total) + " mDKK", "sum over the horizon"));
    const w = $("warnings"); w.replaceChildren(...r.warnings.filter((x) => !/Funding surplus of [0-9,]{1,6} DKK/.test(x)).map((x) => el("li", { text: x })));
    renderFunding(r); renderPeriods(r); renderCharts(r); renderCO2(r); renderGas(r); renderDeals(r);
    renderInvest(r); renderCustomer(r); refreshActiveAnalyses();
    for (const f of hooks.result) { try { f(r); } catch (e) { console.error(e); } }
    $("export-pdf").disabled = false;
    $("version-note").textContent = "Model version " + r.model_version + ". Results are calculated by the Python model on the server; the same code produces the Excel workbook. Working draft: several inputs are assumptions or placeholders — see Inputs & sources.";
  }
  function labelOf(period) { const p = state.result && state.result.periods.find((x) => x.period === period); return p ? p.label : (period ?? "–"); }

  function renderFunding(r) {
    const b = r.budget, s = r.summary;
    const rows = [["Equipment", b.equipment], ["Installation & integration", b.installation_integration], ["One-time project costs", b.one_time_project_costs],
      ["Contingency", b.contingency], ["Company setup", b.company_setup_costs], ["Working capital & reserves", b.initial_working_capital + b.liquidity_reserve],
      ["Financing fees", b.financing_fees], ["VAT funding", b.vat_funding]];
    const t = el("table", null, el("thead", null, el("tr", null, el("th", { text: "Item" }), el("th", { class: "n", text: "DKK" }))),
      el("tbody", null,
        rows.map(([k, v]) => el("tr", null, el("td", { text: k }), el("td", { class: "n", text: fmtDKK(v) }))),
        el("tr", { class: "strong" }, el("td", { text: "Funding requirement" }), el("td", { class: "n", text: fmtDKK(b.total) })),
        el("tr", null, el("td", { text: "Grant (" + fmtPct(r.grant.rate, 0) + " of " + fmtM(r.grant.eligible_cost) + " mDKK" + (r.grant.expected ? "" : ", not counted") + ")" }), el("td", { class: "n", text: fmtDKK(s.grant) })),
        el("tr", null, el("td", { text: "Loan" + (r.options.size_loan_to_gap ? " (sized)" : "") }), el("td", { class: "n", text: fmtDKK(s.loan) })),
        el("tr", null, el("td", { text: "Equity" }), el("td", { class: "n", text: fmtDKK(s.equity) })),
        el("tr", { class: "strong" }, el("td", { text: s.funding_gap > 1 ? "Funding gap (shortfall)" : "Funding gap" }), el("td", { class: "n" + (s.funding_gap > 1 ? " bad" : ""), text: fmtDKK(s.funding_gap) }))));
    $("funding").replaceChildren(t);
  }

  function renderPeriods(r) {
    const P = r.periods;
    const lines = [["Revenue to the provider", "revenue"], ["O&M (Provider side)", "opex", -1], ["Corporate overhead", "overhead", -1], ["Payroll", "payroll", -1], ["EBITDA", "ebitda", 1, true],
      ["Tax", "tax", -1], ["CFADS", "cfads", 1, true], ["Interest", "interest", -1], ["Principal", "principal", -1], ["Debt service", "debt_service", -1, true],
      ["DSCR", "dscr", 0, true], ["Cash after debt service", "cash_after_debt_service", 1], ["Loan balance, year end", "debt_closing"], ["Cash balance, year end", "closing_cash"]];
    const cov = r.summary.dscr_covenant;
    const head = el("tr", null, el("th", { text: "" }), P.map((p) => el("th", { class: "n", text: p.label })));
    const body = lines.map(([name, key, sign, strong]) => el("tr", { class: strong ? "strong" : null }, el("td", { text: name }),
      P.map((p) => {
        const v = p[key];
        if (key === "dscr") return el("td", { class: "n" + (v !== null && v < cov ? " bad" : ""), text: v === null ? "–" : v.toFixed(2) });
        const shown = v === null || v === undefined ? "–" : fmtDKK(sign === -1 && v ? -v : v);
        return el("td", { class: "n", text: shown });
      })));
    $("periods").replaceChildren(el("table", null, el("thead", null, head), el("tbody", null, body)));
  }

  function chart(id, config) {
    if (state.charts[id]) state.charts[id].destroy();
    const ink2 = css("--ink-2"), line = css("--line");
    config.options = Object.assign({ responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: "index", intersect: false },
      plugins: { legend: { labels: { color: ink2, boxWidth: 14 } } },
      scales: { x: { ticks: { color: ink2 }, grid: { color: line } }, y: { ticks: { color: ink2 }, grid: { color: line } } } }, config.options || {});
    state.charts[id] = new Chart($(id), config);
  }
  const mdkkTicks = { callback: (v) => (v / 1e6).toFixed(1) + "m" };

  function renderCharts(r) {
    const P = r.periods.filter((p) => p.period > 0);
    const labels = P.map((p) => p.label);
    chart("ch-cfads", { type: "bar", data: { labels, datasets: [
      { type: "line", label: "CFADS", data: P.map((p) => p.cfads), borderColor: css("--s1"), backgroundColor: css("--s1"), tension: 0, pointRadius: 3 },
      { label: "Debt service", data: P.map((p) => p.debt_service), backgroundColor: css("--s3") }] },
      options: { scales: { y: { ticks: Object.assign({ color: css("--ink-2") }, mdkkTicks), grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    const cov = r.summary.dscr_covenant;
    chart("ch-dscr", { type: "bar", data: { labels, datasets: [
      { label: "DSCR", data: P.map((p) => p.dscr), backgroundColor: P.map((p) => (p.dscr !== null && p.dscr < cov) ? css("--bad") : css("--s2")) },
      { type: "line", label: "Covenant " + cov.toFixed(2) + "x", data: P.map(() => cov), borderColor: css("--heat"), borderDash: [6, 4], pointRadius: 0 }] },
      options: { scales: { y: { beginAtZero: true, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    chart("ch-balance", { type: "line", data: { labels: r.periods.map((p) => p.label), datasets: [
      { label: "Loan balance", data: r.periods.map((p) => p.debt_closing), borderColor: css("--s3"), backgroundColor: css("--s3"), pointRadius: 3 },
      { label: "Cash balance", data: r.periods.map((p) => p.closing_cash), borderColor: css("--s1"), backgroundColor: css("--s1"), pointRadius: 3 }] },
      options: { scales: { y: { ticks: Object.assign({ color: css("--ink-2") }, mdkkTicks), grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
  }

  const nfT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
  const fmtT = (v) => (v === null || v === undefined) ? "–" : nfT.format(Math.round(v)) + " t";
  function renderCO2(r) {
    const e = r.emissions;
    if (!e || !e.ok) {
      $("co2-kpis").replaceChildren(kpi("CO₂", "Not computed", e ? (e.errors || []).join(" ") : ""));
      if (state.charts["ch-co2"]) { state.charts["ch-co2"].destroy(); delete state.charts["ch-co2"]; }
      $("co2-note").textContent = "";
      return;
    }
    const ac = e.abatement_cost;
    $("co2-kpis").replaceChildren(
      kpi("CO₂ saved, first year", fmtT(e.first_year_saved_t), e.periods.length ? String(e.periods[0].year) : "", "good"),
      kpi("CO₂ saved, whole horizon", fmtT(e.total_saved_t), fmtPct(e.reduction, 0) + " below the gas baseline", "good"),
      kpi("Abatement cost", ac === null ? "–" : nfT.format(Math.round(ac)) + " DKK/t", ac !== null && ac < 0 ? "negative = cuts CO₂ and saves money" : "cost per tonne avoided", ac !== null && ac < 0 ? "good" : ""),
      kpi("CO₂ tax avoided", fmtM(e.avoided_co2_tax_total) + " mDKK", "informational — already in the gas price"));
    const P = e.periods;
    chart("ch-co2", { type: "bar", data: { labels: P.map((p) => String(p.year)), datasets: [
      { label: "Gas baseline (t)", data: P.map((p) => p.baseline_t), backgroundColor: css("--heat") },
      { label: "Heat pump (t)", data: P.map((p) => p.heat_pump_t), backgroundColor: css("--good") },
      { type: "line", label: "Grid factor (g/kWh)", data: P.map((p) => p.grid_g_per_kwh), borderColor: css("--ink-3"), borderDash: [6, 4], pointRadius: 2, yAxisID: "y2" }] },
      options: { scales: {
        y: { beginAtZero: true, title: { display: true, text: "tCO₂ per year", color: css("--ink-2") }, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } },
        y2: { position: "right", beginAtZero: true, title: { display: true, text: "g CO₂e/kWh", color: css("--ink-2") }, ticks: { color: css("--ink-2") }, grid: { display: false } },
        x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    $("co2-note").textContent = "Grid factor: " + e.grid_basis + ". " + e.notes.slice(1).join(" ") + " Change the factors under “Emissions (CO2)” in the inputs.";
  }

  const PATH_NAMES = { constant_rate: "flat commodity price (escalation " , ens_projection: "Energistyrelsen projection", historical_trend: "historical trend (Eurostat 2015–25, real)" };
  function renderGas(r) {
    const P = r.periods.filter((p) => p.gas_commodity !== null && p.gas_commodity !== undefined);
    if (!P.length) { $("gas-card").hidden = true; return; }
    $("gas-card").hidden = false;
    const ds = [
      { label: "Commodity", data: P.map((p) => p.gas_commodity), backgroundColor: css("--s1") },
      { label: "CO₂ tax", data: P.map((p) => p.gas_co2_tax), backgroundColor: css("--heat") }];
    if (P.some((p) => p.gas_ets2 > 0)) ds.push({ label: "ETS2", data: P.map((p) => p.gas_ets2), backgroundColor: css("--bad") });
    ds.push({ type: "line", label: "Price the provider's share is calculated on", data: P.map((p) => p.contract_gas_price), borderColor: css("--ink"), borderDash: [6, 4], pointRadius: 3, stack: "contract", order: -1 });
    chart("ch-gas", { type: "bar", data: { labels: P.map((p) => String(p.year)), datasets: ds },
      options: { scales: { x: { stacked: true, ticks: { color: css("--ink-2") }, grid: { display: false } },
        y: { stacked: true, beginAtZero: true, title: { display: true, text: "DKK/MWh fuel", color: css("--ink-2") }, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } } } } });
    const path = currentValue("gas_price_path");
    const pathTxt = path === "constant_rate" ? "flat commodity price (escalation " + fmtPct(currentValue("fuel_price_escalation"), 1) + "/yr)" : PATH_NAMES[path];
    $("gas-note").textContent = "Path: " + pathTxt + ". CO₂-tax step-up " + (currentValue("gas_price_co2_tax_path") ? "on (rebate phase-out to 2030)" : "off (frozen at 2025)") +
      ". ETS2 " + (currentValue("ets2_carbon_price") > 0 ? "on from " + currentValue("ets2_start_year") : "off") + ". Change these under “Energy prices and operating costs”. The provider’s revenue is a share of the savings, so a higher gas price raises it.";
  }

  function dealIsActive(d) { return Object.entries(d.overrides).every(([k, v]) => currentValue(k) === v); }
  function applyDeal(d) {
    for (const [k, v] of Object.entries(d.overrides)) { if (state.base[k] === v) delete state.overrides[k]; else state.overrides[k] = v; }
    scheduleRun(true);
  }
  function renderDeals(r) {
    const D = r.deals || [];
    if (!D.length) { $("deal-card").hidden = true; return; }
    $("deal-card").hidden = false;
    const cy = r.periods.filter((p) => p.contract_active).length;
    const t1y = Math.min(currentValue("savings_share_tier1_years"), cy);
    $("deal-title").textContent = "Deal with the customer — which gas price the provider's share is calculated on (totals over the " + cy + "-year contract)";
    const head = el("tr", null, ["Deal", "What the contract says", "The provider", "Customer", "Extra vs locked", "Min DSCR", "NPV", ""].map((h, i) => el("th", { class: i >= 2 && i <= 6 ? "n" : null, text: h })));
    const rows = D.map((d) => {
      const on = dealIsActive(d);
      return el("tr", { class: on ? "strong" : null },
        el("td", { text: d.name }), el("td", { class: "small muted deal-terms", text: d.terms }),
        el("td", { class: "n", text: fmtM(d.provider_revenue, 1) + " mDKK" }),
        el("td", { class: "n", text: fmtM(d.customer_saving, 1) + " mDKK" }),
        el("td", { class: "n" + (d.extra_vs_locked > 0 ? " good" : ""), text: (d.extra_vs_locked > 0 ? "+" : "") + fmtM(d.extra_vs_locked, 1) + " mDKK" }),
        el("td", { class: "n" + (d.min_dscr !== null && d.min_dscr < r.summary.dscr_covenant ? " bad" : ""), text: fmtX(d.min_dscr) }),
        el("td", { class: "n", text: fmtM(d.npv_post_grant, 1) + " mDKK" }),
        el("td", null, on ? el("span", { class: "pill pass", text: "SHOWN" }) : (() => { const b = el("button", { class: "btn small", text: "Use this deal" }); b.addEventListener("click", () => applyDeal(d)); return b; })()));
    });
    const lenIn = el("input", { type: "number", id: "deal-years", min: "1", max: "30", step: "1", value: String(currentValue("contract_duration_years")) });
    lenIn.addEventListener("change", () => onChange("contract_duration_years", state.specs["contract_duration_years"], lenIn.value));
    const t1In = el("input", { type: "number", id: "deal-tier1", min: "0", max: "30", step: "1", value: String(currentValue("savings_share_tier1_years")) });
    t1In.addEventListener("change", () => onChange("savings_share_tier1_years", state.specs["savings_share_tier1_years"], t1In.value));
    const controls = el("div", { class: "row deal-controls" },
      el("div", { class: "field" }, el("label", { for: "deal-years", text: "Contract length (years)" }), lenIn),
      el("div", { class: "field" }, el("label", { for: "deal-tier1", text: "Years at the tier-1 share (" + fmtPct(currentValue("savings_share_tier1"), 0) + ")" }), t1In),
      el("span", { class: "small muted", text: "The model runs every contract year automatically (" + cy + " contract years + commissioning). After year " + t1y + " the provider's share drops to " + fmtPct(currentValue("savings_share_tier2"), 0) + "." }));
    $("deal-table").replaceChildren(controls, el("table", null, el("thead", null, head), el("tbody", null, rows)));
    $("deal-note").textContent = "Same heat pump and same total saving in every row — the deal only decides how the saving is split. The customer's saving always uses the actual gas price. Carbon pass-through captures the legislated CO₂-tax rise without taking commodity-price risk; full indexation also follows the market down (weaker early years). Each row reruns the model on your current inputs; “Use this deal” loads it into the whole page.";
  }

  // ------------------------------------------------------- investment case
  // Light palette for the PDF (the page itself follows light/dark mode).
  const LIGHT = { "--ink": "#231A15", "--ink-2": "#5E5149", "--ink-3": "#978A80", "--line": "#ECE3D9",
    "--s1": "#E4572E", "--s2": "#F3A712", "--s3": "#2A9D8F", "--s4": "#3D405B", "--s5": "#9C6ADE", "--s6": "#8AB17D",
    "--heat": "#C77A0A", "--good": "#1D8A6B", "--bad": "#C42B3B", "--warn": "#A86400" };
  const lightCss = (name) => LIGHT[name] || "#4A5753";
  const fmtM1 = (v) => (v === null || v === undefined) ? "–" : fmtM(v, 2) + " mDKK";
  const plug = (c, extra) => Object.assign({ legend: { labels: { color: c("--ink-2"), boxWidth: 14 } } }, extra || {});

  function axes(c, yExtra, xExtra) {
    return { x: Object.assign({ ticks: { color: c("--ink-2") }, grid: { display: false } }, xExtra || {}),
             y: Object.assign({ ticks: { color: c("--ink-2") }, grid: { color: c("--line") } }, yExtra || {}) };
  }
  function seriesColors(c) { return [c("--s1"), c("--s3"), c("--s4"), c("--s5"), c("--s6"), c("--s2"), c("--ink-3"), c("--good"), c("--warn")]; }
  // Every new chart is built by a function of (data, colour getter), so the
  // page and the PDF draw exactly the same picture.
  function pieConfig(items, c, kind) {
    const cols = seriesColors(c);
    return { type: "doughnut", data: { labels: items.map((x) => x.label), datasets: [{
      data: items.map((x) => x.value), borderWidth: 1, borderColor: "#FFFFFF",
      backgroundColor: items.map((x, i) => x.label === "Unfunded" ? c("--bad") : (kind === "sources" ? [c("--good"), c("--s4"), c("--s5")][i] || cols[i] : cols[i % cols.length])) }] },
      options: { interaction: { mode: "nearest", intersect: true }, cutout: "55%",
        plugins: { legend: { position: "right", labels: { color: c("--ink-2"), boxWidth: 12,
          generateLabels: (ch) => { const tot = items.reduce((a, x) => a + x.value, 0); return Chart.overrides.doughnut.plugins.legend.labels.generateLabels(ch).map((l, i) => Object.assign(l, { text: items[i].label + "  " + (tot ? (items[i].value / tot * 100).toFixed(1) : "0") + "%" })); } } },
          tooltip: { callbacks: { label: (ctx) => ctx.label + ": " + fmtDKK(ctx.parsed) + " DKK" } } },
        scales: {} } };
  }
  function paybackConfig(pb, c) {
    return { type: "line", data: { labels: pb.labels, datasets: [
      { label: "Cumulative cash flow", data: pb.cumulative, borderColor: c("--s1"), backgroundColor: c("--s1"), pointRadius: 3, tension: 0 },
      { label: "Cumulative, discounted at " + fmtPct(pb.discount_rate, 1), data: pb.cumulative_discounted, borderColor: c("--s3"), backgroundColor: c("--s3"), borderDash: [6, 4], pointRadius: 3, tension: 0 },
      { label: "Break-even line", data: pb.labels.map(() => 0), borderColor: c("--ink-3"), borderWidth: 1, pointRadius: 0 }] },
      options: { scales: axes(c, { ticks: Object.assign({ color: c("--ink-2") }, mdkkTicks) }) } };
  }
  function lcohConfig(l, c) {
    const comps = l.components_post_grant;
    const cols = [c("--s1"), c("--s4"), c("--s5"), c("--s6")];
    const ds = comps.map((x, i) => ({ label: x.label, data: [x.value, null], backgroundColor: cols[i % cols.length], stack: "s" }));
    ds.push({ label: "Gas (fuel + avoidable costs)", data: [null, l.gas_boiler], backgroundColor: c("--heat"), stack: "s" });
    return { type: "bar", data: { labels: ["Heat pump (after grant)", "Existing gas boiler"], datasets: ds },
      options: { indexAxis: "y", interaction: { mode: "nearest", intersect: true },
        plugins: plug(c, { tooltip: { callbacks: { label: (ctx) => ctx.dataset.label + ": " + fmtDKK(ctx.parsed.x) + " DKK/MWh" } } }),
        scales: { x: { stacked: true, beginAtZero: true, title: { display: true, text: "DKK per MWh of heat", color: c("--ink-2") }, ticks: { color: c("--ink-2") }, grid: { color: c("--line") } },
                  y: { stacked: true, ticks: { color: c("--ink-2") }, grid: { display: false } } } } };
  }
  function debtCapConfig(d, c) {
    const ep = d.rows.find((x) => x.method === "equal_principal"), sc = d.rows.find((x) => x.method === "sculpted");
    const cur = ep ? ep.current_loan : 0;
    return { type: "bar", data: { labels: ["Loan in this run", "Max, equal principal", "Max, sculpted at " + d.covenant.toFixed(2) + "x"],
      datasets: [{ label: "Loan (DKK)", data: [cur, ep ? ep.max_loan : null, sc ? sc.max_loan : null], backgroundColor: [c("--ink-3"), c("--s1"), c("--s4")] }] },
      options: { indexAxis: "y", plugins: { legend: { display: false }, tooltip: { callbacks: { label: (ctx) => fmtDKK(ctx.parsed.x) + " DKK" } } },
        scales: { x: { beginAtZero: true, ticks: Object.assign({ color: c("--ink-2") }, mdkkTicks), grid: { color: c("--line") } }, y: { ticks: { color: c("--ink-2") }, grid: { display: false } } } } };
  }
  function customerRows(r) { return r.periods.filter((p) => p.contract_active && p.baseline_cost !== null); }
  function customerConfig(r, c) {
    const P = customerRows(r);
    return { type: "bar", data: { labels: P.map((p) => p.label), datasets: [
      { label: "Electricity & other heat-pump costs", data: P.map((p) => p.hp_cost), backgroundColor: c("--s4"), stack: "c" },
      { label: "Provider fee", data: P.map((p) => p.revenue), backgroundColor: c("--s6"), stack: "c" },
      { label: "Customer keeps", data: P.map((p) => p.customer_net_saving), backgroundColor: c("--good"), stack: "c" },
      { type: "line", label: "Gas bill without the heat pump", data: P.map((p) => p.baseline_cost), borderColor: c("--heat"), backgroundColor: c("--heat"), borderDash: [6, 4], pointRadius: 3, stack: "line", order: -1 }] },
      options: { plugins: plug(c, { tooltip: { callbacks: { label: (ctx) => ctx.dataset.label + ": " + fmtDKK(ctx.parsed.y) + " DKK" } } }),
        scales: { x: { stacked: true, ticks: { color: c("--ink-2") }, grid: { display: false } },
                  y: { stacked: true, beginAtZero: true, ticks: Object.assign({ color: c("--ink-2") }, mdkkTicks), grid: { color: c("--line") } } } } };
  }
  const BE_METRICS = [["npv", "NPV = 0"], ["min_dscr", "Min DSCR = covenant"]];
  function beConfig(be, c) {
    const rows = be.rows;
    const val = (row, m) => row[m].status === "found" && row[m].change !== null ? row[m].change * 100 : null;
    return { type: "bar", data: { labels: rows.map((x) => x.label), datasets: [
      { label: "Until NPV = 0", data: rows.map((x) => val(x, "npv")), backgroundColor: c("--s1") },
      { label: "Until min DSCR = " + be.covenant.toFixed(2) + "x", data: rows.map((x) => val(x, "min_dscr")), backgroundColor: c("--s3") }] },
      options: { indexAxis: "y", interaction: { mode: "nearest", intersect: true },
        plugins: plug(c, { tooltip: { callbacks: { label: (ctx) => ctx.dataset.label + ": " + (ctx.parsed.x > 0 ? "+" : "") + ctx.parsed.x.toFixed(1) + "% from today" } } }),
        scales: { x: { title: { display: true, text: "% change from today's value before the test fails", color: c("--ink-2") }, ticks: { color: c("--ink-2"), callback: (v) => v + "%" }, grid: { color: c("--line") } },
                  y: { ticks: { color: c("--ink-2") }, grid: { display: false } } } } };
  }
  const TOR_FMT = { npv: (v) => fmtM(v, 2) + " mDKK", min_dscr: (v) => fmtX(v), irr: (v) => fmtPct(v, 1) };
  const TOR_NAME = { npv: "Project NPV (post-grant)", min_dscr: "Minimum DSCR", irr: "Project IRR (post-grant)" };
  function tornadoConfig(t, c) {
    const B = t.bars, base = t.base, sw = Math.round(t.swing * 100);
    const f = TOR_FMT[t.metric];
    const tick = t.metric === "npv" ? (v) => (v / 1e6).toFixed(1) + "m" : (t.metric === "irr" ? (v) => (v * 100).toFixed(0) + "%" : (v) => Number(v).toFixed(2) + "x");
    return { type: "bar", data: { labels: B.map((b) => b.label), datasets: [
      { label: "Input −" + sw + "%", data: B.map((b) => b.at_low === null ? null : [base, b.at_low]), backgroundColor: c("--s4") },
      { label: "Input +" + sw + "%", data: B.map((b) => b.at_high === null ? null : [base, b.at_high]), backgroundColor: c("--s3") }] },
      options: { indexAxis: "y", interaction: { mode: "nearest", intersect: true },
        plugins: plug(c, { tooltip: { callbacks: { label: (ctx) => ctx.dataset.label + ": " + f(ctx.raw[1]) } } }),
        scales: { x: { title: { display: true, text: TOR_NAME[t.metric] + " (today: " + f(base) + ")", color: c("--ink-2") }, ticks: { color: c("--ink-2"), callback: tick }, grid: { color: c("--line") } },
                  y: { stacked: true, ticks: { color: c("--ink-2") }, grid: { display: false } } } } };
  }

  function fmtUnit(unit, v) {
    if (v === null || v === undefined) return "–";
    if (unit === "pct") return fmtPct(v, 1);
    if (unit === "x") return v.toFixed(2);
    if (unit === "DKK") return fmtM(v, 2) + " mDKK";
    if (unit === "h/yr") return fmtDKK(v) + " h/yr";
    return fmtDKK(v) + " " + unit;
  }
  function beCellText(row, m) {
    const x = row[m];
    if (x.status === "found") return fmtUnit(row.unit, x.value) + " (" + (x.change > 0 ? "+" : "") + (x.change * 100).toFixed(1) + "%)";
    if (x.status === "no_effect") return "No effect";
    if (x.status === "always_above") return "Still passes at " + fmtUnit(row.unit, x.searched_to);
    if (x.status === "always_below") return "Fails even at " + fmtUnit(row.unit, x.searched_to);
    return "–";
  }

  function anaKey() { return JSON.stringify({ o: state.overrides, s: state.sizeLoan }); }
  state.ana = { debt: null, be: null, tor: null };

  function renderInvest(r) {
    if (!r || !r.ok) return;
    const ic = r.investment_case, su = ic.sources_uses;
    chart("ch-uses", pieConfig(su.uses, css, "uses"));
    chart("ch-sources", pieConfig(su.sources, css, "sources"));
    const n = Math.max(su.uses.length, su.sources.length);
    const rows = [];
    for (let i = 0; i < n; i++) {
      const u = su.uses[i], s = su.sources[i];
      rows.push(el("tr", null, el("td", { text: u ? u.label : "" }), el("td", { class: "n", text: u ? fmtDKK(u.value) : "" }), el("td", { class: "n", text: u ? fmtPct(u.value / su.total_uses, 1) : "" }),
        el("td", { class: s && s.label === "Unfunded" ? "bad" : null, text: s ? s.label : "" }), el("td", { class: "n" + (s && s.label === "Unfunded" ? " bad" : ""), text: s ? fmtDKK(s.value) : "" }),
        el("td", { class: "n", text: s ? fmtPct(s.value / su.total_uses, 1) : "" })));
    }
    rows.push(el("tr", { class: "strong" }, el("td", { text: "Total uses" }), el("td", { class: "n", text: fmtDKK(su.total_uses) }), el("td", { class: "n", text: "100.0%" }),
      el("td", { text: "Total sources" }), el("td", { class: "n", text: fmtDKK(su.total_sources + su.unfunded) }), el("td", { class: "n", text: fmtPct((su.total_sources + su.unfunded) / su.total_uses, 1) })));
    if (su.surplus > 5) rows.push(el("tr", null, el("td", { colspan: "3" }), el("td", { text: "of which surplus" }), el("td", { class: "n", text: fmtDKK(su.surplus) }), el("td")));
    $("su-table").replaceChildren(el("table", null, el("thead", null, el("tr", null, ["Uses", "DKK", "%", "Sources", "DKK", "%"].map((h, i) => el("th", { class: i % 3 ? "n" : null, text: h })))), el("tbody", null, rows)));

    const pb = ic.payback;
    const yrs = (v) => v === null ? "Not within horizon" : v.toFixed(1) + " years";
    $("pb-kpis").replaceChildren(
      kpi("Simple payback", yrs(pb.simple_years), "from the investment, incl. commissioning", pb.simple_years === null ? "bad" : ""),
      kpi("Discounted payback", yrs(pb.discounted_years), "at " + fmtPct(pb.discount_rate, 1), pb.discounted_years === null ? "bad" : ""),
      kpi("Cumulative cash flow, end", fmtM1(pb.cumulative[pb.cumulative.length - 1]), "undiscounted"),
      kpi("Discounted, end (= NPV)", fmtM1(pb.cumulative_discounted[pb.cumulative_discounted.length - 1]), "post-grant"));
    chart("ch-payback", paybackConfig(pb, css));
    $("pb-note").textContent = pb.note;

    const l = ic.lcoh;
    const diff = (l.gas_boiler !== null && l.heat_pump_post_grant !== null) ? l.gas_boiler - l.heat_pump_post_grant : null;
    $("lcoh-kpis").replaceChildren(
      kpi("LCOH heat pump, after grant", fmtDKK(l.heat_pump_post_grant) + " DKK/MWh", "levelized over " + l.years + " contract years", "good"),
      kpi("LCOH heat pump, before grant", fmtDKK(l.heat_pump_pre_grant) + " DKK/MWh", "without the grant"),
      kpi("Gas boiler", fmtDKK(l.gas_boiler) + " DKK/MWh", "fuel + avoidable non-fuel costs"),
      kpi("Heat pump is cheaper by", diff === null ? "–" : fmtDKK(diff) + " DKK/MWh", diff !== null && l.gas_boiler ? fmtPct(diff / l.gas_boiler, 0) + " below gas (after grant)" : "", diff !== null && diff > 0 ? "good" : "bad"));
    chart("ch-lcoh", lcohConfig(l, css));
    $("lcoh-note").textContent = l.notes.slice(1).join(" ");
  }

  async function loadDebtCap(force) {
    const key = anaKey();
    if (!force && state.ana.debt && state.ana.debt.key === key) { renderDebtCap(state.ana.debt.data); return state.ana.debt.data; }
    $("dc-note").textContent = "Calculating…";
    const d = await api("/api/analysis/debt-capacity", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan } });
    state.ana.debt = { key, data: d };
    renderDebtCap(d);
    return d;
  }
  function renderDebtCap(d) {
    const ep = d.rows.find((x) => x.method === "equal_principal"), sc = d.rows.find((x) => x.method === "sculpted");
    const head = (x) => x.headroom >= 0 ? "+" + fmtM(x.headroom) + " mDKK headroom over today's loan" : fmtM(x.headroom) + " mDKK — today's loan is above capacity";
    $("dc-kpis").replaceChildren(
      kpi("Loan in this run", fmtM1(ep.current_loan), "repayment: " + String(d.current_method).replace(/_/g, " ")),
      kpi("Max loan, equal principal", fmtM1(ep.max_loan), head(ep), ep.headroom >= 0 ? "good" : "bad"),
      kpi("Max loan, sculpted", fmtM1(sc.max_loan), head(sc), sc.headroom >= 0 ? "good" : "bad"),
      kpi("Covenant", fmtX(d.covenant), "min DSCR in every year"));
    chart("ch-debtcap", debtCapConfig(d, css));
    $("dc-note").textContent = "Sculpted: each year's repayment is sized so that year's DSCR equals the covenant — the most a lender could size at that covenant. Equal principal: the same repayment every year, so the weakest year sets the limit. Funding requirement " + fmtM1(d.funding_requirement) + "; grant " + fmtM1(d.grant) + " and equity " + fmtM1(d.equity) + " held as in this run.";
  }

  async function loadBreakEven(force) {
    const key = anaKey();
    if (!force && state.ana.be && state.ana.be.key === key) { renderBreakEven(state.ana.be.data); return state.ana.be.data; }
    $("be-status").textContent = "Calculating… (every point is a full model run, a few seconds)";
    $("run-be").disabled = true;
    try {
      const d = await api("/api/analysis/break-even", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan } });
      state.ana.be = { key, data: d };
      renderBreakEven(d);
      return d;
    } finally { $("run-be").disabled = false; }
  }
  function renderBreakEven(d) {
    $("be-status").textContent = "Loan " + (d.size_loan_to_gap ? "re-sized to close the funding gap at every point" : "held at today's amount") + ". Covenant " + fmtX(d.covenant) + ", discount rate " + fmtPct(d.discount_rate, 1) + ".";
    chart("ch-be", beConfig(d, css));
    const t = el("table", null, el("thead", null, el("tr", null, ["Input", "Today", "NPV today", "Break-even: NPV = 0", "Min DSCR today", "Break-even: min DSCR = " + d.covenant.toFixed(2) + "x"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null, d.rows.map((x) => el("tr", null, el("td", { text: x.label }), el("td", { class: "n", text: fmtUnit(x.unit, x.current) }),
        el("td", { class: "n" + (x.npv_now !== null && x.npv_now < 0 ? " bad" : ""), text: fmtM1(x.npv_now) }), el("td", { class: "n", text: beCellText(x, "npv") }),
        el("td", { class: "n" + (x.min_dscr_now !== null && x.min_dscr_now < d.covenant ? " bad" : ""), text: x.min_dscr_now === null ? "–" : fmtX(x.min_dscr_now) }), el("td", { class: "n", text: beCellText(x, "min_dscr") })))));
    $("be-table").replaceChildren(t);
  }

  async function loadTornado(force) {
    const key = anaKey(), metric = $("tor-metric").value, swing = Number($("tor-swing").value) / 100;
    if (!(swing >= 0.01 && swing <= 0.5)) { toast("Enter a change between 1 and 50%."); return null; }
    if (!force && state.ana.tor && state.ana.tor.key === key && state.ana.tor.metric === metric && state.ana.tor.swing === swing) { renderTornado(state.ana.tor.data); return state.ana.tor.data; }
    $("run-tor").disabled = true;
    try {
      const d = await api("/api/analysis/tornado", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan, metric, swing } });
      state.ana.tor = { key, metric, swing, data: d };
      renderTornado(d);
      return d;
    } finally { $("run-tor").disabled = false; }
  }
  function renderTornado(d) {
    chart("ch-tornado", tornadoConfig(d, css));
    const f = TOR_FMT[d.metric], sw = Math.round(d.swing * 100);
    $("tor-table").replaceChildren(el("table", null, el("thead", null, el("tr", null, ["Input", "Today", "−" + sw + "%", "Result", "+" + sw + "%", "Result", "Swing"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null, d.bars.map((b) => el("tr", null, el("td", { text: b.label }), el("td", { class: "n", text: fmtUnit(b.unit, b.current) }),
        el("td", { class: "n", text: fmtUnit(b.unit, b.low_input) }), el("td", { class: "n", text: b.at_low === null ? "–" : f(b.at_low) }),
        el("td", { class: "n", text: fmtUnit(b.unit, b.high_input) }), el("td", { class: "n", text: b.at_high === null ? "–" : f(b.at_high) }),
        el("td", { class: "n", text: f(b.swing) }))))));
  }

  function renderCustomer(r) {
    if (!r || !r.ok) return;
    const P = customerRows(r);
    if (!P.length) { $("cust-kpis").replaceChildren(kpi("Customer saving", "–", "no contract years in the horizon")); return; }
    const sum = (k) => P.reduce((a, p) => a + (p[k] || 0), 0);
    const t1 = currentValue("savings_share_tier1_years");
    const A = P.filter((p) => p.contract_year <= t1), B = P.filter((p) => p.contract_year > t1);
    const avg = (X) => X.length ? X.reduce((a, p) => a + p.customer_net_saving, 0) / X.length : null;
    const totNet = sum("customer_net_saving"), totBase = sum("baseline_cost");
    $("cust-kpis").replaceChildren(
      kpi("Customer keeps, whole contract", fmtM1(totNet), P.length + " contract years", totNet > 0 ? "good" : "bad"),
      kpi("Share of the gas bill saved", fmtPct(totBase ? totNet / totBase : null, 1), "after paying the provider's fee"),
      kpi("Per year, years 1–" + t1, A.length ? fmtM1(avg(A)) : "–", "Provider takes " + fmtPct(currentValue("savings_share_tier1"), 0) + " of the saving"),
      kpi("Per year, after year " + t1, B.length ? fmtM1(avg(B)) : "–", "Provider takes " + fmtPct(currentValue("savings_share_tier2"), 0) + " of the saving"));
    chart("ch-customer", customerConfig(r, css));
    $("cust-table").replaceChildren(el("table", null, el("thead", null, el("tr", null, ["Year", "Gas bill without heat pump", "Electricity & other HP costs", "Provider fee", "Customer keeps", "% of gas bill"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null, P.map((p) => el("tr", null, el("td", { text: p.label }), el("td", { class: "n", text: fmtDKK(p.baseline_cost) }), el("td", { class: "n", text: fmtDKK(p.hp_cost) }),
        el("td", { class: "n", text: fmtDKK(p.revenue) }), el("td", { class: "n" + (p.customer_net_saving < 0 ? " bad" : " ok"), text: fmtDKK(p.customer_net_saving) }),
        el("td", { class: "n", text: fmtPct(p.baseline_cost ? p.customer_net_saving / p.baseline_cost : null, 1) }))),
        el("tr", { class: "strong" }, el("td", { text: "Total" }), el("td", { class: "n", text: fmtDKK(totBase) }), el("td", { class: "n", text: fmtDKK(sum("hp_cost")) }),
          el("td", { class: "n", text: fmtDKK(sum("revenue")) }), el("td", { class: "n", text: fmtDKK(totNet) }), el("td", { class: "n", text: fmtPct(totBase ? totNet / totBase : null, 1) })))));
    $("cust-note").textContent = "The gas bill uses the actual gas price each year (commodity + CO₂ tax" + (currentValue("ets2_carbon_price") > 0 ? " + ETS2" : "") + ") and the customer's avoidable non-fuel costs. The provider's fee is its share of the saving under the deal selected on the Results tab.";
  }

  function refreshActiveAnalyses() {
    if (!state.result || !state.result.ok) return;
    const tab = state.tab;
    if (tab === "invest") loadDebtCap().catch((e) => { $("dc-note").textContent = e.message; });
    if (tab === "risk") {
      loadBreakEven().catch((e) => { $("be-status").textContent = e.message; });
      loadTornado().catch((e) => toast(e.message));
    }
  }

  // ------------------------------------------------------------- PDF export
  const PDF_CHARS = [[/₂/g, "2"], [/≥/g, ">="], [/≤/g, "<="], [/−/g, "-"], [/÷/g, "/"], [/×/g, "x"], [/[‘’]/g, "'"], [/[“”]/g, '"'], [/…/g, "..."], [/→/g, "->"], [/[^\x00-\xFF–—•€]/g, ""]];
  const pdfText = (s) => PDF_CHARS.reduce((a, [re, to]) => a.replace(re, to), String(s ?? ""));

  function renderOffscreen(config, w, h) {
    const cv = document.createElement("canvas");
    cv.width = w; cv.height = h;
    cv.style.cssText = "position:fixed;left:-10000px;top:0;width:" + w + "px;height:" + h + "px";
    document.body.append(cv);
    const cfg = Object.assign({}, config);
    cfg.options = Object.assign({ responsive: false, maintainAspectRatio: false, animation: false, devicePixelRatio: 3,
      interaction: { mode: "index", intersect: false }, plugins: { legend: { labels: { color: LIGHT["--ink-2"], boxWidth: 12 } } } }, config.options || {});
    cfg.options.plugins = Object.assign({ legend: { labels: { color: LIGHT["--ink-2"], boxWidth: 12 } } }, cfg.options.plugins || {});
    if (!cfg.options.scales && cfg.type !== "doughnut") cfg.options.scales = axes(lightCss);
    const ch = new Chart(cv, cfg);
    const url = cv.toDataURL("image/png");
    ch.destroy(); cv.remove();
    return url;
  }
  function cfadsConfig(r, c) {
    const P = r.periods.filter((p) => p.period > 0);
    return { type: "bar", data: { labels: P.map((p) => p.label), datasets: [
      { type: "line", label: "CFADS", data: P.map((p) => p.cfads), borderColor: c("--s1"), backgroundColor: c("--s1"), tension: 0, pointRadius: 3 },
      { label: "Debt service", data: P.map((p) => p.debt_service), backgroundColor: c("--s3") }] },
      options: { scales: axes(c, { ticks: Object.assign({ color: c("--ink-2") }, mdkkTicks) }) } };
  }
  function dscrConfig(r, c) {
    const P = r.periods.filter((p) => p.period > 0), cov = r.summary.dscr_covenant;
    return { type: "bar", data: { labels: P.map((p) => p.label), datasets: [
      { label: "DSCR", data: P.map((p) => p.dscr), backgroundColor: P.map((p) => (p.dscr !== null && p.dscr < cov) ? c("--bad") : c("--s2")) },
      { type: "line", label: "Covenant " + cov.toFixed(2) + "x", data: P.map(() => cov), borderColor: c("--heat"), borderDash: [6, 4], pointRadius: 0 }] },
      options: { scales: axes(c, { beginAtZero: true }) } };
  }
  function co2Config(e, c) {
    const P = e.periods;
    return { type: "bar", data: { labels: P.map((p) => String(p.year)), datasets: [
      { label: "Gas baseline (tCO2)", data: P.map((p) => p.baseline_t), backgroundColor: c("--heat") },
      { label: "Heat pump (tCO2)", data: P.map((p) => p.heat_pump_t), backgroundColor: c("--good") }] },
      options: { scales: axes(c, { beginAtZero: true }) } };
  }

  async function exportPdf() {
    const r = state.result;
    if (!r || !r.ok) { toast("Run the model first."); return; }
    const btn = $("export-pdf"); btn.disabled = true; const label = btn.textContent; btn.textContent = "Preparing PDF…";
    try {
      const [debt, be, tor] = await Promise.all([loadDebtCap(), loadBreakEven(), (async () => {
        const key = anaKey();
        if (state.ana.tor && state.ana.tor.key === key && state.ana.tor.metric === "npv") return state.ana.tor.data;
        return api("/api/analysis/tornado", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan, metric: "npv", swing: 0.15 } });
      })()]);
      buildPdf(r, debt, be, tor);
    } catch (e) { toast("PDF failed: " + e.message); }
    finally { btn.disabled = false; btn.textContent = label; }
  }

  function buildPdf(r, debt, be, tor) {
    const { jsPDF } = window.jspdf;
    const doc = new jsPDF({ unit: "mm", format: "a4", compress: true });
    const W = 210, H = 297, M = 14, CW = W - 2 * M;
    const INK = [35, 26, 21], INK2 = [94, 81, 73], ACC = [228, 87, 46], GOOD = [29, 138, 107], BAD = [180, 35, 24];
    let y = M;
    const allInputs = state.meta.groups.flatMap((g) => g.inputs.map((i) => Object.assign({ group: g.name }, i)));
    const placeholders = allInputs.filter((i) => i.placeholder).map((i) => i.label);
    const draft = placeholders.length > 0 || allInputs.some((i) => i.status === "TBD");
    const s = r.summary, v = r.viability, ic = r.investment_case;
    const today = new Date().toISOString().slice(0, 10);

    const newPage = () => { doc.addPage(); y = M; };
    const need = (h) => { if (y + h > H - M - 8) newPage(); };
    const h1 = (t, follow = 70) => { need(14 + follow); doc.setFont("helvetica", "bold"); doc.setFontSize(13); doc.setTextColor(...INK); doc.text(pdfText(t), M, y + 5); y += 8;
      doc.setDrawColor(...ACC); doc.setLineWidth(0.4); doc.line(M, y, M + CW, y); y += 4; };
    const para = (t, size = 8.5, color = INK2) => { doc.setFont("helvetica", "normal"); doc.setFontSize(size); doc.setTextColor(...color);
      const lines = doc.splitTextToSize(pdfText(t), CW); need(lines.length * size * 0.42 + 2); doc.text(lines, M, y + size * 0.35); y += lines.length * size * 0.42 + 2; };
    const img = (config, ratio = 0.42, wPx = 860) => { const hPx = Math.round(wPx * ratio); const url = renderOffscreen(config, wPx, hPx); const hmm = CW * ratio; need(hmm + 2); doc.addImage(url, "PNG", M, y, CW, hmm); y += hmm + 3; };
    const imgPair = (c1, c2, ratio = 0.62) => { const wPx = 500, hPx = Math.round(wPx * ratio), wmm = (CW - 6) / 2, hmm = wmm * ratio; need(hmm + 2);
      doc.addImage(renderOffscreen(c1, wPx, hPx), "PNG", M, y, wmm, hmm); doc.addImage(renderOffscreen(c2, wPx, hPx), "PNG", M + wmm + 6, y, wmm, hmm); y += hmm + 3; };
    const table = (head, body, opts = {}) => { doc.autoTable(Object.assign({ startY: y, head: [head.map(pdfText)], body: body.map((row) => row.map(pdfText)), margin: { left: M, right: M },
      styles: { font: "helvetica", fontSize: 7.5, cellPadding: 1.4, textColor: INK, lineColor: [213, 220, 217], lineWidth: 0.1 },
      headStyles: { fillColor: [234, 238, 236], textColor: INK2, fontStyle: "bold" }, alternateRowStyles: { fillColor: [248, 250, 249] },
      columnStyles: Object.fromEntries(head.map((_, i) => [i, { halign: i === 0 ? "left" : "right" }])) }, opts));
      y = doc.lastAutoTable.finalY + 4; };
    const kpiGrid = (items) => { const cols = 4, w = CW / cols, h = 15; const rows = Math.ceil(items.length / cols); need(rows * h + 2);
      items.forEach(([l, val, note, tone], i) => { const x = M + (i % cols) * w, yy = y + Math.floor(i / cols) * h;
        doc.setDrawColor(213, 220, 217); doc.setFillColor(255, 255, 255); doc.rect(x, yy, w, h);
        doc.setFont("helvetica", "normal"); doc.setFontSize(6.5); doc.setTextColor(123, 135, 131); doc.text(pdfText(l.toUpperCase()), x + 2, yy + 4);
        doc.setFont("helvetica", "bold"); doc.setFontSize(10.5); doc.setTextColor(...(tone === "good" ? GOOD : tone === "bad" ? BAD : INK)); doc.text(pdfText(val), x + 2, yy + 9.5);
        doc.setFont("helvetica", "normal"); doc.setFontSize(6.5); doc.setTextColor(...INK2); doc.text(doc.splitTextToSize(pdfText(note || ""), w - 4)[0] || "", x + 2, yy + 13); });
      y += rows * h + 4; };

    // ---- cover ----
    doc.setFont("helvetica", "bold"); doc.setFontSize(18); doc.setTextColor(...INK); doc.text("Calora · Heat pump feasibility report", M, y + 7); y += 11;
    doc.setFont("helvetica", "normal"); doc.setFontSize(9); doc.setTextColor(...INK2);
    doc.text(pdfText("Shared-savings model · report generated " + today + " · model version " + r.model_version + " · by " + (state.me ? state.me.name : "")), M, y + 3); y += 8;
    const ok = v.investor_test && v.bank_test;
    doc.setFillColor(...(ok ? [227, 241, 230] : [251, 231, 229])); doc.rect(M, y, CW, 16, "F");
    doc.setFont("helvetica", "bold"); doc.setFontSize(15); doc.setTextColor(...(ok ? GOOD : BAD)); doc.text(pdfText(v.verdict), M + 4, y + 7);
    doc.setFont("helvetica", "normal"); doc.setFontSize(8.5); doc.setTextColor(...INK);
    doc.text(pdfText((v.investor_test ? "PASS" : "FAIL") + " investor test: IRR " + fmtPct(s.irr_post_grant) + " vs " + fmtPct(v.hurdle, 1) + " hurdle"), M + 4, y + 12);
    doc.text(pdfText((v.bank_test ? "PASS" : "FAIL") + " bank test: min DSCR " + fmtX(s.min_dscr) + " vs " + fmtX(v.covenant) + " covenant"), M + 92, y + 12);
    y += 20;
    const pb = ic.payback, l = ic.lcoh;
    const co2 = r.emissions && r.emissions.ok ? r.emissions : null;
    kpiGrid([
      ["Funding requirement", fmtM1(s.funding_requirement), "total uses of funds"],
      ["Grant", fmtM1(s.grant), fmtPct(r.grant.rate, 0) + " of " + fmtM(r.grant.eligible_cost) + " mDKK" + (r.grant.expected ? "" : " (not counted)")],
      ["Loan", fmtM1(s.loan), String(s.repayment_method).replace(/_/g, " ")],
      ["Funding gap", fmtM1(s.funding_gap), s.funding_gap > 1 ? "shortfall" : "fully funded", s.funding_gap > 1 ? "bad" : "good"],
      ["Project NPV (post-grant)", fmtM1(s.npv_post_grant), "at " + fmtPct(s.discount_rate, 1), s.npv_post_grant > 0 ? "good" : "bad"],
      ["Project IRR (post-grant)", fmtPct(s.irr_post_grant), "pre-grant " + fmtPct(s.irr_pre_grant)],
      ["Min DSCR", fmtX(s.min_dscr), "covenant " + fmtX(s.dscr_covenant), v.bank_test ? "good" : "bad"],
      ["Whole-period DSCR", fmtX(s.whole_period_dscr), "sum CFADS / sum debt service"],
      ["Simple payback", pb.simple_years === null ? "n/a" : pb.simple_years.toFixed(1) + " yrs", "discounted " + (pb.discounted_years === null ? "n/a" : pb.discounted_years.toFixed(1) + " yrs")],
      ["LCOH heat pump", fmtDKK(l.heat_pump_post_grant) + " DKK/MWh", "gas boiler " + fmtDKK(l.gas_boiler) + " DKK/MWh"],
      ["Max loan at covenant", fmtM1(debt.rows.find((x) => x.method === "sculpted").max_loan), "sculpted; equal principal " + fmtM(debt.rows.find((x) => x.method === "equal_principal").max_loan) + " mDKK"],
      ["CO2 saved", co2 ? nfT.format(Math.round(co2.total_saved_t)) + " t" : "n/a", co2 ? fmtPct(co2.reduction, 0) + " below gas, whole horizon" : ""],
    ]);
    if (draft) para("WORKING DRAFT. Some inputs are still assumptions or placeholders" + (placeholders.length ? " (placeholder: " + placeholders.join(", ") + ")" : "") + ". See the input list at the end of this report for the status and source of every number.", 8, BAD);
    if (Object.keys(state.overrides).length) para("This report reflects " + Object.keys(state.overrides).length + " input(s) changed from the base case: " +
      Object.entries(state.overrides).map(([k, val]) => { const i = allInputs.find((x) => x.id === k); const sp = state.specs[k] || {}; return (i ? i.label : k) + " = " + (sp.display === "pct" ? fmtPct(val, 2) : (typeof val === "number" ? fmtDKK(val) : String(val))); }).join("; ") + ".", 8);
    const warns = (r.warnings || []).filter((x) => !/Funding surplus of [0-9,]{1,6} DKK/.test(x));
    if (warns.length) { para("Model warnings:", 8, INK); warns.forEach((w) => para("- " + w, 7.5)); }

    // ---- sources & uses ----
    h1("1. Sources & uses of funds");
    const su = ic.sources_uses;
    imgPair(pieConfig(su.uses, lightCss, "uses"), pieConfig(su.sources, lightCss, "sources"));
    const n = Math.max(su.uses.length, su.sources.length), body = [];
    for (let i = 0; i < n; i++) { const u = su.uses[i], so = su.sources[i];
      body.push([u ? u.label : "", u ? fmtDKK(u.value) : "", u ? fmtPct(u.value / su.total_uses, 1) : "", so ? so.label : "", so ? fmtDKK(so.value) : "", so ? fmtPct(so.value / su.total_uses, 1) : ""]); }
    body.push(["Total uses", fmtDKK(su.total_uses), "100.0%", "Total sources", fmtDKK(su.total_sources + su.unfunded), fmtPct((su.total_sources + su.unfunded) / su.total_uses, 1)]);
    table(["Uses", "DKK", "%", "Sources", "DKK", "%"], body, { columnStyles: { 0: { halign: "left" }, 1: { halign: "right" }, 2: { halign: "right" }, 3: { halign: "left" }, 4: { halign: "right" }, 5: { halign: "right" } } });

    // ---- debt service ----
    h1("2. Cash flow and debt service");
    img(cfadsConfig(r, lightCss), 0.38);
    img(dscrConfig(r, lightCss), 0.34);
    para(s.covenant_breach_periods.length ? "Below covenant in: " + s.covenant_breach_periods.map((p) => labelOf(p)).join(", ") + "." : "No year below the " + fmtX(s.dscr_covenant) + " covenant.");

    h1("3. Maximum debt capacity at the DSCR covenant");
    img(debtCapConfig(debt, lightCss), 0.26);
    table(["Repayment", "Max loan (DKK)", "Loan in this run (DKK)", "Headroom (DKK)", "Min DSCR at max"],
      debt.rows.map((x) => [x.method === "sculpted" ? "Sculpted at " + debt.covenant.toFixed(2) + "x" : "Equal principal", fmtDKK(x.max_loan), fmtDKK(x.current_loan), fmtDKK(x.headroom), fmtX(x.min_dscr_at_max)]));
    para("Largest loan with no year below the covenant and the loan repaid within the horizon; grant and equity held as in this run.");

    h1("4. Payback period");
    img(paybackConfig(pb, lightCss), 0.36);
    para("Simple payback: " + (pb.simple_years === null ? "not within the horizon" : pb.simple_years.toFixed(1) + " years") + ". Discounted payback (" + fmtPct(pb.discount_rate, 1) + "): " + (pb.discounted_years === null ? "not within the horizon" : pb.discounted_years.toFixed(1) + " years") + ". " + pb.note);

    h1("5. Levelized cost of heat (LCOH)");
    img(lcohConfig(l, lightCss), 0.24);
    table(["Item", "DKK per MWh of heat"], [...l.components_post_grant.map((x) => [x.label, fmtDKK(x.value)]),
      ["Heat pump LCOH, after grant", fmtDKK(l.heat_pump_post_grant)], ["Heat pump LCOH, before grant", fmtDKK(l.heat_pump_pre_grant)], ["Existing gas boiler", fmtDKK(l.gas_boiler)]]);
    para(l.notes.join(" "));

    h1("6. What the customer saves");
    img(customerConfig(r, lightCss), 0.4);
    const P = customerRows(r);
    const tot = (k) => P.reduce((a, p) => a + (p[k] || 0), 0);
    table(["Year", "Gas bill without HP", "Electricity & other HP costs", "Provider fee", "Customer keeps", "% of gas bill"],
      [...P.map((p) => [p.label, fmtDKK(p.baseline_cost), fmtDKK(p.hp_cost), fmtDKK(p.revenue), fmtDKK(p.customer_net_saving), fmtPct(p.baseline_cost ? p.customer_net_saving / p.baseline_cost : null, 1)]),
       ["Total", fmtDKK(tot("baseline_cost")), fmtDKK(tot("hp_cost")), fmtDKK(tot("revenue")), fmtDKK(tot("customer_net_saving")), fmtPct(tot("baseline_cost") ? tot("customer_net_saving") / tot("baseline_cost") : null, 1)]]);

    h1("7. Break-even analysis");
    img(beConfig(be, lightCss), 0.42);
    table(["Input", "Today", "NPV = 0 at", "Min DSCR = " + be.covenant.toFixed(2) + "x at"], be.rows.map((x) => [x.label, fmtUnit(x.unit, x.current), beCellText(x, "npv"), beCellText(x, "min_dscr")]));
    para("Each value is where the test stops passing, one input at a time, everything else as in this run (loan " + (be.size_loan_to_gap ? "re-sized to close the funding gap" : "held") + "). NPV = 0 is the same as IRR = discount rate.");

    h1("8. Tornado chart - project NPV, inputs ±" + Math.round(tor.swing * 100) + "%");
    img(tornadoConfig(tor, lightCss), 0.5);
    table(["Input", "Today", "NPV at -" + Math.round(tor.swing * 100) + "%", "NPV at +" + Math.round(tor.swing * 100) + "%", "Swing"],
      tor.bars.map((b) => [b.label, fmtUnit(b.unit, b.current), b.at_low === null ? "–" : fmtM1(b.at_low), b.at_high === null ? "–" : fmtM1(b.at_high), fmtM1(b.swing)]));

    if (co2) {
      h1("9. CO2: gas baseline vs heat pump");
      img(co2Config(co2, lightCss), 0.34);
      para("CO2 saved: " + nfT.format(Math.round(co2.first_year_saved_t)) + " t in the first year, " + nfT.format(Math.round(co2.total_saved_t)) + " t over the horizon (" + fmtPct(co2.reduction, 0) + " below the gas baseline). Abatement cost: " + (co2.abatement_cost === null ? "n/a" : nfT.format(Math.round(co2.abatement_cost)) + " DKK/t") + ". Grid factor: " + co2.grid_basis + ".");
    }

    // ---- year by year (landscape) ----
    doc.addPage("a4", "landscape"); y = M;
    const LW = 297 - 2 * M;
    doc.setFont("helvetica", "bold"); doc.setFontSize(13); doc.setTextColor(...INK); doc.text(pdfText((co2 ? "10" : "9") + ". Year by year (mDKK)"), M, y + 5); y += 9;
    const lines = [["Revenue to the provider", "revenue"], ["O&M (Provider side)", "opex", -1], ["Corporate overhead", "overhead", -1], ["Payroll", "payroll", -1], ["EBITDA", "ebitda"],
      ["Tax", "tax", -1], ["CFADS", "cfads"], ["Interest", "interest", -1], ["Principal", "principal", -1], ["Debt service", "debt_service", -1], ["DSCR", "dscr", 0],
      ["Cash after debt service", "cash_after_debt_service"], ["Loan balance, year end", "debt_closing"], ["Cash balance, year end", "closing_cash"], ["Customer keeps", "customer_net_saving"]];
    doc.autoTable({ startY: y, margin: { left: M, right: M }, head: [["", ...r.periods.map((p) => pdfText(p.label))]],
      body: lines.map(([name, key, sign]) => [name, ...r.periods.map((p) => { const val = p[key]; if (key === "dscr") return val === null ? "–" : val.toFixed(2);
        return val === null || val === undefined ? "–" : ((sign === -1 && val ? -val : val) / 1e6).toFixed(2); })]),
      styles: { font: "helvetica", fontSize: 7, cellPadding: 1.2, textColor: INK, halign: "right", lineColor: [213, 220, 217], lineWidth: 0.1 },
      headStyles: { fillColor: [234, 238, 236], textColor: INK2 }, columnStyles: { 0: { halign: "left", cellWidth: 42 } }, tableWidth: LW });

    // ---- inputs ----
    doc.addPage("a4", "portrait"); y = M;
    h1("Inputs, status and source");
    const valTxt = (i) => { const val = currentValue(i.id); const sp = i.spec; if (sp.display === "pct") return fmtPct(val, 2); if (typeof val === "number") return fmtDKK(val); return String(val ?? "–"); };
    table(["Input", "Value", "Unit", "Status", "Source"], allInputs.map((i) => [i.label + (Object.prototype.hasOwnProperty.call(state.overrides, i.id) ? " *" : ""), valTxt(i),
      i.spec.display === "pct" ? "%" : (i.unit || ""), i.placeholder ? "placeholder" : i.status, (i.source || "–").slice(0, 220)]),
      { styles: { font: "helvetica", fontSize: 6.5, cellPadding: 1.1, textColor: INK, lineColor: [213, 220, 217], lineWidth: 0.1, overflow: "linebreak" },
        columnStyles: { 0: { cellWidth: 50, halign: "left" }, 1: { cellWidth: 24, halign: "right" }, 2: { cellWidth: 16, halign: "left" }, 3: { cellWidth: 18, halign: "left" }, 4: { halign: "left" } } });
    para("* changed from the base case for this report. Results are calculated by the Python model (version " + r.model_version + "); the same code produces the Excel workbook.", 7.5);

    // ---- footer + draft mark on every page ----
    const pages = doc.getNumberOfPages();
    for (let p = 1; p <= pages; p++) {
      doc.setPage(p);
      const pw = doc.internal.pageSize.getWidth(), ph = doc.internal.pageSize.getHeight();
      if (draft) { doc.setFont("helvetica", "bold"); doc.setFontSize(9); doc.setTextColor(...BAD); doc.text("DRAFT", pw - M, 8, { align: "right" }); }
      doc.setFont("helvetica", "normal"); doc.setFontSize(7); doc.setTextColor(123, 135, 131);
      doc.text(pdfText("Calora · " + today + " · model " + r.model_version), M, ph - 7);
      doc.text("Page " + p + " of " + pages, pw - M, ph - 7, { align: "right" });
    }
    doc.save("feasibility_report_" + today + ".pdf");
  }

  // ---------------------------------------------------------- sensitivity
  function fillSensVars() {
    const sel = $("sens-var"); sel.replaceChildren();
    const og1 = el("optgroup", { label: "Combined" });
    for (const [k, v] of Object.entries(state.meta.virtual_variables)) og1.append(el("option", { value: k, text: v }));
    sel.append(og1);
    for (const g of state.meta.groups) {
      const og = el("optgroup", { label: g.name });
      for (const i of g.inputs) if (i.spec.editable && (i.spec.kind === "number" || i.spec.kind === "int") && i.id !== "loan_amount") og.append(el("option", { value: i.id, text: i.label }));
      if (og.children.length) sel.append(og);
    }
    sel.value = "system_cop"; presetRange();
    sel.addEventListener("change", presetRange);
  }
  function varSpec(id) { if (id === "capex_total") return { display: "dkk" }; if (id === "om_total_pct") return { display: "pct" }; return state.specs[id]; }
  function presetRange() {
    const id = $("sens-var").value; const sp = varSpec(id);
    let base;
    if (id === "capex_total") base = currentValue("capex_equipment") + currentValue("capex_installation_integration");
    else if (id === "om_total_pct") base = (currentValue("provider_paid_maintenance_cost") + currentValue("provider_paid_repair_reserve_cost")) / (currentValue("capex_equipment") + currentValue("capex_installation_integration"));
    else base = currentValue(id);
    const inp = state.meta.groups.flatMap((g) => g.inputs).find((i) => i.id === id);
    let lo = inp && inp.low !== null ? inp.low : base * 0.8, hi = inp && inp.high !== null ? inp.high : base * 1.2;
    if (id === "om_total_pct") { lo = 0.02; hi = 0.06; }
    if (!base && !(inp && inp.low !== null)) { lo = 0; hi = sp.display === "pct" ? 0.1 : 1; }
    const f = (v) => sp.display === "pct" ? +(v * 100).toFixed(4) : +v.toFixed(sp.display === "dkk" ? 0 : 4);
    $("sens-from").value = f(Math.min(lo, hi)); $("sens-to").value = f(Math.max(lo, hi));
  }
  async function runSensitivity() {
    const id = $("sens-var").value, sp = varSpec(id);
    const a = Number($("sens-from").value), b = Number($("sens-to").value), n = Math.round(Number($("sens-steps").value));
    if (!Number.isFinite(a) || !Number.isFinite(b) || !(n >= 2 && n <= 41)) { toast("Enter a valid range and 2–41 points."); return; }
    const conv = (v) => sp.display === "pct" ? v / 100 : v;
    const values = Array.from({ length: n }, (_, k) => conv(a + (b - a) * k / (n - 1)));
    if (sp.kind === "int") for (let k = 0; k < values.length; k++) values[k] = Math.round(values[k]);
    $("run-sens").disabled = true;
    try {
      const res = await api("/api/analysis/sensitivity", { method: "POST", body: { overrides: state.overrides, size_loan_to_gap: state.sizeLoan, variable: id, values } });
      const fmtV = (v) => sp.display === "pct" ? fmtPct(v, 2) : (sp.display === "dkk" ? fmtDKK(v) : String(+v.toFixed(4)));
      const cov = state.result && state.result.ok ? state.result.summary.dscr_covenant : 1.2;
      $("sens-chart-box").hidden = false;
      chart("ch-sens", { type: "line", data: { labels: res.points.map((p) => fmtV(p.value)), datasets: [
        { label: "Min DSCR", data: res.points.map((p) => p.min_dscr), borderColor: css("--s1"), backgroundColor: css("--s1"), yAxisID: "y" },
        { label: "Covenant", data: res.points.map(() => cov), borderColor: css("--heat"), borderDash: [6, 4], pointRadius: 0, yAxisID: "y" },
        { label: "NPV (mDKK)", data: res.points.map((p) => p.npv_post_grant / 1e6), borderColor: css("--s4"), backgroundColor: css("--s4"), yAxisID: "y2" }] },
        options: { scales: { y: { position: "left", title: { display: true, text: "DSCR (x)", color: css("--ink-2") }, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } },
          y2: { position: "right", title: { display: true, text: "NPV (mDKK)", color: css("--ink-2") }, ticks: { color: css("--ink-2") }, grid: { display: false } },
          x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
      // V = viable (investor test: IRR at or above the hurdle and NPV > 0); B = bankable (bank test: no DSCR covenant breach).
      const hurdle0 = state.result && state.result.ok ? state.result.summary.discount_rate : currentValue("discount_rate_project");
      const vb = (p) => {
        if (p.ok === false) return el("td", { class: "n", text: "–" });
        const hurdle = id === "discount_rate_project" ? p.value : hurdle0;
        const v = p.irr_post_grant !== null && p.irr_post_grant >= hurdle && p.npv_post_grant > 0;
        const b = !p.covenant_breach_periods.length && p.min_dscr !== null;
        const tag = (ok, letter, why) => el("span", { style: "font-weight:700;color:var(--" + (ok ? "good" : "bad") + ")", title: why }, letter);
        return el("td", { class: "n" }, tag(v, "V", v ? "Viable: IRR " + fmtPct(p.irr_post_grant) + " is at or above the hurdle " + fmtPct(hurdle) + " and NPV is positive" : "Not viable: IRR below the hurdle " + fmtPct(hurdle) + " or NPV not positive"),
          " ", tag(b, "B", b ? "Bankable: no year below the DSCR covenant" : "Not bankable: DSCR below the covenant in " + p.covenant_breach_periods.length + " period(s)"));
      };
      const t = el("table", null, el("thead", null, el("tr", null, ["Value", "V / B", "Loan (DKK)", "NPV (DKK)", "IRR", "Min DSCR", "Years below covenant", "Cash after debt service (DKK)"].map((h, i) => el("th", { class: i ? "n" : null, text: h, title: h === "V / B" ? "V = viable (IRR at or above the hurdle, NPV > 0). B = bankable (DSCR never below the covenant). Green = yes, red = no." : null })))),
        el("tbody", null, res.points.map((p) => el("tr", null, el("td", { class: "n", text: fmtV(p.value) }), vb(p), el("td", { class: "n", text: fmtDKK(p.loan) }), el("td", { class: "n", text: fmtDKK(p.npv_post_grant) }),
          el("td", { class: "n", text: fmtPct(p.irr_post_grant) }), el("td", { class: "n" + (p.covenant_breach_periods.length ? " bad" : ""), text: fmtX(p.min_dscr) }),
          el("td", { class: "n", text: p.covenant_breach_periods.length ? p.covenant_breach_periods.map(labelOf).join(", ") : "none" }), el("td", { class: "n", text: fmtDKK(p.cash_after_debt_service_total) })))));
      $("sens-table").replaceChildren(t);
    } catch (e) { toast(e.message); } finally { $("run-sens").disabled = false; }
  }
  async function runGrantGrid() {
    const rates = $("grant-rates").value.split(/[,;\s]+/).filter(Boolean).map((x) => Number(x) / 100);
    if (!rates.length || rates.some((x) => !Number.isFinite(x) || x < 0 || x > 1) || rates.length > 11) { toast("Enter up to 11 grant rates between 0 and 100."); return; }
    $("run-grant").disabled = true;
    try {
      const res = await api("/api/analysis/grant-scenarios", { method: "POST", body: { overrides: state.overrides, rates } });
      const cov = state.result && state.result.ok ? state.result.summary.dscr_covenant : 1.2;
      const hurdle = state.result && state.result.ok ? state.result.summary.discount_rate : 0.08;
      const target = currentValue("sculpting_target_dscr");
      const verdict = (row) => {
        const e = row.equal_principal, s = row.sculpted;
        const inv = e.irr_post_grant !== null && e.irr_post_grant >= hurdle && e.npv_post_grant > 0;
        if (!inv) return ["fail", "Not viable"];
        if (!e.covenant_breach_periods.length) return ["pass", "Viable"];
        if (!s.covenant_breach_periods.length) return ["pass", "Viable with sculpted loan"];
        return ["fail", "Fails bank test"];
      };
      const t = el("table", null, el("thead", null, el("tr", null, ["Grant", "Grant (DKK)", "Loan (DKK)", "IRR", "NPV (DKK)", "Min DSCR equal principal", "Min DSCR sculpted " + target.toFixed(2) + "x", "Verdict"].map((h, i) => el("th", { class: i && i < 7 ? "n" : null, text: h })))),
        el("tbody", null, res.rows.map((row) => { const e = row.equal_principal, s = row.sculpted, [c, v] = verdict(row);
          return el("tr", null, el("td", { text: fmtPct(row.grant_rate, 0) }), el("td", { class: "n", text: fmtDKK(e.grant) }), el("td", { class: "n", text: fmtDKK(e.loan) }),
            el("td", { class: "n", text: fmtPct(e.irr_post_grant) }), el("td", { class: "n", text: fmtDKK(e.npv_post_grant) }),
            el("td", { class: "n" + (e.covenant_breach_periods.length ? " bad" : ""), text: fmtX(e.min_dscr) }),
            el("td", { class: "n" + (s.covenant_breach_periods.length ? " bad" : ""), text: fmtX(s.min_dscr) }),
            el("td", null, el("span", { class: "pill " + c, text: v }))); })));
      $("grant-table").replaceChildren(t);
      $("grant-chart-box").hidden = false;
      chart("ch-grant", { type: "bar", data: { labels: res.rows.map((r) => fmtPct(r.grant_rate, 0)), datasets: [
        { label: "Min DSCR equal principal", data: res.rows.map((r) => r.equal_principal.min_dscr), backgroundColor: css("--s2") },
        { label: "Min DSCR sculpted", data: res.rows.map((r) => r.sculpted.min_dscr), backgroundColor: css("--s1") },
        { type: "line", label: "Covenant", data: res.rows.map(() => cov), borderColor: css("--heat"), borderDash: [6, 4], pointRadius: 0 }] },
        options: { scales: { y: { beginAtZero: true, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    } catch (e) { toast(e.message); } finally { $("run-grant").disabled = false; }
  }


  // -------------------------------------------------------------- no grant
  const numList = (id, scale = 1) => $(id).value.split(/[,;\s]+/).filter(Boolean).map((x) => Number(x) * scale);
  function ngVerdict(r) {
    if (!r.investor_test) return ["fail", "Fails investor test"];
    if (r.full_loan_bank_test) return ["pass", "Viable, loan only"];
    if (r.covers_full_need) return ["pass", "Viable with sculpted loan"];
    return ["fail", "Needs " + fmtM(r.remaining_need, 1) + "m more"];
  }
  async function runNoGrant() {
    const body = { overrides: state.overrides, contract_years: numList("ng-contract"), tenor_years: numList("ng-tenor"),
      tier1_years: numList("ng-tier1"), tier2_shares: numList("ng-tier2", 0.01) };
    if (Object.values(body).some((v) => Array.isArray(v) && (!v.length || v.some((x) => !Number.isFinite(x))))) { toast("Enter numbers separated by commas."); return; }
    $("run-ng").disabled = true; $("run-ng").textContent = "Running…"; setStatus("Running no-grant grid…", "busy");
    try {
      const res = await api("/api/analysis/no-grant", { method: "POST", body });
      state.noGrant = res; renderNoGrant(res); setStatus("Up to date · model " + res.model_version);
    } catch (e) { toast(e.detail && e.detail.fields ? Object.values(e.detail.fields).join("; ") : e.message); setStatus("Ready"); }
    finally { $("run-ng").disabled = false; $("run-ng").textContent = "Run"; }
  }
  function renderNoGrant(res) {
    const R = res.rows;
    $("ng-assumptions").textContent = "Grant 0%. Loan capacity at the sculpting target of " + res.sculpting_target.toFixed(2) + "x (change it under Debt and equity); covenant " +
      res.covenant.toFixed(2) + "x; investor hurdle " + fmtPct(res.hurdle) + ". Horizon = contract + " + res.delay_years + " commissioning year(s). O&M, prices and escalation continue as in the current inputs for the whole contract; no major overhaul or residual value is modelled." +
      (res.skipped_longer_tenor ? " " + res.skipped_longer_tenor + " tenor/contract pair(s) skipped because the tenor is longer than the contract." : "");
    // headline: the viable case, else the investor-passing case with the least left to fund
    const ok = R.filter((r) => r.investor_test);
    const best = ok.slice().sort((a, b) => a.remaining_need - b.remaining_need || a.contract_years - b.contract_years)[0];
    const hl = $("ng-headline"); hl.hidden = false;
    if (!best) { hl.className = "verdict bad"; hl.replaceChildren(el("span", { class: "big", text: "No combination passes" }), el("span", { class: "small", text: "None of these combinations reaches the " + fmtPct(res.hurdle) + " hurdle without a grant." })); }
    else {
      const [c] = ngVerdict(best);
      hl.className = "verdict " + (c === "pass" ? "good" : "bad");
      hl.replaceChildren(el("span", { class: "big", text: c === "pass" ? "Financeable without grant" : "Not fully financeable by debt" }),
        el("span", { class: "small", text: "Closest case: " + best.contract_years + "-year contract, " + best.tier1_years + " years at tier 1, then " + fmtPct(best.tier2_share, 0) +
          ", " + best.tenor_years + "-year loan. The loan carries " + fmtM(best.max_loan, 1) + "m of the " + fmtM(best.funding_requirement, 1) + "m need (" + fmtPct(best.debt_share, 0) + ")" +
          (best.remaining_need > 0 ? "; " + fmtM(best.remaining_need, 1) + "m must come from elsewhere." : ".") + " Project IRR " + fmtPct(best.irr) + "." }));
    }
    // matrices: tenor = contract, one per tier-2 share
    const shares = [...new Set(R.map((r) => r.tier2_share))], contracts = [...new Set(R.map((r) => r.contract_years))], t1s = [...new Set(R.map((r) => r.tier1_years))];
    const mats = shares.map((sh) => {
      const rowsHere = contracts.filter((c) => R.some((r) => r.tier2_share === sh && r.contract_years === c && r.tenor_years === c));
      if (!rowsHere.length) return null;
      const t = el("table", null, el("thead", null, el("tr", null, el("th", { text: "Contract / tenor" }), t1s.map((y) => el("th", { class: "n", text: y + " yrs tier 1" })))),
        el("tbody", null, rowsHere.map((c) => el("tr", null, el("td", { text: c + " years" }), t1s.map((y) => {
          const r = R.find((x) => x.tier2_share === sh && x.contract_years === c && x.tenor_years === c && x.tier1_years === y);
          if (!r) return el("td", { class: "n muted", text: "–" });
          const cls = !r.investor_test ? "n bad" : (r.remaining_need <= 0 ? "n good-cell" : "n");
          return el("td", { class: cls, title: "IRR " + fmtPct(r.irr) + " · max loan " + fmtM(r.max_loan, 1) + "m", text: r.investor_test ? fmtM(r.remaining_need, 1) : "IRR" });
        })))));
      return el("div", null, el("div", { class: "eyebrow", text: "Tier 2: " + fmtPct(sh, 0) + " to the provider / " + fmtPct(1 - sh, 0) + " to customer" }), el("div", { class: "tbl" }, t));
    }).filter(Boolean);
    $("ng-matrix-card").hidden = !mats.length; $("ng-matrices").replaceChildren(...mats);
    // chart: still-to-fund vs years at tier 1, one line per contract (tenor = contract), first tier-2 share
    const sh0 = shares[shares.length - 1];
    const lines = contracts.map((c, i) => ({ label: c + "-year contract", data: t1s.map((y) => { const r = R.find((x) => x.tier2_share === sh0 && x.contract_years === c && x.tenor_years === c && x.tier1_years === y); return r ? r.remaining_need : null; }),
      borderColor: css(["--s1", "--s3", "--s4", "--s5", "--s6", "--s2"][i % 6]), backgroundColor: css(["--s1", "--s3", "--s4", "--s5", "--s6", "--s2"][i % 6]), spanGaps: true })).filter((d) => d.data.some((v) => v !== null));
    $("ng-chart-card").hidden = !lines.length;
    if (lines.length) {
      $("ng-chart-title").textContent = "Still to fund after the maximum loan vs years at tier 1 (tier 2 " + fmtPct(sh0, 0) + ", tenor = contract, DKK)";
      chart("ch-ng", { type: "line", data: { labels: t1s.map((y) => y + " yrs"), datasets: lines }, options: { scales: { y: { beginAtZero: true, ticks: Object.assign({ color: css("--ink-2") }, mdkkTicks), grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    }
    // full table
    const heads = ["Contract", "Tenor", "Tier-1 yrs", "Tier 2", "IRR", "NPV (DKK)", "Min DSCR, full loan, equal principal", "Max loan at " + res.sculpting_target.toFixed(2) + "x (DKK)", "Debt share", "Still to fund (DKK)", "Verdict", ""];
    const t = el("table", null, el("thead", null, el("tr", null, heads.map((h, i) => el("th", { class: i >= 4 && i <= 9 ? "n" : null, text: h })))),
      el("tbody", null, R.map((r) => { const [c, v] = ngVerdict(r);
        return el("tr", null, el("td", { class: "num", text: r.contract_years + "y" }), el("td", { class: "num", text: r.tenor_years + "y" }), el("td", { class: "num", text: String(r.tier1_years) }),
          el("td", { class: "num", text: fmtPct(r.tier2_share, 0) }), el("td", { class: "n" + (r.investor_test ? "" : " bad"), text: fmtPct(r.irr) }), el("td", { class: "n", text: fmtDKK(r.npv) }),
          el("td", { class: "n" + (r.full_loan_bank_test ? "" : " bad"), text: fmtX(r.full_loan_min_dscr) }), el("td", { class: "n", text: fmtDKK(r.max_loan) }),
          el("td", { class: "n", text: fmtPct(r.debt_share, 0) }), el("td", { class: "n", text: fmtDKK(r.remaining_need) }),
          el("td", null, el("span", { class: "pill " + c, text: v })),
          el("td", null, el("button", { class: "btn small", text: "Open", onclick: () => openNoGrantCase(r) }))); })));
    $("ng-table-card").hidden = false; $("ng-table").replaceChildren(t);
  }
  function openNoGrantCase(r) {
    state.overrides = Object.assign({}, state.overrides, r.overrides, { loan_repayment_method: "sculpted", loan_amount: r.max_loan, equity_contribution: Math.ceil(r.remaining_need) });
    state.sizeLoan = false; $("size-loan").checked = false; state.fieldErrors = {};
    renderInputs(); scheduleRun(true); selectTab("results");
    toast("Opened: no grant, " + r.contract_years + "-year contract, loan at its maximum; the rest (" + fmtM(r.remaining_need, 1) + "m) entered as equity.");
  }

  // ------------------------------------------------------------ grants x size
  const GS_VERDICT = { pass: "Passes both tests", pass_sculpted: "Passes with sculpted repayment", fail_bank: "Fails the bank test",
    fail_investor: "Fails the investor test", not_eligible: "Not eligible", error: "Model error" };
  async function initGrants() {
    if (state.grantPrograms) return;
    state.grantPrograms = await api("/api/grant-programs");
    const P = state.grantPrograms.programs;
    $("gs-program").replaceChildren(...Object.entries(P).map(([k, v]) => el("option", { value: k, text: v.name })));
    $("gs-sizes").value = state.grantPrograms.default_sizes_mw.join(", ");
    $("gs-curve").value = state.grantPrograms.default_capex_curve.map(([a, b]) => a + ":" + b).join(", ");
    onGrantProgram();
  }
  function gsMyRate() {
    const prog = state.grantPrograms.programs[$("gs-program").value];
    const cat = prog.categories[$("gs-category").value] || Object.values(prog.categories)[0];
    return cat.rates[$("gs-enterprise").value];
  }
  function onGrantProgram() {
    const key = $("gs-program").value, prog = state.grantPrograms.programs[key];
    const cats = Object.entries(prog.categories);
    $("gs-category").replaceChildren(...cats.map(([k, c]) => el("option", { value: k, text: c.label })));
    $("gs-cat-field").hidden = key !== "erhvervspuljen"; $("gs-ent-field").hidden = key !== "erhvervspuljen";
    $("gs-rates").value = prog.default_rates.map((r) => +(r * 100).toFixed(2)).join(", ");
    $("gs-rates").disabled = key === "none";
    $("gs-info").replaceChildren(
      prog.payment ? el("div", null, el("b", { text: "Payment: " }), prog.payment) : null,
      prog.notes.length ? el("ul", null, prog.notes.map((n) => el("li", { text: n }))) : null,
      prog.source ? el("div", { text: "Source: " + prog.source }) : null);
    $("gs-matrix-card").hidden = true;
  }
  function parseCurve(txt) {
    return txt.split(/[,;]+/).map((x) => x.trim()).filter(Boolean).map((pair) => pair.split(/[:=\s]+/).map(Number));
  }
  async function runGrantSize() {
    const program = $("gs-program").value;
    const body = { overrides: state.overrides, program, rates: program === "none" ? [0] : numList("gs-rates", 0.01),
      sizes_mw: numList("gs-sizes"), capex_curve: parseCurve($("gs-curve").value) };
    if ([body.rates, body.sizes_mw].some((v) => !v.length || v.some((x) => !Number.isFinite(x))) || body.capex_curve.some((p) => p.length !== 2 || p.some((x) => !Number.isFinite(x)))) {
      toast("Enter numbers separated by commas; the CAPEX curve as MW:mDKK pairs."); return;
    }
    $("run-gs").disabled = true; $("run-gs").textContent = "Running…"; setStatus("Running grant × size grid…", "busy");
    try {
      const res = await api("/api/analysis/grant-size", { method: "POST", body });
      state.grantSize = res; renderGrantSize(res); setStatus("Up to date · model " + res.model_version);
    } catch (e) { toast(e.detail && e.detail.fields ? Object.values(e.detail.fields).join("; ") : e.message); setStatus("Ready"); }
    finally { $("run-gs").disabled = false; $("run-gs").textContent = "Run"; }
  }
  function renderGrantSize(res) {
    const mine = res.program === "erhvervspuljen" ? gsMyRate() : (res.program === "innovation_fund" ? 0.6 : null);
    $("gs-title").textContent = res.program_name + " — grant rate × heat-pump size";
    const head = el("tr", null, el("th", { text: "Grant rate" }), res.sizes.map((z) => el("th", { class: "size", title: z.note || "" },
      fmtNum(z.mw) + " MW", el("span", { class: "sub", text: fmtM(z.capex, 1) + " mDKK" }),
      z.max_rate !== null && z.max_rate !== undefined ? el("span", { class: "sub", text: "cap " + fmtPct(z.max_rate, 0) }) : null,
      !z.eligible ? el("span", { class: "sub", text: "not eligible" }) : null)));
    const body = res.rates.map((rate) => el("tr", null,
      el("td", { class: "rate" }, fmtPct(rate, 0), mine !== null && Math.abs(rate - mine) < 1e-9 ? el("span", { class: "mine", text: "your rate" }) : null),
      res.sizes.map((z) => {
        const c = res.cells.find((x) => x.mw === z.mw && Math.abs(x.rate - rate) < 1e-9);
        if (!c || c.verdict === "not_eligible") return el("td", { class: "cell not_eligible", title: z.note || "Not eligible", text: "–" });
        if (c.verdict === "error") return el("td", { class: "cell fail_investor", title: (c.errors || []).join("; "), text: "error" });
        const dscr = c.verdict === "pass_sculpted" ? c.min_dscr_sculpted : c.min_dscr_equal;
        const tip = [GS_VERDICT[c.verdict], "Grant " + fmtPct(c.effective_rate, 1) + (c.capped ? " (capped from " + fmtPct(c.rate, 0) + ")" : "") + " = " + fmtM(c.grant, 2) + " mDKK",
          "Loan " + fmtM(c.loan, 2) + " mDKK", "IRR " + fmtPct(c.irr) + " · NPV " + fmtM(c.npv, 2) + " mDKK",
          "Min DSCR " + fmtX(c.min_dscr_equal) + " equal principal · " + fmtX(c.min_dscr_sculpted) + " sculpted",
          "Bridge until the grant is paid " + fmtM(-c.bridge, 1) + " mDKK", "Click to open in Results"].join("\n");
        return el("td", { class: "cell " + c.verdict, title: tip, tabindex: "0", role: "button", "aria-label": fmtNum(z.mw) + " MW at " + fmtPct(rate, 0) + ": " + GS_VERDICT[c.verdict],
          onclick: () => openGrantCase(res, c), onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openGrantCase(res, c); } } },
          el("span", { class: "i", text: fmtPct(c.irr, 1) }), el("span", { class: "d", text: fmtX(dscr) }),
          el("span", { class: "c", text: c.verdict === "pass_sculpted" ? "sculpted" : (c.capped ? "capped " + fmtPct(c.effective_rate, 0) : " ") }));
      })));
    $("gs-matrix").replaceChildren(el("table", { class: "gs-matrix" }, el("thead", null, head), el("tbody", null, body)));
    $("gs-foot").textContent = "Each cell: project IRR (post-grant) and minimum DSCR. Investor test: IRR ≥ " + fmtPct(res.hurdle) + " and NPV > 0. Bank test: no year below the " +
      res.covenant.toFixed(2) + "x covenant (equal principal first, else sculpted at a " + res.sculpting_target.toFixed(2) + "x target). " +
      "CAPEX curve: " + res.capex_curve.map((p) => fmtNum(p[0]) + " MW → " + fmtNum(p[1]) + " mDKK").join(", ") + ". Hover a cell for details; click it to open the case in Results.";
    $("gs-matrix-card").hidden = false;
  }
  function openGrantCase(res, c) {
    state.overrides = Object.assign({}, state.overrides, c.overrides);
    for (const k of Object.keys(state.overrides)) if (state.overrides[k] === null && state.base[k] === null) delete state.overrides[k];
    state.sizeLoan = true; $("size-loan").checked = true; delete state.overrides.loan_amount; state.fieldErrors = {};
    renderInputs(); scheduleRun(true); selectTab("results");
    const label = { erhvervspuljen: "Erhvervspuljen", innovation_fund: "Innovation Fund", none: "No grant" }[res.program];
    $("sc-name").value = fmtNum(c.mw) + " MW, " + label + (res.program === "none" ? "" : " " + fmtPct(c.effective_rate, 0));
    $("sc-folder").value = label;
    toast("Opened " + fmtNum(c.mw) + " MW at " + fmtPct(c.rate, 0) + " (" + GS_VERDICT[c.verdict].toLowerCase() + "). Save it from Scenarios — name and folder are filled in.");
  }

  // ------------------------------------------------------------ scenarios
  const canSave = () => state.me && (state.me.role === "admin" || state.me.role === "analyst");
  async function loadScenarios() {
    state.scenarios = await api("/api/scenarios");
    const host = $("sc-list");
    const folders = [...new Set(state.scenarios.map((s) => s.folder || ""))].sort((a, b) => (a === "") - (b === "") || a.localeCompare(b));
    $("sc-folders").replaceChildren(...folders.filter(Boolean).map((f) => el("option", { value: f })));
    if (!state.scenarios.length) { host.replaceChildren(el("div", { class: "empty", text: "No saved scenarios yet." })); updateCompareBtn(); return; }
    const table = (list) => el("table", null, el("thead", null, el("tr", null, ["", "Name", "Changes", "Owner", "Updated", "Shared", "Folder", ""].map((h) => el("th", { text: h })))),
      el("tbody", null, list.map((s) => el("tr", null,
        el("td", null, el("input", { type: "checkbox", class: "sc-pick", value: String(s.id), "aria-label": "Select " + s.name, onchange: updateCompareBtn })),
        el("td", null, el("b", { text: s.name }), s.description ? el("div", { class: "small muted", text: s.description }) : null),
        el("td", { class: "small", text: Object.keys(s.overrides).length ? Object.keys(s.overrides).length + " input(s)" : "base case" }),
        el("td", { class: "small", text: s.owner_name }), el("td", { class: "small num", text: s.updated_at.replace("T", " ").slice(0, 16) }),
        el("td", { class: "small", text: s.shared ? "yes" : "no" }),
        el("td", null, s.can_edit ? moveSelect(s, folders) : el("span", { class: "small muted", text: s.folder || "—" })),
        el("td", null, el("button", { class: "btn small", text: "Open", onclick: () => openScenario(s) }), " ",
          s.can_edit ? el("button", { class: "btn small danger", text: "Delete", onclick: (ev) => deleteScenario(s, ev.currentTarget) }) : null)))));
    state.openFolders = state.openFolders || {};
    host.replaceChildren(...folders.map((f) => {
      const list = state.scenarios.filter((s) => (s.folder || "") === f);
      const d = el("details", { class: "sc-folder" }, el("summary", null, el("span", { text: f || "Unfiled" }), el("span", { class: "count", text: list.length + " scenario" + (list.length > 1 ? "s" : "") })),
        el("div", { class: "tbl" }, table(list)));
      d.open = state.openFolders[f] !== undefined ? state.openFolders[f] : true;
      d.addEventListener("toggle", () => { state.openFolders[f] = d.open; });
      return d;
    }));
    updateCompareBtn();
  }
  function moveSelect(s, folders) {
    const sel = el("select", { class: "sc-move", "aria-label": "Folder for " + s.name },
      folders.map((f) => el("option", { value: f, text: f || "Unfiled" })), el("option", { value: "__new__", text: "New folder…" }));
    sel.value = s.folder || "";
    sel.addEventListener("change", async () => {
      let folder = sel.value;
      if (folder === "__new__") { folder = ($("sc-folder").value || "").trim(); if (!folder) { toast("Type the new folder's name in the Folder field above, then choose “New folder…” again."); sel.value = s.folder || ""; return; } }
      try {
        await api("/api/scenarios/" + s.id, { method: "PUT", body: { name: s.name, description: s.description, shared: s.shared, overrides: s.overrides,
          size_loan_to_gap: (s.options || {}).size_loan_to_gap !== false, folder } });
        toast("Moved “" + s.name + "” to " + (folder || "Unfiled") + "."); loadScenarios();
      } catch (e) { toast(e.message); sel.value = s.folder || ""; }
    });
    return sel;
  }
  function updateCompareBtn() { const n = document.querySelectorAll(".sc-pick:checked").length; $("sc-compare").disabled = n < 1 || n > 6; $("sc-compare").textContent = n ? "Compare selected (" + n + ")" : "Compare selected"; }
  function openScenario(s) {
    const unknown = Object.keys(s.overrides).filter((k) => !(k in state.specs));
    state.overrides = {}; for (const [k, v] of Object.entries(s.overrides)) if (k in state.specs) state.overrides[k] = v;
    state.sizeLoan = s.options.size_loan_to_gap !== false; $("size-loan").checked = state.sizeLoan;
    state.fieldErrors = {}; renderInputs(); scheduleRun(true); selectTab("results");
    toast("Opened “" + s.name + "”" + (unknown.length ? " — ignored inputs no longer in the model: " + unknown.join(", ") : ""));
  }
  async function deleteScenario(s, btn) {
    if (btn.dataset.confirm !== "1") { btn.dataset.confirm = "1"; btn.textContent = "Confirm delete"; setTimeout(() => { btn.dataset.confirm = ""; btn.textContent = "Delete"; }, 4000); return; }
    try { await api("/api/scenarios/" + s.id, { method: "DELETE" }); toast("Deleted “" + s.name + "”."); loadScenarios(); } catch (e) { toast(e.message); }
  }
  async function saveScenario() {
    const name = $("sc-name").value.trim();
    if (!name) { toast("Give the scenario a name."); return; }
    try {
      const folder = $("sc-folder").value.trim();
      await api("/api/scenarios", { method: "POST", body: { name, description: $("sc-desc").value.trim(), shared: $("sc-shared").checked, overrides: state.overrides, size_loan_to_gap: state.sizeLoan, folder } });
      $("sc-name").value = ""; $("sc-desc").value = ""; toast("Saved “" + name + "”" + (folder ? " in " + folder : "") + "."); loadScenarios();
    } catch (e) { toast(e.message); }
  }
  async function compareScenarios() {
    const ids = [...document.querySelectorAll(".sc-pick:checked")].map((c) => Number(c.value));
    try {
      const res = await api("/api/scenarios/compare", { method: "POST", body: { ids } });
      const S = res.scenarios;
      const rows = [["Verdict", (r) => r.viability.verdict], ["Grant (DKK)", (r) => fmtDKK(r.summary.grant)], ["Loan (DKK)", (r) => fmtDKK(r.summary.loan)],
        ["NPV post-grant (DKK)", (r) => fmtDKK(r.summary.npv_post_grant)], ["IRR post-grant", (r) => fmtPct(r.summary.irr_post_grant)],
        ["Min DSCR", (r) => fmtX(r.summary.min_dscr)], ["Whole-period DSCR", (r) => fmtX(r.summary.whole_period_dscr)],
        ["Years below covenant", (r) => r.summary.covenant_breach_periods.length ? r.summary.covenant_breach_periods.length : "none"],
        ["Lowest cash (DKK)", (r) => fmtDKK(r.summary.min_cash)], ["Cash after debt service (DKK)", (r) => fmtDKK(r.summary.cash_after_debt_service_total)],
        ["Repayment", (r) => String(r.summary.repayment_method).replace(/_/g, " ")]];
      const t = el("table", null, el("thead", null, el("tr", null, el("th", { text: "" }), S.map((s) => el("th", { class: "n", text: s.name })))),
        el("tbody", null, rows.map(([name, f]) => el("tr", null, el("td", { text: name }), S.map((s) => el("td", { class: "n", text: s.result.ok ? String(f(s.result)) : "error" })))),
          el("tr", null, el("td", { text: "Changed inputs" }), S.map((s) => el("td", { class: "small", text: Object.entries(s.overrides).map(([k, v]) => k + " = " + v).join("; ") || "base case" })))));
      $("compare-table").replaceChildren(t); $("compare-card").hidden = false;
      const first = S.find((s) => s.result.ok);
      if (first) {
        const labels = first.result.periods.filter((p) => p.period > 0).map((p) => p.label);
        const colors = ["--s1", "--s3", "--s4", "--s5", "--s6", "--s2"];
        chart("ch-compare", { type: "line", data: { labels, datasets: S.filter((s) => s.result.ok).map((s, i) => ({ label: s.name + " DSCR", data: s.result.periods.filter((p) => p.period > 0).map((p) => p.dscr), borderColor: css(colors[i % 6]), backgroundColor: css(colors[i % 6]) })) } });
      }
    } catch (e) { toast(e.message); }
  }

  // --------------------------------------------------------------- sources
  function renderSources() {
    const rows = state.meta.groups.flatMap((g) => g.inputs.map((i) => ({ g: g.name, i })));
    const nfVal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 });
    const fmtVal = (i) => i.spec.display === "pct" ? fmtPct(i.value, 2) : (typeof i.value === "number" ? (i.spec.display === "dkk" ? fmtDKK(i.value) : nfVal.format(i.value)) : String(i.value ?? "–"));
    const t = el("table", { class: "sources" }, el("thead", null, el("tr", null, ["Input", "Base value", "Status", "Source and notes"].map((h, k) => el("th", { class: k === 1 ? "n" : null, text: h })))),
      el("tbody", null, rows.map(({ g, i }) => el("tr", null,
        el("td", null, el("div", { text: i.label }), el("div", { class: "small muted", text: g })),
        el("td", { class: "n" }, fmtVal(i), i.unit ? el("div", { class: "small muted", text: i.unit }) : null),
        el("td", null, el("span", { class: "pill " + (i.placeholder ? "placeholder" : i.status), text: i.placeholder ? "placeholder" : i.status })),
        el("td", { class: "small" }, el("div", { text: i.source || "–" }), i.notes ? el("div", { class: "muted note", text: i.notes }) : null)))));
    $("sources-table").replaceChildren(t);
  }

  // ----------------------------------------------------------------- admin
  async function loadUsers() {
    const users = await api("/api/admin/users");
    const t = el("table", null, el("thead", null, el("tr", null, ["E-mail", "Name", "Role", "Status", ""].map((h) => el("th", { text: h })))),
      el("tbody", null, users.map((u) => {
        const role = el("select", { "aria-label": "Role for " + u.email }, ["viewer", "analyst", "admin"].map((r) => el("option", { value: r, text: r })));
        role.value = u.role;
        role.addEventListener("change", async () => { try { await api("/api/admin/users/" + u.id, { method: "PATCH", body: { role: role.value } }); toast("Role updated."); } catch (e) { toast(e.message); loadUsers(); } });
        return el("tr", null, el("td", { text: u.email }), el("td", { text: u.name }), el("td", null, role), el("td", { text: u.active ? "active" : "disabled" }),
          el("td", null, el("button", { class: "btn small", text: u.active ? "Disable" : "Enable", onclick: async () => { try { await api("/api/admin/users/" + u.id, { method: "PATCH", body: { active: !u.active } }); loadUsers(); } catch (e) { toast(e.message); } } })));
      })));
    $("users-table").replaceChildren(t);
  }
  async function addUser() {
    try {
      await api("/api/admin/users", { method: "POST", body: { email: $("nu-email").value.trim(), name: $("nu-name").value.trim(), password: $("nu-pass").value, role: $("nu-role").value } });
      ["nu-email", "nu-name", "nu-pass"].forEach((id) => { $(id).value = ""; }); toast("User added."); loadUsers();
    } catch (e) { toast(e.detail && Array.isArray(e.detail) ? "Check the fields (password min 12 characters)." : e.message); }
  }

  // ------------------------------------------------------------------ tabs
  // ------------------------------------------------------------ Monte Carlo
  // Values are typed in display units: CAPEX in mDKK, grant in %.
  const MC_SCALE = { capex: 1e6, grant: 0.01 };
  const MC_UNIT = { capex: "mDKK", grant: "%" };
  const MC_DIST = { normal: "Normal (low/high = P5/P95)", normal_clipped: "Normal, COP ≥ 1.5 (low/high = P5/P95)", triangular: "Triangular (low / most likely / high)", uniform: "Uniform (low to high)" };
  function mcState() { return (state.mc = state.mc || { vars: [], edited: {}, sourceKey: null, poll: null }); }
  const mcToDisp = (key, v) => (v === null || v === undefined) ? "" : fmtNum(v / (MC_SCALE[key] || 1));
  const mcFromDisp = (key, raw) => { if (raw === "" || raw === null) return null; const x = Number(raw); return Number.isFinite(x) ? x * (MC_SCALE[key] || 1) : NaN; };
  const mcUnit = (v) => MC_UNIT[v.key] || v.unit;
  function mcSource() {
    const v = $("mc-source").value;
    return v === "current" ? { overrides: state.overrides, size_loan_to_gap: state.sizeLoan } : { scenario_id: Number(v) };
  }
  async function initMonteCarlo() {
    const st = mcState();
    state.scenarios = await api("/api/scenarios");
    const sel = $("mc-source"), keep = sel.value || "current";
    const groups = {};
    for (const s of state.scenarios) (groups[s.folder || "Unfiled"] = groups[s.folder || "Unfiled"] || []).push(s);
    sel.replaceChildren(el("option", { value: "current", text: "Current inputs (as on the left)" }),
      ...Object.keys(groups).sort().map((f) => el("optgroup", { label: f }, groups[f].map((s) => el("option", { value: String(s.id), text: s.name })))));
    sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "current";
    const key = sel.value === "current" ? "current:" + JSON.stringify(state.overrides) : sel.value;
    if (key !== st.sourceKey) {
      // illustrative ranges are relative to the old inputs' values: drop them; ranges you typed stay
      for (const [k, e] of Object.entries(st.edited)) if (String(e.source || "").startsWith("illustrative")) delete st.edited[k];
      st.sourceKey = key; await loadMcDefaults();
    }
    loadMcHistory().catch((e) => toast(e.message));
  }
  async function loadMcDefaults(reset) {
    const st = mcState();
    const src = mcSource();
    const d = await api("/api/monte-carlo/defaults", { method: "POST", body: { scenario_id: src.scenario_id ?? null, overrides: src.overrides || {} } });
    if (reset) st.edited = {};
    st.vars = d.variables.map((v) => Object.assign({}, v, st.edited[v.key] || {}, { current: v.current, label: v.label, distribution: v.distribution, unit: v.unit }));
    for (const v of st.vars) if (v.distribution !== "triangular" || !(st.edited[v.key] && "mode" in st.edited[v.key])) v.mode = v.current;
    st.notImplemented = d.not_implemented;
    renderMcVars();
  }
  function mcEdit(v, field, val) {
    v[field] = val;
    const st = mcState();
    st.edited[v.key] = Object.assign(st.edited[v.key] || {}, { [field]: val });
  }
  function renderMcVars() {
    const st = mcState();
    const numIn = (v, field, label) => {
      const inp = el("input", { type: "number", step: "any", value: mcToDisp(v.key, v[field]), "aria-label": label + " " + v.label });
      inp.addEventListener("change", () => {
        const x = mcFromDisp(v.key, inp.value);
        inp.classList.toggle("invalid", Number.isNaN(x));
        if (Number.isNaN(x)) return;
        mcEdit(v, field, x);
        if (field !== "mode") mcEdit(v, "source", "user range");
        if (field !== "mode" && v.low !== null && v.high !== null && !v.enabled) { mcEdit(v, "enabled", true); renderMcVars(); }
        else renderMcVars();
      });
      return inp;
    };
    const rows = st.vars.map((v) => {
      const cb = el("input", { type: "checkbox", "aria-label": "Use " + v.label });
      cb.checked = !!v.enabled;
      cb.addEventListener("change", () => {
        if (cb.checked && (v.low === null || v.high === null)) { cb.checked = false; toast("Fill low and high first: a variable needs a range to be switched on."); return; }
        mcEdit(v, "enabled", cb.checked); renderMcVars();
      });
      const tri = v.distribution === "triangular";
      return el("tr", { class: v.enabled ? "" : "off" },
        el("td", null, cb),
        el("td", null, el("b", { text: v.label }), el("div", { class: "small muted", text: MC_DIST[v.distribution] || v.distribution })),
        el("td", { class: "num today", text: mcToDisp(v.key, v.current) + " " + mcUnit(v) }),
        el("td", null, numIn(v, "low", "Low")),
        el("td", null, tri ? numIn(v, "mode", "Most likely") : el("span", { class: "small muted", text: "today's value" })),
        el("td", null, numIn(v, "high", "High")),
        el("td", { class: "small src", text: v.source || "" }));
    });
    $("mc-vars").replaceChildren(el("table", { class: "mc-vars" },
      el("thead", null, el("tr", null, ["Use", "Variable", "Today", "Low", "Most likely", "High", "Range from"].map((h) => el("th", { text: h })))),
      el("tbody", null, rows)));
    const ni = Object.entries(st.notImplemented || {}).map(([k, why]) => k.replace(/_/g, " ") + ": " + why).join(" ");
    const rho = Number($("mc-rho").value) || 0;
    $("mc-note").textContent = (rho ? "Electricity and gas are drawn together with correlation " + rho.toFixed(2) + "; the other variables independently." : "Variables are drawn independently (no link between gas and electricity prices; set a correlation below to link them).") + " Not included — " + ni;
  }
  function mcFillBlanks() {
    const pct = Number($("mc-fill-pct").value);
    if (!(pct > 0 && pct < 100)) { toast("Choose a percentage between 1 and 90."); return; }
    let n = 0;
    for (const v of mcState().vars) {
      if (v.low !== null && v.high !== null) continue;
      if (!v.current) continue;
      let lo = v.current * (1 - pct / 100), hi = v.current * (1 + pct / 100);
      if (v.key === "grant") { lo = Math.max(0, lo); hi = Math.min(1, hi); }
      if (v.key === "useful_heat") hi = Math.min(8760, hi);
      mcEdit(v, "low", lo); mcEdit(v, "high", hi); mcEdit(v, "enabled", true); mcEdit(v, "source", "illustrative ±" + pct + "%"); n++;
    }
    renderMcVars();
    toast(n ? "Filled " + n + " blank range(s) with ±" + pct + "%, marked illustrative." : "No blank ranges to fill.");
  }
  async function runMonteCarlo() {
    const st = mcState();
    const seedRaw = $("mc-seed").value.trim();
    const body = Object.assign({ scenario_id: null, overrides: {} }, mcSource(), {
      n_runs: Number($("mc-runs").value), seed: seedRaw === "" ? null : Number(seedRaw), price_correlation: Number($("mc-rho").value) || 0,
      variables: st.vars.map((v) => ({ key: v.key, enabled: !!v.enabled, low: v.low, high: v.high, mode: v.distribution === "triangular" ? v.mode : null, source: v.source || "" })) });
    if (seedRaw !== "" && !/^\d+$/.test(seedRaw)) { toast("The seed must be a whole number, or blank."); return; }
    $("run-mc").disabled = true;
    try {
      const r = await api("/api/monte-carlo", { method: "POST", body });
      if (r.cached) toast("Same inputs, ranges and seed as an earlier run: showing the stored result.");
      await pollMonteCarlo(r.run_id);
    } catch (e) {
      const f = e.detail && e.detail.fields;
      toast(f ? Object.entries(f).map(([k, m]) => k + ": " + m).join(" · ") : e.message);
      $("mc-progress").hidden = true;
    } finally { $("run-mc").disabled = false; }
  }
  async function pollMonteCarlo(id) {
    const st = mcState();
    clearTimeout(st.poll);
    $("mc-progress").hidden = false;
    for (;;) {
      const run = await api("/api/monte-carlo/" + id);
      $("mc-bar").style.width = Math.round(run.progress * 100) + "%";
      $("mc-progress-text").textContent = run.status === "running" ? "Running " + run.n_runs.toLocaleString("en-GB") + " model runs… " + Math.round(run.progress * 100) + "%" : "";
      if (run.status === "done") { $("mc-progress").hidden = true; renderMonteCarlo(run); loadMcHistory().catch(() => {}); return; }
      if (run.status === "failed") { $("mc-progress").hidden = true; toast("Monte Carlo failed: " + (run.error || "unknown error")); loadMcHistory().catch(() => {}); return; }
      await new Promise((res) => { st.poll = setTimeout(res, 400); });
    }
  }
  function mcHistConfig(h, c) {
    const e = h.edges, n = h.counts;
    const mids = n.map((_, i) => (e[i] + e[i + 1]) / 2);
    return { type: "bar", data: { labels: mids.map((m) => (m / 1e6).toFixed(1)), datasets: [{ label: "Runs", data: n,
      backgroundColor: mids.map((m) => m < 0 ? c("--s3") : c("--s1")), borderRadius: 2, barPercentage: 1, categoryPercentage: 0.94 }] },
      options: { interaction: { mode: "nearest", intersect: false, axis: "x" },
        plugins: plug(c, { legend: { display: false }, tooltip: { callbacks: {
          title: (items) => { const i = items[0].dataIndex; return fmtM(e[i], 1) + " to " + fmtM(e[i + 1], 1) + " mDKK"; },
          label: (ctx) => ctx.parsed.y + " runs" } } }),
        scales: axes(c, { title: { display: true, text: "Number of runs", color: c("--ink-2") }, beginAtZero: true },
          { title: { display: true, text: "Project NPV post-grant (mDKK) · terracotta bars are below zero", color: c("--ink-2") }, ticks: { color: c("--ink-2"), maxRotation: 0, autoSkip: true, maxTicksLimit: 10 } }) } };
  }
  function renderMonteCarlo(run) {
    const res = run.result, s = res.summary, npv = s.npv_post_grant;
    $("mc-result-card").hidden = false;
    $("mc-title").textContent = (run.label || "Monte Carlo") + " — " + run.n_runs.toLocaleString("en-GB") + " runs, seed " + run.seed;
    const cls = (p) => p === null ? "" : (p >= 0.9 ? "good" : (p < 0.5 ? "bad" : ""));
    $("mc-kpis").replaceChildren(
      kpi("Mean NPV (post-grant)", fmtM(npv.mean, 2) + " mDKK", "median " + fmtM(npv.median, 2) + " mDKK"),
      kpi("NPV range P5 – P95", fmtM(npv.p5, 1) + " to " + fmtM(npv.p95, 1), "90% of runs fall in this range (mDKK)"),
      kpi("P(NPV > 0)", fmtPct(s.p_npv_positive, 1), "share of runs with a positive NPV", cls(s.p_npv_positive)),
      kpi("P(DSCR ≥ " + (s.covenant ?? 0).toFixed(2) + "x)", fmtPct(s.p_dscr_meets_covenant, 1), "bank test: every year at or above the covenant", cls(s.p_dscr_meets_covenant)),
      kpi("P(both tests pass)", fmtPct(s.p_both_tests, 1), "NPV > 0, IRR ≥ " + fmtPct(s.hurdle, 0) + " and DSCR ≥ covenant", cls(s.p_both_tests)));
    chart("ch-mc", mcHistConfig(s.histogram_npv_post_grant, css));
    const row = (label, st, f) => el("tr", null, el("td", { text: label }), ["mean", "median", "p5", "p95", "min", "max"].map((k) => el("td", { class: "num", text: f(st[k]) })));
    $("mc-stats").replaceChildren(el("table", null,
      el("thead", null, el("tr", null, ["", "Mean", "Median", "P5", "P95", "Min", "Max"].map((h) => el("th", { text: h })))),
      el("tbody", null,
        row("NPV post-grant (mDKK)", s.npv_post_grant, (v) => fmtM(v, 2)),
        row("NPV pre-grant (mDKK)", s.npv_pre_grant, (v) => fmtM(v, 2)),
        row("IRR post-grant", s.irr_post_grant, (v) => fmtPct(v, 1)),
        row("Minimum DSCR", s.min_dscr, (v) => fmtX(v)))));
    const used = (run.request.variables || res.variables || []).filter((v) => v.enabled && v.low !== null && v.high !== null);
    const desc = used.map((v) => v.label + " " + mcToDisp(v.key, v.low) + "–" + mcToDisp(v.key, v.high) + " " + (MC_UNIT[v.key] || v.unit) + " (" + (v.source || "") + ")").join("; ");
    const rhoUsed = run.request.price_correlation || 0;
    $("mc-foot").textContent = "Sampled: " + desc + "." + (rhoUsed ? " Electricity and gas correlated at " + rhoUsed.toFixed(2) + "." : "") + (run.request.size_loan_to_gap ? " Loan re-sized to close the funding gap in every run." : " Loan kept as entered.")
      + (s.failed_runs ? " " + s.failed_runs + " run(s) failed and are left out." : "")
      + " Model " + run.model_version + (run.current_model ? "" : " (an older model version: run again for current numbers)") + ".";
  }
  async function loadMcHistory() {
    const v = $("mc-source").value;
    const list = await api("/api/monte-carlo" + (v === "current" ? "" : "?scenario_id=" + encodeURIComponent(v)));
    const host = $("mc-history");
    if (!list.length) { host.replaceChildren(el("div", { class: "empty", text: v === "current" ? "No runs on the current inputs yet." : "No runs for this scenario yet." })); return; }
    host.replaceChildren(el("table", null,
      el("thead", null, el("tr", null, ["When", "Runs", "Seed", "Mean NPV", "P(NPV > 0)", "P(both)", "Status", ""].map((h) => el("th", { text: h })))),
      el("tbody", null, list.map((r) => el("tr", null,
        el("td", { class: "small num", text: (r.created_at || "").replace("T", " ").slice(0, 16) }),
        el("td", { class: "num", text: r.n_runs.toLocaleString("en-GB") }), el("td", { class: "num", text: String(r.seed) }),
        el("td", { class: "num", text: r.headline.npv_mean === null || r.headline.npv_mean === undefined ? "–" : fmtM(r.headline.npv_mean, 2) + " mDKK" }),
        el("td", { class: "num", text: fmtPct(r.headline.p_npv_positive ?? null, 1) }),
        el("td", { class: "num", text: fmtPct(r.headline.p_both_tests ?? null, 1) }),
        el("td", { class: "small", text: r.status === "done" ? (r.current_model ? "done" : "done · older model") : r.status }),
        el("td", null, r.status !== "failed" ? el("button", { class: "btn small", text: "Show", onclick: () => pollMonteCarlo(r.id).catch((e) => toast(e.message)) }) : el("span", { class: "small muted", text: r.error || "" })))))));
  }

  function selectTab(name) {
    document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
    document.querySelectorAll("[data-panel]").forEach((p) => { p.hidden = p.dataset.panel !== name; });
    if (name === "scenarios") loadScenarios().catch((e) => toast(e.message));
    if (name === "admin") loadUsers().catch((e) => toast(e.message));
    if (name === "results" && state.result && state.result.ok) renderCharts(state.result);
    if (name === "nogrant" && state.noGrant) renderNoGrant(state.noGrant);
    if (name === "montecarlo") initMonteCarlo().catch((e) => toast(e.message));
    if (name === "grants") initGrants().then(() => { if (state.grantSize) renderGrantSize(state.grantSize); }).catch((e) => toast(e.message));
    state.tab = name;
    if (name === "invest" && state.result && state.result.ok) renderInvest(state.result);
    if (name === "customer" && state.result && state.result.ok) renderCustomer(state.result);
    if (name === "risk" && state.ana.be && state.ana.be.key === anaKey()) renderBreakEven(state.ana.be.data);
    if (name === "risk" && state.ana.tor && state.ana.tor.key === anaKey()) renderTornado(state.ana.tor.data);
    if (hooks.tab[name]) { try { hooks.tab[name](); } catch (e) { console.error(e); } }
    refreshActiveAnalyses();
  }

  // Set several inputs at once (from the market, grant or pipeline features) and rerun.
  function setOverrides(values) {
    for (const [k, v] of Object.entries(values)) {
      if (!(k in state.specs)) continue;
      const b = state.base[k];
      const same = (typeof b === "number" && typeof v === "number") ? Math.abs(b - v) < 1e-9 : b === v;
      if (same) delete state.overrides[k]; else state.overrides[k] = v;
      delete state.fieldErrors[k];
    }
    renderInputs(); scheduleRun(true);
  }

  // ---------------------------------------------- shared with features.js
  // (market prices, customer bill, flexibility, grant check, proposal PDF, pipeline)
  const hooks = { tab: {}, result: [], boot: [] };
  window.ENX = { $, el, api, toast, setStatus, state, hooks, chart, css, kpi, axes, plug, mdkkTicks, LIGHT, lightCss,
    fmtDKK, fmtM, fmtM1, fmtPct, fmtX, fmtNum, currentValue, setOverrides, selectTab, canSave, renderOffscreen, pdfText,
    customerRows, customerConfig, co2Config, labelOf, openScenario, mcState, mcEdit, mcSource, renderMcVars };

  // ------------------------------------------------------------------ boot
  async function boot() {
    try {
      state.me = await api("/api/auth/me");
      $("user-name").textContent = state.me.name + " · " + state.me.role;
      if (state.me.role === "admin") $("admin-tab").hidden = false;
      if (state.me.role === "admin" || state.me.role === "analyst") $("pipeline-tab").hidden = false;
      $("save-card").hidden = !canSave();
      state.meta = await api("/api/inputs");
      for (const g of state.meta.groups) for (const i of g.inputs) { state.specs[i.id] = i.spec; state.base[i.id] = i.value; }
      renderInputs(); renderSources(); fillSensVars();
      for (const f of hooks.boot) { try { f(); } catch (e) { console.error(e); } }
      await runModel(true);
    } catch (e) { if (e.message !== "signed out") setStatus(e.message, "err"); }
  }

  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
  $("search").addEventListener("input", renderInputs);
  $("size-loan").addEventListener("change", () => { state.sizeLoan = $("size-loan").checked; if (state.sizeLoan) delete state.overrides.loan_amount; renderInputs(); scheduleRun(true); });
  $("reset-all").addEventListener("click", () => { state.overrides = {}; state.fieldErrors = {}; renderInputs(); scheduleRun(true); });
  $("logout").addEventListener("click", async () => { try { await api("/api/auth/logout", { method: "POST" }); } finally { window.location.href = "/login"; } });
  $("run-sens").addEventListener("click", runSensitivity);
  $("run-grant").addEventListener("click", runGrantGrid);
  $("run-ng").addEventListener("click", runNoGrant);
  $("run-gs").addEventListener("click", runGrantSize);
  $("gs-program").addEventListener("change", onGrantProgram);
  $("gs-category").addEventListener("change", () => { if (state.grantSize && state.grantSize.program === $("gs-program").value) renderGrantSize(state.grantSize); });
  $("gs-enterprise").addEventListener("change", () => { if (state.grantSize && state.grantSize.program === $("gs-program").value) renderGrantSize(state.grantSize); });
  $("sc-save").addEventListener("click", saveScenario);
  $("run-mc").addEventListener("click", runMonteCarlo);
  $("mc-fill").addEventListener("click", mcFillBlanks);
  $("mc-rho").addEventListener("change", renderMcVars);
  $("mc-reset").addEventListener("click", () => loadMcDefaults(true).catch((e) => toast(e.message)));
  $("mc-source").addEventListener("change", () => initMonteCarlo().catch((e) => toast(e.message)));
  $("sc-compare").addEventListener("click", compareScenarios);
  $("nu-add").addEventListener("click", addUser);
  $("run-be").addEventListener("click", () => loadBreakEven(true).catch((e) => { $("be-status").textContent = e.message; }));
  $("run-tor").addEventListener("click", () => loadTornado(true).catch((e) => toast(e.message)));
  $("tor-metric").addEventListener("change", () => loadTornado().catch((e) => toast(e.message)));
  $("tor-swing").addEventListener("change", () => loadTornado().catch((e) => toast(e.message)));
  $("export-pdf").addEventListener("click", exportPdf);
  boot();
})();
