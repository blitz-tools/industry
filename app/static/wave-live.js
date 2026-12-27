// The live wave bar (owner direction 2026-12-16): the bar fragment is
// fetched on a timer and swapped into #wave-bar-live IN PLACE — never
// a page refresh, so the scroll never moves, the active tab stays,
// and anything the viewer is mid-interaction with (a marking chip, an
// open dialog, the pager's wave) is untouched: the swap is scoped to
// the bar's own DOM. The observation moves the line (#325); the
// 30-second cadence is live enough for a watching owner and bounded
// by the syncs' own anyway (jobs ~5 min, the refresh tick ~5 min).
//
// The wiring survives the marking actions' <main> swaps without
// re-initialization: the timer is a singleton (a swapped arrival
// re-calling the init is a no-op), the chip's click rides
// document-level delegation (the swap never orphans the listener),
// and every tick re-queries the container and chip fresh — the
// post-swap nodes are found, not the pre-swap ones. The chip lives
// inside the swapped region, so its state is re-applied by paint()
// after every swap. Hidden tabs skip the fetch entirely; returning to
// a tab refreshes at once when due; the chip toggles the timer with
// its state remembered in localStorage (the corp-rows convention). A
// failed fetch keeps the last bar and flags the chip stale, retrying
// next tick.
//
// One timer, two surfaces (the #198 Gantt joined the pattern): the
// container is whichever live region the page mounts — the plan
// detail's bar (#wave-bar-live, fetched by plan id) or the overview's
// Gantt (#gantt-live, whose data-src carries the fragment URL). They
// never share a page, so the singleton stays a singleton.
window.initWaveBarLive = () => {
  if (window.__waveBarLive) return;
  window.__waveBarLive = true;

  const INTERVAL_SECONDS = 30;
  const LIVE_KEY = "wave-live-enabled";
  let live = true;
  try {
    live = localStorage.getItem(LIVE_KEY) !== "false";
  } catch (error) {
    /* private browsing mode */
  }
  let remaining = INTERVAL_SECONDS;
  let fetching = false;
  let lastRedrawnAt = Date.now();
  let stale = false;

  // Fresh queries every time — the DOM under the container turns over
  // (every fragment swap, every marking action's main swap).
  const container = () =>
    document.getElementById("wave-bar-live") ||
    document.getElementById("gantt-live");
  const chip = () => container()?.querySelector(".wave-live");

  const paint = () => {
    const el = chip();
    if (!el) return;
    el.dataset.live = String(live);
    el.textContent = live ? `Live · ${remaining}s` : "Paused";
    if (stale) el.dataset.stale = "true";
    else delete el.dataset.stale;
  };

  const redraw = async () => {
    const el = container();
    if (!el || fetching) return;
    fetching = true;
    try {
      // The surface's own fragment URL: the Gantt carries data-src,
      // the plan bar derives its own from the plan id.
      const url =
        el.dataset.src || `/plans/${el.dataset.plan}/waves/bar`;
      const response = await fetch(url, {
        headers: { "X-Requested-With": "fetch" },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const markup = await response.text();
      // A marking action's main swap can land while the fetch was in
      // flight: the container we started with is detached, and the
      // fresh one carries the server's own current bar — skip rather
      // than swap into the orphan.
      if (!el.isConnected) return;
      // The swap preserves what the viewer holds ON the bar: the
      // legend's open state, and focus when it's inside the region.
      const legend = el.querySelector(".wave-legend");
      const legendOpen = legend ? legend.open : false;
      const held = document.activeElement;
      const heldSelector = el.contains(held)
        ? Array.from(held.classList)
            .map((name) => `.${name}`)
            .join("")
        : null;
      el.innerHTML = markup;
      const freshLegend = el.querySelector(".wave-legend");
      if (freshLegend) freshLegend.open = legendOpen;
      if (heldSelector) {
        el.querySelector(heldSelector)?.focus();
      }
      stale = false;
      lastRedrawnAt = Date.now();
      paint();
    } catch (error) {
      // The last bar stays; the chip says so until a redraw lands.
      stale = true;
      paint();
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

  // Document-level delegation: the chip turns over with every swap,
  // so the listener never binds to the node — it binds once and
  // matches whatever wears the class. Clicking back to live refreshes
  // at once (never a stale bar behind a chip that reads Live).
  document.addEventListener("click", (event) => {
    const el = event.target.closest(".wave-live");
    if (!el) return;
    live = !live;
    try {
      localStorage.setItem(LIVE_KEY, String(live));
    } catch (error) {
      /* private browsing mode */
    }
    if (live) {
      remaining = INTERVAL_SECONDS;
      redraw();
    }
    paint();
  });

  paint();
};

window.initWaveBarLive();
