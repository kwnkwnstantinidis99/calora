/* Calora shell: page title, the "All assumptions" drawer and the quick levers on Overview.
   Levers write into the same input fields as the drawer, so the model logic is unchanged. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const title = $("page-title");
  function syncTitle() {
    const b = document.querySelector('.tabs button[aria-selected="true"] .lbl');
    if (b && title) title.textContent = b.textContent;
  }
  new MutationObserver(syncTitle).observe(document.querySelector(".tabs"), { subtree: true, attributes: true, attributeFilter: ["aria-selected"] });
  syncTitle();

  // ---- drawer ----
  const back = $("drawer-backdrop"), btn = $("toggle-inputs");
  function drawer(open) {
    document.body.classList.toggle("drawer-open", open);
    back.hidden = !open; btn.setAttribute("aria-pressed", String(open));
  }
  btn.addEventListener("click", () => drawer(!document.body.classList.contains("drawer-open")));
  back.addEventListener("click", () => drawer(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") drawer(false); });
  drawer(false);

  // ---- quick levers ----
  const LEVERS = [
    { id: "system_cop", label: "Heat pump COP", min: 2, max: 5, step: 0.05, fmt: (v) => v.toFixed(2) },
    { id: "electricity_price", label: "Electricity price", unit: "DKK/MWh", min: 300, max: 1800, step: 10, fmt: (v) => Math.round(v) },
    { id: "baseline_fuel_price", label: "Gas price", unit: "DKK/MWh", min: 250, max: 1400, step: 10, fmt: (v) => Math.round(v) },
    { id: "equivalent_full_load_hours", label: "Full-load hours", unit: "h/yr", min: 2000, max: 8500, step: 100, fmt: (v) => Math.round(v) },
    { id: "grant_rate", label: "Grant rate", unit: "%", min: 0, max: 60, step: 1, fmt: (v) => Math.round(v) },
    { id: "savings_share_tier1", label: "Provider share, early years", unit: "%", min: 40, max: 100, step: 1, fmt: (v) => Math.round(v) },
    { id: "loan_interest_rate", label: "Loan interest", unit: "%", min: 2, max: 14, step: 0.25, fmt: (v) => v.toFixed(2) },
  ];
  const list = $("lv-list");
  if (!list) return;
  const rows = {};
  let dragging = null;
  function field(id) {
    let f = $("in-" + id);
    if (!f && $("search").value) { $("search").value = ""; $("search").dispatchEvent(new Event("input", { bubbles: true })); f = $("in-" + id); }
    return f;
  }
  for (const L of LEVERS) {
    const range = document.createElement("input");
    range.type = "range"; range.min = L.min; range.max = L.max; range.step = L.step; range.setAttribute("aria-label", L.label);
    const val = document.createElement("span"); val.className = "lv-val";
    const row = document.createElement("div"); row.className = "lv";
    row.innerHTML = '<div class="lv-top"><span class="lv-name"></span><span class="lv-reset" hidden>reset</span></div>';
    row.querySelector(".lv-name").textContent = L.label;
    row.querySelector(".lv-top").append(val);
    row.append(range);
    list.append(row);
    rows[L.id] = { L, range, val, row };
    range.addEventListener("input", () => {
      dragging = L.id;
      const v = Number(range.value);
      val.textContent = L.fmt(v) + (L.unit ? " " + L.unit : "");
      const f = field(L.id);
      if (f) { f.value = String(v); f.dispatchEvent(new Event("input", { bubbles: true })); }
    });
    range.addEventListener("change", () => { dragging = null; });
    row.querySelector(".lv-reset").addEventListener("click", () => {
      const r = document.querySelector('#in-' + L.id);
      const reset = r && r.closest(".inp") && r.closest(".inp").querySelector(".reset");
      if (reset) reset.click();
    });
  }
  function refresh() {
    for (const id of Object.keys(rows)) {
      if (id === dragging) continue;
      const { L, range, val, row } = rows[id];
      const f = $("in-" + id);
      if (!f || f.value === "") { row.classList.add("off"); continue; }
      row.classList.remove("off");
      const v = Number(f.value);
      range.value = String(Math.min(L.max, Math.max(L.min, v)));
      val.textContent = L.fmt(v) + (L.unit ? " " + L.unit : "");
      const changed = f.closest(".inp") && f.closest(".inp").classList.contains("changed");
      row.classList.toggle("changed", !!changed);
      row.querySelector(".lv-reset").hidden = !changed;
    }
  }
  new MutationObserver(() => setTimeout(refresh, 0)).observe($("groups"), { childList: true, subtree: true });
  new MutationObserver(() => setTimeout(refresh, 0)).observe($("kpis"), { childList: true });
})();
