/* Calora — market prices, customer bill, flexibility,
 * market-based Monte Carlo ranges, grant check and the customer proposal PDF.
 * Uses the helpers app.js shares on window.ENX. All numbers come from the
 * server; this file only renders them. DOM built with textContent only.
 */
(function () {
  "use strict";
  const X = window.ENX;
  if (!X) return;
  const { $, el, api, toast, state, hooks, chart, css, kpi, fmtDKK, fmtM, fmtPct, currentValue } = X;
  const F = { bill: null, billKey: null, billTimer: null, rates: {}, market: null, owners: null, codes: {}, flex: null, grant: null, grantKey: null };
  const nf0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
  const dkkMWh = (v) => (v === null || v === undefined) ? "–" : nf0.format(Math.round(v)) + " DKK/MWh";
  const canRefresh = () => state.me && (state.me.role === "admin" || state.me.role === "analyst");
  const errText = (e) => e.detail && e.detail.fields ? Object.values(e.detail.fields).join(" ") : e.message;
  const area = () => $("mk-area").value;

  // ================================================================ market
  async function loadMarket() {
    $("mk-refresh").hidden = !canRefresh();
    try {
      const s = await api("/api/market/summary?area=" + area());
      F.market = s; renderMarket(s);
    } catch (e) { $("mk-status").textContent = e.message; }
  }
  function renderMarket(s) {
    if (!s.available) {
      $("mk-status").textContent = "No market data loaded yet for " + s.area_name + "." + (canRefresh() ? " Press “Fetch latest prices” (needs internet; takes up to a minute the first time)." : " Ask an analyst to fetch prices.");
      $("mk-kpis").replaceChildren(); $("mk-note").textContent = "";
      for (const id of ["ch-mk-monthly", "ch-mk-day", "ch-mk-gas", "ch-mk-daily"]) if (state.charts[id]) { state.charts[id].destroy(); delete state.charts[id]; }
      return;
    }
    const a = s.averages, L = s.latest;
    $("mk-status").textContent = s.area_name + " · fetched " + String(s.fetched_at || "").replace("T", " ").slice(0, 16) + " UTC · source: Energinet, Energi Data Service.";
    $("mk-kpis").replaceChildren(
      kpi("Electricity, last 12 months", dkkMWh(a["12m"].electricity), "average day-ahead price"),
      kpi("Electricity, last 30 days", dkkMWh(a["30d"].electricity), "latest hour: " + dkkMWh(L.electricity)),
      kpi("Gas, last 12 months", dkkMWh(a["12m"].gas), "neutral gas price"),
      kpi("Gas, last 30 days", dkkMWh(a["30d"].gas), "latest day " + (L.gas_day || "–") + ": " + dkkMWh(L.gas)));
    const M = s.monthly.slice(-60);
    chart("ch-mk-monthly", { type: "line", data: { labels: M.map((m) => m.month), datasets: [
      { label: "Electricity", data: M.map((m) => m.electricity), borderColor: css("--s4"), backgroundColor: css("--s4"), pointRadius: 0, tension: 0.2 },
      { label: "Gas", data: M.map((m) => m.gas), borderColor: css("--heat"), backgroundColor: css("--heat"), pointRadius: 0, tension: 0.2 }] },
      options: { scales: { y: { beginAtZero: true, ticks: { color: css("--ink-2") }, grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2"), maxTicksLimit: 10 }, grid: { display: false } } } } });
    const day = s.today.map((x) => ({ l: "Today " + x.hour, v: x.price }));
    const ahead = s.ahead.filter((x) => x.time.slice(0, 10) !== new Date().toISOString().slice(0, 10)).slice(0, 24).map((x) => ({ l: "Tomorrow " + x.time.slice(11, 16), v: x.price }));
    const D = day.concat(ahead);
    $("mk-day-title").textContent = ahead.length ? "Electricity today and tomorrow, DKK/MWh by hour" : "Electricity today, DKK/MWh by hour (tomorrow's prices come out around 13:00)";
    chart("ch-mk-day", { type: "bar", data: { labels: D.map((x) => x.l), datasets: [{ label: "Day-ahead price", data: D.map((x) => x.v),
      backgroundColor: D.map((x) => x.l.startsWith("Tomorrow") ? css("--s2") : css("--s4")) }] },
      options: { plugins: { legend: { display: false } }, scales: { y: { ticks: { color: css("--ink-2") }, grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2"), maxTicksLimit: 12 }, grid: { display: false } } } } });
    const GD = s.gas_daily || [];
    const axes = { y: { ticks: { color: css("--ink-2") }, grid: { color: css("--line") } }, x: { ticks: { color: css("--ink-2"), maxTicksLimit: 10 }, grid: { display: false } } };
    chart("ch-mk-gas", { type: "line", data: { labels: GD.map((x) => x.day), datasets: [
      { label: "Gas (neutral gas price)", data: GD.map((x) => x.price), borderColor: css("--heat"), backgroundColor: css("--heat"), pointRadius: 0, tension: 0.2 }] },
      options: { plugins: { legend: { display: false } }, scales: axes } });
    const DY = s.daily || [];
    chart("ch-mk-daily", { type: "line", data: { labels: DY.map((x) => x.day), datasets: [
      { label: "Electricity", data: DY.map((x) => x.electricity), borderColor: css("--s4"), backgroundColor: css("--s4"), pointRadius: 0, tension: 0.2 },
      { label: "Gas", data: DY.map((x) => x.gas), borderColor: css("--heat"), backgroundColor: css("--heat"), pointRadius: 0, tension: 0.2 }] },
      options: { scales: axes } });
    const r5 = s.ranges && s.ranges["5"], r3 = s.ranges && s.ranges["3"];
    const rng = (r) => r && r.electricity && r.gas ? "electricity " + nf0.format(r.electricity.p5) + "–" + nf0.format(r.electricity.p95) + ", gas " + nf0.format(r.gas.p5) + "–" + nf0.format(r.gas.p95) + " DKK/MWh" : "not enough history";
    $("mk-note").textContent = "Market prices only: tariffs and taxes are added in the calculator below. Gas: Energinet's neutral gas price (upper heating value). Spread of 12-month averages (P5–P95): last 3 years " + rng(r3) + "; last 5 years " + rng(r5) +
      ". Monthly correlation between electricity and gas: " + (r5 && r5.correlation_monthly !== null ? r5.correlation_monthly.toFixed(2) : "–") + ".";
  }
  async function refreshMarket() {
    const b = $("mk-refresh"); b.disabled = true; b.textContent = "Fetching…";
    $("mk-status").textContent = "Fetching prices from Energi Data Service… (the first time loads 5 years and takes a minute or two)";
    try {
      await api("/api/market/refresh", { method: "POST", body: { areas: ["DK1", "DK2"] } });
      for (;;) {
        await new Promise((res) => setTimeout(res, 1500));
        const st = await api("/api/market/refresh");
        if (st.status === "running") { $("mk-status").textContent = "Fetching prices from Energi Data Service… " + (st.message || ""); continue; }
        if (st.status === "failed") { $("mk-status").textContent = "Could not fetch prices: " + st.error; return; }
        toast("Prices updated (" + Object.entries(st.new_records || {}).map(([k, v]) => k + ": " + nf0.format(v)).join(", ") + " new records).");
        await loadMarket(); scheduleBill(true);
        return;
      }
    } catch (e) { $("mk-status").textContent = "Could not fetch prices: " + e.message; }
    finally { b.disabled = false; b.textContent = "Fetch latest prices"; }
  }

  // ============================================================ customer bill
  function billBody() {
    const body = { overrides: state.overrides, area: area(), period: $("bl-period").value, use: $("bl-use").value,
      year: Number($("bl-year").value), rates: F.rates };
    if (body.period === "custom") { body.spot_price = Number($("bl-spot").value); body.gas_price = Number($("bl-gas").value); }
    const gln = $("bl-owner").value, code = $("bl-code").value;
    if (gln && code) { body.gln = gln; body.code = code; }
    return body;
  }
  function scheduleBill(force) {
    if (state.tab !== "prices") return;
    clearTimeout(F.billTimer);
    F.billTimer = setTimeout(() => loadBill(force).catch((e) => { $("bl-warnings").replaceChildren(el("li", { text: errText(e) })); }), 250);
  }
  async function loadBill(force) {
    const body = billBody();
    if (body.period === "custom" && !(Number.isFinite(body.spot_price) && Number.isFinite(body.gas_price) && $("bl-spot").value !== "" && $("bl-gas").value !== "")) return;
    const key = JSON.stringify(body);
    if (!force && F.bill && F.billKey === key) { renderBill(F.bill); return; }
    const res = await api("/api/market/bill", { method: "POST", body });
    F.bill = res; F.billKey = key; renderBill(res);
  }
  const GROUP = { market: "Market price", tariff: "Network & supplier", assumption: "Network & supplier", tax: "Taxes", model: "Other heat-pump costs" };
  function sumKind(items, kinds) { return items.filter((x) => kinds.includes(x.kind)).reduce((a, x) => a + x.annual, 0); }
  function billConfig(b, c) {
    const g = b.gas, e = b.electricity;
    const gItems = g.items.concat(g.fixed);
    const t1y = currentValue("savings_share_tier1_years");
    const labels = ["Gas boiler", "Heat pump, years 1–" + t1y, "Heat pump, after year " + t1y];
    const col = (gas, hp, t1, t2) => [gas, hp + t1, hp + t2];
    const hpMarket = sumKind(e.items, ["market"]), hpNet = sumKind(e.items, ["tariff", "assumption"]), hpTax = sumKind(e.items, ["tax"]), hpOther = e.other.reduce((a, x) => a + x.annual, 0);
    const ds = [
      { label: "Market price", data: [sumKind(gItems, ["market"]), hpMarket, hpMarket], backgroundColor: c("--s1") },
      { label: "Network & supplier", data: [sumKind(gItems, ["tariff", "assumption"]), hpNet, hpNet], backgroundColor: c("--s4") },
      { label: "Taxes", data: [sumKind(gItems, ["tax"]), hpTax, hpTax], backgroundColor: c("--heat") },
      { label: "Other heat-pump costs", data: [0, hpOther, hpOther], backgroundColor: c("--s5") },
      { label: "Provider fee", data: [0, b.tier1.provider_fee, b.tier2.provider_fee], backgroundColor: c("--s6") },
      { label: "Customer keeps", data: [0, b.tier1.customer_keeps, b.tier2.customer_keeps], backgroundColor: c("--good") }];
    if (g.other.length) ds.splice(3, 0, { label: "Boiler costs avoided", data: [g.other.reduce((a, x) => a + x.annual, 0), 0, 0], backgroundColor: c("--s2") });
    return { type: "bar", data: { labels, datasets: ds.filter((d) => d.data.some((v) => Math.abs(v) > 0.5)) },
      options: { interaction: { mode: "nearest", intersect: true },
        plugins: { legend: { labels: { color: c("--ink-2"), boxWidth: 14 } }, tooltip: { callbacks: { label: (ctx) => ctx.dataset.label + ": " + fmtDKK(ctx.parsed.y) + " DKK/yr" } } },
        scales: { x: { stacked: true, ticks: { color: c("--ink-2") }, grid: { display: false } },
          y: { stacked: true, beginAtZero: true, title: { display: true, text: "DKK per year", color: c("--ink-2") }, ticks: { color: c("--ink-2"), callback: (v) => (v / 1e6).toFixed(1) + "m" }, grid: { color: c("--line") } } } } };
  }
  function lineTable(items, unitLabel) {
    return el("table", null, el("thead", null, el("tr", null, ["Item", unitLabel, "DKK/yr"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null, items.map((x) => el("tr", { title: x.source || "" },
        el("td", null, el("div", { text: x.label }), x.note ? el("div", { class: "small muted", text: x.note }) : null, el("div", { class: "small muted", text: GROUP[x.kind] ? "" : "" })),
        el("td", { class: "n", text: x.per_mwh === null || x.per_mwh === undefined ? "–" : x.per_mwh.toFixed(1) }),
        el("td", { class: "n", text: fmtDKK(x.annual) })))));
  }
  function renderBill(b) {
    const g = b.gas, e = b.electricity, t1y = currentValue("savings_share_tier1_years");
    $("bl-kpis").replaceChildren(
      kpi("Gas boiler, per year", fmtM(g.annual, 2) + " mDKK", nf0.format(g.per_mwh_heat) + " DKK per MWh heat"),
      kpi("Heat pump, per year", fmtM(e.annual, 2) + " mDKK", nf0.format(e.per_mwh_heat) + " DKK per MWh heat · COP " + b.energy.cop),
      kpi("Saving before the provider's fee", fmtM(b.saving, 2) + " mDKK", fmtPct(b.saving_pct, 0) + " of the gas bill", b.saving > 0 ? "good" : "bad"),
      kpi("Customer keeps, years 1–" + t1y + " / after", fmtM(b.tier1.customer_keeps, 2) + " / " + fmtM(b.tier2.customer_keeps, 2), "mDKK per year, at " + fmtPct(b.tier1.share, 0) + " / " + fmtPct(b.tier2.share, 0) + " to the provider", b.tier1.customer_keeps >= 0 ? "good" : "bad"));
    chart("ch-bill", billConfig(b, css));
    $("bl-gas-table").replaceChildren(lineTable(g.items.concat(g.fixed, g.other), "DKK/MWh gas"),
      el("div", { class: "small muted", style: "padding:6px 10px", text: "Gas: " + nf0.format(b.energy.fuel_mwh) + " MWh/yr at " + fmtPct(b.energy.boiler_efficiency, 0) + " boiler efficiency. All-in " + nf0.format(g.per_mwh) + " DKK/MWh, of which CO₂ tax/ETS2 " + nf0.format(g.carbon_per_mwh) + "." }));
    $("bl-el-table").replaceChildren(lineTable(e.items.concat(e.other), "DKK/MWh el"),
      el("div", { class: "small muted", style: "padding:6px 10px", text: "Electricity: " + nf0.format(b.energy.electricity_mwh) + " MWh/yr. All-in " + nf0.format(e.per_mwh) + " DKK/MWh." }));
    const m = b.model;
    const row = (name, mod, now, apply) => el("tr", null, el("td", { text: name }), el("td", { class: "n", text: dkkMWh(mod) }), el("td", { class: "n", text: dkkMWh(now) }),
      el("td", { class: "n" + (now - mod > 0 ? " bad" : " ok"), text: (now - mod > 0 ? "+" : "") + nf0.format(now - mod) }), el("td", { class: "n", text: apply }));
    $("bl-compare").replaceChildren(el("table", null, el("thead", null, el("tr", null, ["", "Model", "This build-up", "Difference", "Written to the model"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null,
        row("Electricity, all-in", m.electricity_price, e.per_mwh, "electricity_price = " + nf0.format(b.apply.electricity_price)),
        row("Gas " + b.year + ", excl. CO₂ tax / ETS2", m.gas_non_carbon, g.non_carbon_per_mwh, "baseline_fuel_price = " + nf0.format(b.apply.baseline_fuel_price)),
        row("Gas " + b.year + ", CO₂ tax + ETS2", m.gas_carbon, g.carbon_per_mwh, "model keeps its CO₂ path"),
        row("Gas " + b.year + ", all-in", m.gas_total, g.per_mwh, ""))));
    $("bl-apply-note").textContent = b.apply_note + " Prices: " + b.period_label + (b.fetched_at ? " (fetched " + b.fetched_at.slice(0, 10) + ")" : "") + ".";
    $("bl-apply").disabled = !(b.period !== "model");
    $("bl-warnings").replaceChildren(...b.warnings.map((w) => el("li", { text: w })), el("li", { class: "muted", style: "color:var(--ink-2)", text: b.vat + " The fee here is the share applied to this saving; the Results tab uses the contract deal you chose there." }));
    renderRates(b);
  }
  function renderRates(b) {
    const rows = Object.entries(b.rates).map(([k, r]) => {
      const inp = el("input", { type: "number", step: "any", value: String(+Number(r.value).toFixed(2)), "aria-label": r.label });
      inp.addEventListener("change", () => { const v = Number(inp.value); if (!Number.isFinite(v)) return; F.rates[k] = v; scheduleBill(true); });
      return el("tr", null, el("td", null, el("div", { text: r.label }), el("span", { class: "pill " + (r.kind === "assumption" ? "assumption" : "estimate"), text: r.kind })),
        el("td", null, inp, el("div", { class: "small muted", text: r.unit })), el("td", { class: "small", text: r.source }));
    });
    const reset = el("button", { class: "btn small", text: "Reset rates", onclick: () => { F.rates = {}; scheduleBill(true); } });
    $("bl-rates").replaceChildren(el("table", { class: "sources" }, el("thead", null, el("tr", null, ["Rate", "Value", "Source"].map((h) => el("th", { text: h })))), el("tbody", null, rows)),
      el("div", { style: "padding:8px" }, reset));
  }
  async function loadOwners() {
    const b = $("bl-owners"); b.disabled = true; b.textContent = "Loading…";
    try {
      F.owners = await api("/api/market/grid-owners");
      const sel = $("bl-owner"), keep = sel.value;
      sel.replaceChildren(el("option", { value: "", text: "— assumption (50 DKK/MWh) —" }), ...F.owners.map((o) => el("option", { value: o.gln, text: o.name })));
      sel.value = keep; b.hidden = true;
    } catch (e) { toast("Could not load grid companies: " + e.message); }
    finally { b.disabled = false; b.textContent = "Load grid companies"; }
  }
  async function onOwner() {
    const gln = $("bl-owner").value, sel = $("bl-code");
    sel.replaceChildren(el("option", { value: "", text: gln ? "Loading tariffs…" : "—" })); sel.disabled = true;
    if (!gln) { scheduleBill(true); return; }
    try {
      const codes = F.codes[gln] || (F.codes[gln] = await api("/api/market/tariff-codes?gln=" + encodeURIComponent(gln)));
      const usable = codes.filter((c) => c.coverage >= 0.8 && c.average !== null);
      sel.replaceChildren(el("option", { value: "", text: "— choose the customer's tariff —" }),
        ...usable.map((c) => el("option", { value: c.code, text: c.code + " · " + (c.note || c.description || "") + " · avg " + nf0.format(c.average) + " DKK/MWh" })));
      sel.disabled = false;
      if (!usable.length) toast("No tariff of this grid company covers the last 12 months.");
    } catch (e) { toast("Could not load tariffs: " + e.message); sel.replaceChildren(el("option", { value: "", text: "—" })); }
  }

  // ============================================================ flexibility
  async function runFlex() {
    const hours = $("fx-hours").value.split(/[,;\s]+/).filter(Boolean).map(Number);
    if (!hours.length || hours.some((x) => !Number.isFinite(x) || x < 0 || x > 72) || hours.length > 8) { toast("Enter up to 8 store sizes between 0 and 72 hours."); return; }
    const body = { overrides: state.overrides, area: area(), storage_hours: hours };
    const gln = $("bl-owner").value, code = $("bl-code").value;
    if (gln && code) { body.gln = gln; body.code = code; }
    $("fx-run").disabled = true; $("fx-status").textContent = "Calculating… (one optimisation per store size)";
    try {
      const r = await api("/api/market/flexibility", { method: "POST", body });
      F.flex = r; renderFlex(r); $("fx-status").textContent = "";
    } catch (e) { $("fx-status").textContent = errText(e); }
    finally { $("fx-run").disabled = false; }
  }
  function renderFlex(r) {
    const R = r.rows, best = R.reduce((a, x) => (x.saving > a.saving ? x : a), R[0]);
    const pick = R.find((x) => x.storage_hours === 4) || best;
    $("fx-kpis").replaceChildren(
      kpi("Electricity cost, running evenly", fmtM(r.flat_cost, 2) + " mDKK/yr", "avg " + nf0.format(r.avg_price_flat) + " DKK/MWh" + (r.with_tariff ? " (market + grid tariff)" : " (market price)")),
      kpi("Saving with a " + pick.storage_hours + "-hour store", fmtM(pick.saving, 2) + " mDKK/yr", fmtPct(pick.saving_pct, 1) + " · tank ≈ " + nf0.format(pick.tank_m3) + " m³", "good"),
      kpi("Saving with a " + best.storage_hours + "-hour store", fmtM(best.saving, 2) + " mDKK/yr", fmtPct(best.saving_pct, 1) + " · tank ≈ " + nf0.format(best.tank_m3) + " m³", "good"),
      kpi("Heat pump headroom", r.headroom.toFixed(2) + "×", "capacity ÷ average demand (" + r.capacity_mw.toFixed(2) + " ÷ " + r.demand_mw.toFixed(2) + " MW)"));
    chart("ch-flex", { type: "bar", data: { labels: R.map((x) => x.storage_hours + " h"), datasets: [
      { label: "Saving per year (DKK)", data: R.map((x) => x.saving), backgroundColor: css("--good"), yAxisID: "y" },
      { type: "line", label: "Average price paid (DKK/MWh)", data: R.map((x) => x.avg_price_paid), borderColor: css("--s4"), backgroundColor: css("--s4"), yAxisID: "y2" }] },
      options: { scales: { y: { beginAtZero: true, ticks: { color: css("--ink-2"), callback: (v) => (v / 1e3).toFixed(0) + "k" }, grid: { color: css("--line") } },
        y2: { position: "right", ticks: { color: css("--ink-2") }, grid: { display: false } }, x: { ticks: { color: css("--ink-2") }, grid: { display: false } } } } });
    $("fx-table").replaceChildren(el("table", null, el("thead", null, el("tr", null, ["Store", "MWh heat", "Tank (m³, 30 K)", "Electricity cost/yr", "Saving/yr", "%", "Avg price paid", "Customer keeps, yrs 1–5 / after"].map((h, i) => el("th", { class: i ? "n" : null, text: h })))),
      el("tbody", null, R.map((x) => el("tr", null, el("td", { text: x.storage_hours + " h" }), el("td", { class: "n", text: x.storage_mwh.toFixed(1) }), el("td", { class: "n", text: nf0.format(x.tank_m3) }),
        el("td", { class: "n", text: fmtDKK(x.cost) }), el("td", { class: "n", text: fmtDKK(x.saving) }), el("td", { class: "n", text: fmtPct(x.saving_pct, 1) }),
        el("td", { class: "n", text: nf0.format(x.avg_price_paid) }), el("td", { class: "n", text: fmtDKK(x.customer_tier1) + " / " + fmtDKK(x.customer_tier2) }))))));
    $("fx-assumptions").replaceChildren(el("li", { text: "Prices: " + r.area + ", " + String(r.from).slice(0, 10) + " to " + String(r.to).slice(0, 10) + (r.dso_note ? "; " + r.dso_note : "") + "." }),
      ...r.assumptions.map((a) => el("li", { text: a })),
      el("li", { text: "Under the shared-savings contract the lower electricity bill raises the saving, so provider gets " + fmtPct(r.share_tier1, 0) + " of it in years 1–5 and " + fmtPct(r.share_tier2, 0) + " after." }));
  }

  // ============================================================ Monte Carlo
  async function marketRanges() {
    const src = X.mcSource();
    try {
      const r = await api("/api/monte-carlo/market-ranges", { method: "POST", body: { scenario_id: src.scenario_id ?? null, overrides: src.overrides || {}, area: $("mc-mk-area").value, window: Number($("mc-mk-window").value) } });
      const st = X.mcState(); let n = 0;
      for (const v of st.vars) {
        const m = r.variables[v.key];
        if (!m) continue;
        X.mcEdit(v, "low", m.low); X.mcEdit(v, "high", m.high); X.mcEdit(v, "enabled", true); X.mcEdit(v, "source", m.source); n++;
      }
      const c = r.correlation_monthly;
      if (c !== null && c !== undefined) $("mc-rho").value = Math.max(-0.95, Math.min(0.95, c)).toFixed(2);
      X.renderMcVars();
      $("mc-market-note").textContent = "Market ranges: P5–P95 of 12-month average prices in " + r.area + " over the last " + r.window + " years, moved to today's model values (electricity " +
        (r.variables.electricity_price ? nf0.format(r.variables.electricity_price.delta_low) + " / +" + nf0.format(r.variables.electricity_price.delta_high) : "–") + ", gas " +
        (r.variables.gas_price ? nf0.format(r.variables.gas_price.delta_low) + " / +" + nf0.format(r.variables.gas_price.delta_high) : "–") + " DKK/MWh). " +
        (c !== null && c !== undefined ? "Electricity and gas moved together (monthly correlation " + c.toFixed(2) + "): the correlation field is set to it, so the two prices are drawn together. Set it to 0 to draw them independently." : "");
      toast(n ? "Electricity and gas ranges set from market data." : "No market ranges available.");
    } catch (e) { toast(errText(e)); }
  }

  // ============================================================ grant check
  async function runGrantCheck(force) {
    const body = { overrides: state.overrides, enterprise: $("gc-enterprise").value, category: $("gc-category").value };
    const key = JSON.stringify(body);
    if (!force && F.grant && F.grantKey === key) return;
    $("gc-run").disabled = true;
    try { const r = await api("/api/grant-check", { method: "POST", body }); F.grant = r; F.grantKey = key; renderGrantCheck(r); }
    catch (e) { $("gc-out").replaceChildren(el("p", { class: "small", text: errText(e) })); }
    finally { $("gc-run").disabled = false; }
  }
  function renderGrantCheck(r) {
    if (!r.ok) { $("gc-out").replaceChildren(el("p", { class: "small", text: (r.errors || []).join(" ") })); return; }
    const cards = r.programmes.map((p) => {
      const head = el("div", { class: "row", style: "justify-content:space-between;align-items:center" }, el("b", { text: p.name }),
        el("span", { class: "pill " + (p.eligible ? "pass" : "fail"), text: p.eligible ? (r.best === p.key ? "BEST FIT" : "ELIGIBLE") : "NOT ELIGIBLE" }));
      const body = [];
      if (p.key === "erhvervspuljen") {
        body.push(el("div", { class: "kpis", style: "grid-template-columns:repeat(2,minmax(0,1fr))" },
          kpi("Reading A: whole-project saving", fmtM(p.reading_a.grant, 2) + " mDKK", (p.reading_a.capped ? "capped at " : "") + fmtPct(p.reading_a.effective_rate, 0) + " (saving counted " + fmtM(p.reading_a.saving_counted, 2) + " mDKK/yr)", p.reading_a.capped ? "" : "good"),
          kpi("Reading B: customer's own saving", fmtM(p.reading_b.grant, 2) + " mDKK", (p.reading_b.capped ? "capped at " : "") + fmtPct(p.reading_b.effective_rate, 0) + " (saving counted " + fmtM(p.reading_b.saving_counted, 2) + " mDKK/yr)", "good")));
        body.push(el("p", { class: "small", text: "Rate for a " + p.enterprise + " enterprise, " + p.category + ": " + fmtPct(p.rate, 0) + " of " + fmtM(r.eligible_cost, 2) + " mDKK eligible cost = " + fmtM(p.requested, 2) + " mDKK asked for. " + p.bridge_note }));
      } else {
        body.push(el("p", { class: "small", text: p.eligible ? "Up to " + fmtPct(p.rate, 0) + " of total CAPEX (EUR " + (p.capex_eur / 1e6).toFixed(1) + "M) = " + fmtM(p.grant, 2) + " mDKK." : p.reason + ". " + (p.size_hint || "") }));
        body.push(el("p", { class: "small muted", text: p.payment }));
      }
      body.push(el("div", { class: "eyebrow", text: "To check" }), el("ul", { class: "small", style: "margin:0;padding-left:18px" }, p.checklist.map((c) => el("li", { text: c }))));
      body.push(el("div", { class: "small muted", text: "Source: " + p.source }));
      return el("div", { class: "card", style: "background:var(--bg)" }, head, ...body);
    });
    $("gc-out").replaceChildren(...cards);
  }

  // ================================================================ wiring
  hooks.tab.prices = () => { loadMarket(); scheduleBill(false); };
  hooks.tab.grants = () => { runGrantCheck(false); };
  hooks.result.push(() => { if (state.tab === "prices") scheduleBill(false); if (state.tab === "grants") runGrantCheck(false); });
  $("mk-area").addEventListener("change", () => { $("bl-area").value = $("mk-area").value; loadMarket(); scheduleBill(true); });
  $("bl-area").addEventListener("change", () => { $("mk-area").value = $("bl-area").value; loadMarket(); scheduleBill(true); });
  $("mk-refresh").addEventListener("click", refreshMarket);
  $("bl-period").addEventListener("change", () => {
    const custom = $("bl-period").value === "custom";
    $("bl-custom-e").hidden = !custom; $("bl-custom-g").hidden = !custom;
    if (custom && F.bill) {
      if ($("bl-spot").value === "") $("bl-spot").value = Math.round(F.bill.electricity.items[0].per_mwh);
      if ($("bl-gas").value === "") $("bl-gas").value = Math.round(F.bill.gas.items[0].per_mwh);
    }
    scheduleBill(true);
  });
  for (const id of ["bl-use", "bl-year", "bl-code", "bl-spot", "bl-gas"]) $(id).addEventListener("change", () => scheduleBill(true));
  $("bl-owner").addEventListener("change", onOwner);
  $("bl-owners").addEventListener("click", loadOwners);
  $("bl-apply").addEventListener("click", () => {
    if (!F.bill) return;
    X.setOverrides(F.bill.apply);
    toast("Model prices set: electricity " + nf0.format(F.bill.apply.electricity_price) + ", gas " + nf0.format(F.bill.apply.baseline_fuel_price) + " DKK/MWh. Save it as a scenario to keep it.");
  });
  $("fx-run").addEventListener("click", runFlex);
  $("mc-market").addEventListener("click", marketRanges);
  $("gc-run").addEventListener("click", () => runGrantCheck(true));
  for (const id of ["gc-enterprise", "gc-category"]) $(id).addEventListener("change", () => runGrantCheck(true));

  // ======================================================= customer proposal
  // Customer-facing: what they pay today, with the provider, what they keep, CO2.
  // Deliberately no IRR, DSCR, loan, grant or provider margins.
  async function logoDataUrl() {
    if (F.logo !== undefined) return F.logo;
    try {
      const blob = await (await fetch("/static/brand/calora-mark.png", { credentials: "same-origin" })).blob();
      F.logo = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = () => res(null); r.readAsDataURL(blob); });
    } catch (_) { F.logo = null; }
    return F.logo;
  }
  // Optional customer logo: read in the browser only (never uploaded), redrawn on a canvas so PNG, JPEG and SVG all work.
  async function customerLogo() {
    const f = $("pp-logo").files && $("pp-logo").files[0];
    if (!f) return null;
    if (f.size > 5e6) throw new Error("The logo file is larger than 5 MB.");
    const url = URL.createObjectURL(f);
    try {
      const im = await new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error("Could not read the logo image.")); i.src = url; });
      const w0 = im.naturalWidth || 300, h0 = im.naturalHeight || 100;
      const sc = f.type === "image/svg+xml" ? 800 / w0 : Math.min(1, 800 / w0);
      const cw = Math.max(1, Math.round(w0 * sc)), ch = Math.max(1, Math.round(h0 * sc));
      const cv = document.createElement("canvas"); cv.width = cw; cv.height = ch;
      cv.getContext("2d").drawImage(im, 0, 0, cw, ch);
      return { url: cv.toDataURL("image/png"), ratio: ch / cw };
    } finally { URL.revokeObjectURL(url); }
  }
  const DEAL_TEXT = {
    carbon_pass_through: "The fee is based on the gas price at signing for the gas itself, plus the CO2 tax (and any EU carbon price) actually charged each year. You are protected if gas gets cheaper; when carbon taxes rise, the saving and the fee rise together.",
    locked: "The fee is based on the gas price at signing for the whole contract. Every later rise in gas prices or carbon taxes stays with you.",
    full_indexation: "The fee is based on the actual gas price each year, so it follows the market both up and down.",
  };
  async function makeProposal() {
    const r = state.result;
    if (!r || !r.ok) { toast("Run the model first."); return; }
    const customer = $("pp-customer").value.trim();
    if (!customer) { toast("Enter the customer's name."); $("pp-customer").focus(); return; }
    const btn = $("pp-make"); btn.disabled = true; btn.textContent = "Preparing…";
    try { buildProposal(r, customer, $("pp-site").value.trim(), $("pp-contact").value.trim(), $("pp-sender").value.trim(), await logoDataUrl(), await customerLogo()); }
    catch (e) { console.error(e); toast("Proposal failed: " + e.message); }
    finally { btn.disabled = false; btn.textContent = "Download proposal"; }
  }
  function buildProposal(r, customer, site, contact, sender, logo, custLogo) {
    const { jsPDF } = window.jspdf;
    const T = X.pdfText, lc = X.lightCss;
    const doc = new jsPDF({ unit: "mm", format: "a4", compress: true });
    const W = 210, H = 297, M = 16, CW = W - 2 * M;
    const INK = [35, 26, 21], INK2 = [94, 81, 73], ACC = [228, 87, 46], GOOD = [29, 138, 107], SOFT = [252, 230, 220];
    let y = M;
    const P = X.customerRows(r), e = r.emissions && r.emissions.ok ? r.emissions : null;
    const cv = (k) => currentValue(k);
    const t1 = cv("savings_share_tier1_years"), s1 = cv("savings_share_tier1"), s2 = cv("savings_share_tier2"), years = P.length;
    const sum = (k, rows) => (rows || P).reduce((a, p) => a + (p[k] || 0), 0);
    const A = P.filter((p) => p.contract_year <= t1), B = P.filter((p) => p.contract_year > t1);
    const avg = (rows, k) => rows.length ? sum(k, rows) / rows.length : null;
    const mw = cv("thermal_capacity_kw") / 1000, heat = r.energy.useful_heat_mwh;
    const startYear = P.length ? (P[0].year || (cv("period0_calendar_year") + P[0].period)) : null;
    const co2ByYear = {}; if (e) for (const x of e.periods) co2ByYear[x.year] = x.saved_t;
    const today = new Date().toLocaleDateString("en-CA");
    const kdkk = (v) => v === null || v === undefined ? "–" : "DKK " + nf0.format(Math.round(v / 1000)) + "k";
    const mdkk = (v) => v === null || v === undefined ? "–" : "DKK " + (v / 1e6).toFixed(2) + "m";

    const text = (t, x, yy, size, color, style, opts) => { doc.setFont("helvetica", style || "normal"); doc.setFontSize(size); doc.setTextColor(...(color || INK)); doc.text(T(t), x, yy, opts || {}); };
    const para = (t, size = 9.5, color = INK2, gap = 2) => { doc.setFont("helvetica", "normal"); doc.setFontSize(size); doc.setTextColor(...color);
      const lines = doc.splitTextToSize(T(t), CW); doc.text(lines, M, y + size * 0.35); y += lines.length * size * 0.45 + gap; };
    const h2 = (t) => { y += 3; text(t, M, y + 5, 13, INK, "bold"); y += 8; doc.setDrawColor(...ACC); doc.setLineWidth(0.5); doc.line(M, y, M + 24, y); y += 5; };
    const need = (h) => { if (y + h > H - 18) { doc.addPage(); y = M; } };
    const img = (config, ratio, wPx = 900) => { const hPx = Math.round(wPx * ratio); const url = X.renderOffscreen(config, wPx, hPx); const hmm = CW * ratio; need(hmm + 2); doc.addImage(url, "PNG", M, y, CW, hmm); y += hmm + 3; };
    const box = (items) => { const n = items.length, w = (CW - (n - 1) * 4) / n, h = 24; need(h + 4);
      items.forEach(([label, value, note], i) => { const x = M + i * (w + 4);
        doc.setFillColor(...SOFT); doc.roundedRect(x, y, w, h, 2, 2, "F");
        text(label.toUpperCase(), x + 4, y + 6, 7, INK2);
        text(value, x + 4, y + 14.5, 14, i === 0 ? GOOD : INK, "bold");
        doc.setFont("helvetica", "normal"); doc.setFontSize(7.5); doc.setTextColor(...INK2); doc.text(doc.splitTextToSize(T(note || ""), w - 8).slice(0, 2), x + 4, y + 19); });
      y += h + 5; };

    // ---- page 1 ----
    if (logo) doc.addImage(logo, "PNG", M, y, 44, 44 * 113 / 503);
    if (custLogo) {  // customer's logo top right, at most 40 x 12 mm; the date moves below it
      const lw = Math.min(40, 12 / custLogo.ratio), lh = lw * custLogo.ratio;
      doc.addImage(custLogo.url, "PNG", W - M - lw, y, lw, lh);
    }
    text("Proposal · " + today, W - M, y + (custLogo ? 16 : 6), 9, INK2, "normal", { align: "right" });
    y += 20;
    text("Heat as a service", M, y + 8, 24, INK, "bold"); y += 12;
    text("for " + customer + (site ? ", " + site : ""), M, y + 6, 14, ACC); y += 11;
    if (contact) { text("Attention of " + contact, M, y + 4, 9.5, INK2); y += 7; }
    para("The provider designs, finances, installs, owns, operates and maintains a " + nf0.format(mw * 1000) + " kW industrial heat pump that replaces gas in your heat supply. You make no investment. You pay for the electricity the heat pump uses and pay the provider a share of what you save compared with running your gas boiler: " +
      fmtPct(s1, 0) + " of the saving in years 1–" + t1 + ", " + fmtPct(s2, 0) + " in years " + (t1 + 1) + "–" + years + "." + (cv("zero_fee_on_negative_savings") ? " In a year without a saving there is no fee." : "") +
      " provider carries the maintenance and repair of the heat pump.", 10.5, INK, 4);
    box([["You keep, " + years + " years", mdkk(sum("customer_net_saving")), "after the provider's fee, compared with gas"],
         ["Per year, years 1–" + t1, kdkk(avg(A, "customer_net_saving")), fmtPct(1 - s1, 0) + " of the saving"],
         ["Per year, from year " + (t1 + 1), kdkk(avg(B, "customer_net_saving")), fmtPct(1 - s2, 0) + " of the saving"],
         ["CO2 avoided, " + years + " years", e ? nf0.format(e.total_saved_t) + " t" : "–", e ? fmtPct(e.reduction, 0) + " lower than with gas" : ""]]);
    text("Your heat bill each year: gas boiler vs heat pump with the provider", M, y + 4, 10, INK, "bold"); y += 7;
    const cfg = X.customerConfig(r, lc);
    cfg.data.datasets.forEach((d) => { if (d.label === "Customer keeps") d.label = "You keep"; if (d.label === "Gas bill without the heat pump") d.label = "Your gas bill without the heat pump"; if (d.label === "Electricity & other heat-pump costs") d.label = "Electricity for the heat pump"; });
    img(cfg, 0.46);
    para("Each bar is what heat costs you with the heat pump: the electricity, the provider's fee and what you keep add up to the gas bill you would otherwise pay (dashed line). Figures in DKK per year, excl. VAT.", 8, INK2);

    // ---- page 2 ----
    doc.addPage(); y = M;
    h2("Year by year");
    doc.autoTable({ startY: y, margin: { left: M, right: M },
      head: [["Year", "Gas bill without heat pump", "Electricity for the heat pump", "Provider fee", "You keep", "CO2 avoided (t)"].map(T)],
      body: P.map((p) => [T((p.year ? p.year + " · " : "") + p.label), nf0.format(p.baseline_cost), nf0.format(p.hp_cost), nf0.format(p.revenue), nf0.format(p.customer_net_saving), co2ByYear[p.year] !== undefined ? nf0.format(co2ByYear[p.year]) : "–"])
        .concat([["Total", nf0.format(sum("baseline_cost")), nf0.format(sum("hp_cost")), nf0.format(sum("revenue")), nf0.format(sum("customer_net_saving")), e ? nf0.format(e.total_saved_t) : "–"]]),
      styles: { font: "helvetica", fontSize: 8.5, cellPadding: 1.8, textColor: INK, halign: "right", lineColor: [213, 220, 217], lineWidth: 0.1 },
      headStyles: { fillColor: SOFT, textColor: INK2, fontStyle: "bold" }, columnStyles: { 0: { halign: "left" } },
      didParseCell: (d) => { if (d.section === "body" && d.row.index === P.length) d.cell.styles.fontStyle = "bold"; } });
    y = doc.lastAutoTable.finalY + 4;
    para("DKK per year, excl. VAT. The gas bill uses the expected gas price each year, including the CO2 tax that rises until 2030.", 8);
    if (e) {
      h2("Your CO2 reduction");
      img(X.co2Config(e, lc), 0.34);
      para("Replacing gas with the heat pump removes about " + nf0.format(e.first_year_saved_t) + " t of CO2 in the first year (" + fmtPct(e.reduction, 0) + " over the contract). The direct emissions from your boiler (Scope 1) disappear; the heat pump's electricity (Scope 2) is counted at the Danish grid average, which keeps falling as more wind and solar come in. Figures you can use in your sustainability reporting once the plant runs and is measured.", 9);
    }

    // ---- page 3 ----
    need(120);
    h2("How the fee is set");
    para(DEAL_TEXT[cv("baseline_price_basis")] || "", 9.5, INK);
    para("The saving is measured each year as the cost of making the same heat with your gas boiler minus the cost of the heat pump's electricity. Provider invoices its share; you keep the rest.", 9.5, INK2, 3);
    h2("What the figures assume");
    const gasNote = "DKK " + nf0.format(cv("baseline_fuel_price")) + "/MWh incl. tariffs and CO2 tax (2025 level)";
    const rows = [["Heat demand", nf0.format(heat) + " MWh per year"], ["Heat pump", nf0.format(mw * 1000) + " kW, COP " + cv("system_cop")],
      ["Existing gas boiler efficiency", fmtPct(cv("baseline_heating_efficiency"), 0)], ["Gas price", gasNote],
      ["Electricity price", "DKK " + nf0.format(cv("electricity_price")) + "/MWh incl. tariffs and taxes"],
      ["Contract", years + " years from " + (startYear || "start of operation") + "; the provider's share " + fmtPct(s1, 0) + " (years 1–" + t1 + "), " + fmtPct(s2, 0) + " after"],
      ["Start of operation", startYear ? String(startYear) + " (after about " + cv("commissioning_delay_months") + " months of design and installation)" : "–"]];
    const applied = F.bill && F.bill.period !== "model" && Math.abs(cv("electricity_price") - F.bill.apply.electricity_price) < 0.5 && Math.abs(cv("baseline_fuel_price") - F.bill.apply.baseline_fuel_price) < 0.5;
    if (applied) rows.push(["Market prices", "Energinet day-ahead and neutral gas prices, " + F.bill.period_label + " (" + F.bill.area + ")"]);
    doc.autoTable({ startY: y, margin: { left: M, right: M }, body: rows.map((x) => x.map(T)), theme: "plain",
      styles: { font: "helvetica", fontSize: 9, cellPadding: 1.6, textColor: INK }, columnStyles: { 0: { fontStyle: "bold", cellWidth: 55, textColor: INK2 } } });
    y = doc.lastAutoTable.finalY + 4;
    h2("Next steps");
    ["Site visit and data: hourly gas use, temperatures and space for the heat pump.", "A firm offer with a fixed price for the installation and the contract terms.",
      "Public co-funding where the project qualifies (The provider prepares the application with you).", "Contract, installation and start of operation."]
      .forEach((t, i) => { need(8); text((i + 1) + ".", M, y + 4, 9.5, ACC, "bold"); doc.setFont("helvetica", "normal"); doc.setFontSize(9.5); doc.setTextColor(...INK); const l = doc.splitTextToSize(T(t), CW - 8); doc.text(l, M + 7, y + 4); y += l.length * 4.4 + 2; });
    y += 4;
    para("Indicative proposal. The figures are estimates based on the assumptions above and on public price data; they are not a binding offer. Your actual saving depends on energy prices and on your heat demand. A binding offer follows the site assessment.", 8, INK2);

    const pages = doc.getNumberOfPages();
    for (let p = 1; p <= pages; p++) {
      doc.setPage(p);
      text("Calora · Heat as a service · " + customer + (sender ? " · " + sender : ""), M, H - 8, 7.5, [123, 135, 131]);
      text("Page " + p + " of " + pages, W - M, H - 8, 7.5, [123, 135, 131], "normal", { align: "right" });
    }
    const safe = customer.replace(/[^A-Za-z0-9æøåÆØÅ _-]+/g, "").trim().replace(/\s+/g, "_") || "customer";
    doc.save("Proposal_" + safe + "_" + today + ".pdf");
  }
  $("pp-make").addEventListener("click", makeProposal);
  hooks.boot.push(() => { if (state.me && !$("pp-sender").value) $("pp-sender").value = state.me.name; });
  X.F = F;
})();
