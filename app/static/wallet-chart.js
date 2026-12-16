// The flow charts' hover layer (the analytics page's two lenses —
// the plan-attributed P&L and the wallet's total movement): the
// crosshair snaps to the nearest bucket and one tooltip lists every
// series at that X (the hit rects are full-height per-bucket bands,
// so the target is the column's whole lane, never just the painted
// pixels). Tooltip DOM is built with textContent — the labels and
// values are data. Keyboard focus drives the same readout as hover.
// Wrapped in window.initWalletChart() per the page-script convention
// so the swaps' generic re-bind re-runs it against fresh markup; one
// binding per [data-wallet-chart] block, each scoped to its own
// crosshair, tooltip, and frame (#362's slice).

window.initWalletChart = () => {
  "use strict";

  document.querySelectorAll("[data-wallet-chart]").forEach((chart) => {
    const crosshair = chart.querySelector(".chart-crosshair");
    const tooltip = chart.querySelector(".chart-tooltip");
    const frame = chart.querySelector(".chart-frame");
    const hits = Array.from(chart.querySelectorAll(".chart-hit"));
    if (!crosshair || !tooltip || !frame || hits.length === 0) {
      return;
    }

    // The legend keys' colors, read from the CSS variables so the
    // tooltip's line-keys always match the marks.
    const styles = getComputedStyle(document.documentElement);
    const colors = {
      revenue: styles.getPropertyValue("--chart-revenue").trim(),
      expense: styles.getPropertyValue("--chart-expense").trim(),
      net: styles.getPropertyValue("--chart-net").trim(),
    };

    function row(name, value, color) {
      const p = document.createElement("p");
      p.className = "tooltip-row";
      const key = document.createElement("span");
      key.className = "tooltip-key";
      key.style.background = color;
      const strong = document.createElement("span");
      strong.className = "tooltip-value";
      strong.textContent = value;
      const label = document.createElement("span");
      label.className = "tooltip-name";
      label.textContent = name;
      p.append(key, strong, label);
      return p;
    }

    function show(hit) {
      // The SVG scales to the frame's width; map the hit's viewBox
      // geometry onto the rendered pixels for the crosshair position.
      const svg = chart.querySelector("svg");
      const scale = svg.clientWidth / svg.viewBox.baseVal.width;
      const x = (parseFloat(hit.getAttribute("x")) +
        parseFloat(hit.getAttribute("width")) / 2) * scale;
      crosshair.setAttribute("x1", x / scale);
      crosshair.setAttribute("x2", x / scale);
      crosshair.style.visibility = "visible";

      tooltip.replaceChildren();
      const date = document.createElement("p");
      date.className = "tooltip-date";
      date.textContent = hit.dataset.label;
      tooltip.append(
        date,
        row("Revenue", hit.dataset.revenue, colors.revenue),
        row("Expenses", hit.dataset.expense, colors.expense),
        row("Net", hit.dataset.net, colors.net),
      );
      // Unhide before measuring — a hidden element measures zero, and
      // the flip/clamp math below needs the real width.
      tooltip.hidden = false;
      // Anchor beside the crosshair, flipping inside at the right edge.
      const flip = x > frame.clientWidth - tooltip.offsetWidth - 16;
      tooltip.style.left = flip
        ? `${frame.clientWidth - tooltip.offsetWidth - 8}px`
        : `${Math.min(x + 8, frame.clientWidth - tooltip.offsetWidth - 8)}px`;
    }

    function hide() {
      crosshair.style.visibility = "hidden";
      tooltip.hidden = true;
    }

    hits.forEach((hit) => {
      hit.addEventListener("pointerenter", () => show(hit));
      hit.addEventListener("focus", () => show(hit));
      hit.addEventListener("blur", hide);
    });
    chart.querySelector("svg").addEventListener("pointerleave", hide);
  });
};

window.initWalletChart();
