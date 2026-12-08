/* Calora chart style: smooth lines without dots, rounded bars, dashed grid, round legend markers. */
(function () {
  "use strict";
  if (!window.Chart) return;
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  Chart.defaults.font.family = 'ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  Chart.defaults.font.size = 12;
  Chart.defaults.plugins.legend.labels.usePointStyle = true;
  Chart.defaults.plugins.legend.labels.pointStyle = "circle";
  Chart.defaults.plugins.legend.position = "bottom";
  Chart.defaults.plugins.tooltip.cornerRadius = 10;
  Chart.defaults.plugins.tooltip.padding = 10;
  Chart.register({
    id: "caloraStyle",
    beforeUpdate(chart) {
      const base = chart.config.type;
      for (const d of chart.data.datasets) {
        const t = d.type || base;
        if (t === "line") {
          if (!d.borderDash) { d.tension = 0.35; d.borderWidth = 2.5; }
          d.pointRadius = 0; d.pointHoverRadius = 5;
        } else if (t === "bar") {
          d.borderRadius = 6; d.borderSkipped = false; d.maxBarThickness = 38;
        } else if (t === "doughnut" || t === "pie") {
          d.borderWidth = 3; d.borderColor = css("--surface") || "#fff"; d.borderRadius = 6;
        }
      }
      const sc = chart.options.scales || {};
      for (const k of Object.keys(sc)) {
        const s = sc[k];
        if (!s) continue;
        s.border = Object.assign({}, s.border, { display: false, dash: [3, 4] });
        if (s.grid && s.grid.display !== false) s.grid.color = css("--line");
      }
    },
  });
})();
