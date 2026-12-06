// Observability owner panels: remembered open/closed per owner (the
// roster.js localStorage pattern, keyed on the owner ref so same-named
// owners never collide). Loaded immediately after the panel markup so
// remembered states apply during parsing, before the browser's first
// paint.

window.initObservabilityOwners = () => {
  const rows = document.querySelectorAll("details.obs-owner");
  rows.forEach((row) => {
    const key = `obs-owner-open:${row.dataset.owner}`;
    let saved = null;
    try {
      saved = localStorage.getItem(key);
    } catch (error) {
      /* private browsing mode */
    }
    if (saved !== null) row.open = saved === "true";
    row.addEventListener("toggle", () => {
      try {
        localStorage.setItem(key, String(row.open));
      } catch (error) {
        /* private browsing mode */
      }
    });
  });
};

window.initObservabilityOwners();

// Line-chart crosshair + tooltip: the vertical hairline tracks the
// pointer and snaps to the nearest sample; the readout lists every
// series at that X (values lead, names follow — the legend's hierarchy
// inverted). The data comes from the JSON twin beside the SVG, whose
// points carry the pixel coordinates the server drew, so no scale
// math runs here. Labels are inserted with textContent only.
window.initObservabilityCharts = () => {
  document.querySelectorAll("figure.chart-figure").forEach((figure) => {
    const source = figure.querySelector("script[type='application/json']");
    const svg = figure.querySelector("svg.line-chart");
    const tooltip = figure.querySelector(".chart-tooltip");
    const crosshair = svg && svg.querySelector(".chart-crosshair");
    if (!source || !svg || !tooltip || !crosshair) return;
    let data;
    try {
      data = JSON.parse(source.textContent);
    } catch (error) {
      return;
    }
    if (!data.series || !data.series.length) return;

    const view = svg.viewBox.baseVal;
    const toViewX = (clientX) => {
      const rect = svg.getBoundingClientRect();
      return rect.width ? ((clientX - rect.left) * view.width) / rect.width : 0;
    };

    const hide = () => {
      crosshair.setAttribute("visibility", "hidden");
      tooltip.hidden = true;
    };

    const render = (x) => {
      let anchor = null;
      data.series.forEach((series) => {
        series.points.forEach((point) => {
          const distance = Math.abs(point.x - x);
          if (anchor === null || distance < anchor.distance) {
            anchor = { distance, point };
          }
        });
      });
      if (anchor === null) return;
      crosshair.setAttribute("x1", anchor.point.x);
      crosshair.setAttribute("x2", anchor.point.x);
      crosshair.setAttribute("visibility", "visible");
      tooltip.replaceChildren();
      data.series.forEach((series) => {
        let close = series.points[0];
        series.points.forEach((point) => {
          if (
            Math.abs(point.x - anchor.point.x) < Math.abs(close.x - anchor.point.x)
          ) {
            close = point;
          }
        });
        const row = document.createElement("p");
        const key = document.createElement("span");
        key.className = "chart-tooltip-key";
        key.style.background = series.hue;
        const value = document.createElement("strong");
        value.textContent = close.value;
        const name = document.createElement("span");
        name.className = "chart-tooltip-name";
        name.textContent = series.name;
        row.append(key, value, name);
        tooltip.append(row);
      });
      tooltip.hidden = false;
      const scale = view.width / svg.getBoundingClientRect().width;
      // The tooltip positions against the figure (its offsetParent),
      // the crosshair against the svg — the framed figure's padding
      // and border sit between them, so the svg's own offsets close
      // the gap and the two stay anchored together.
      const left = Math.min(
        Math.max(anchor.point.x / scale + 12 + svg.offsetLeft, 0),
        Math.max(
          svg.offsetLeft + svg.getBoundingClientRect().width - tooltip.offsetWidth - 8,
          0
        )
      );
      tooltip.style.left = `${left}px`;
      tooltip.style.top = `${svg.offsetTop}px`;
    };

    svg.addEventListener("pointermove", (event) => render(toViewX(event.clientX)));
    svg.addEventListener("pointerleave", hide);
    // Keyboard parity: focus shows the readout at the latest sample.
    svg.addEventListener("focus", () => render(view.width));
    svg.addEventListener("blur", hide);
  });
};

window.initObservabilityCharts();

// The periodic redraw (owner direction 2026-12-06): the panels
// fragment is fetched on a timer and swapped into #obs-panels IN
// PLACE — never a page refresh, so the scroll position never moves
// and the owner panels' remembered open/closed state re-applies to
// the fresh nodes (the redraw re-runs both inits above; the swap
// discarded the old listeners with the old DOM). The interval is
// 30 seconds — live enough for a watching admin, trivial for SQLite
// (the fragment is the page's normal read-only render). Hidden tabs
// skip the fetch entirely, and returning to a tab refreshes at once
// when due; the chip toggles the timer with its state remembered in
// localStorage (the corp-rows convention). A failed fetch keeps the
// last content and flags the chip stale, retrying next tick.
window.initObservabilityRefresh = () => {
  const panels = document.getElementById("obs-panels");
  const chip = document.querySelector(".obs-live");
  if (!panels || !chip) return;

  const INTERVAL_SECONDS = 30;
  const LIVE_KEY = "obs-live-enabled";
  const baseTitle = chip.title;
  let live = true;
  try {
    live = localStorage.getItem(LIVE_KEY) !== "false";
  } catch (error) {
    /* private browsing mode */
  }
  let remaining = INTERVAL_SECONDS;
  let fetching = false;
  let lastRedrawnAt = Date.now();

  const paint = () => {
    chip.dataset.live = String(live);
    chip.textContent = live ? `Live · ${remaining}s` : "Paused";
  };

  const redraw = async () => {
    if (fetching) return;
    fetching = true;
    try {
      const response = await fetch("/admin/sync/panels", {
        headers: { "X-Requested-With": "fetch" },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      panels.innerHTML = await response.text();
      window.initObservabilityOwners();
      window.initObservabilityCharts();
      delete chip.dataset.stale;
      chip.title = baseTitle;
      lastRedrawnAt = Date.now();
    } catch (error) {
      // The last content stays; the chip says so until a redraw lands.
      chip.dataset.stale = "true";
      chip.title = `${baseTitle} (last redraw failed — retrying)`;
    } finally {
      fetching = false;
    }
  };

  window.setInterval(() => {
    if (!live || document.hidden) return;
    remaining -= 1;
    if (remaining <= 0) {
      remaining = INTERVAL_SECONDS;
      redraw();
    }
    paint();
  }, 1000);

  // The countdown freezes while hidden (the tick skips), so returning
  // to a long-idle tab checks the CLOCK, not the counter: one refresh
  // at once when the data is a full interval old, never a stale read
  // behind a chip that still counts down.
  document.addEventListener("visibilitychange", () => {
    if (
      !document.hidden &&
      live &&
      Date.now() - lastRedrawnAt >= INTERVAL_SECONDS * 1000
    ) {
      remaining = INTERVAL_SECONDS;
      redraw();
    }
  });

  chip.addEventListener("click", () => {
    live = !live;
    try {
      localStorage.setItem(LIVE_KEY, String(live));
    } catch (error) {
      /* private browsing mode */
    }
    if (live) {
      remaining = INTERVAL_SECONDS;
      redraw(); // resuming shows current data at once
    }
    paint();
  });

  paint();
};

window.initObservabilityRefresh();
