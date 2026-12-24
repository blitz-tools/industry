/* Capability pages (/capability and the gap report): same-page
   navigation — paging, the group filter, the pool picker, the
   character chips, the count form, the Acquire panels — swaps <main>
   in place so the viewport never bounces (the owner's standing rule).
   The swaps ride app.js's shared swapMainContent — the rendering
   standard (the "Rendering…" overlay with the inputs locked for the
   duration; a pool change's first-visit match takes seconds, and a
   second click can never race it) — and an opened Acquire panel
   scrolls into view (the 2026-12-03 review directions). Cross-page
   links (Plan →, Open in planner, the sidebar) navigate natively. */
(function () {
  "use strict";

  window.initCapabilityPage = () => {
    const form = document.querySelector("[data-pool-form]");
    if (!form) return;
    // Every view select navigates through the same in-place swap —
    // pool, market, and cost basis alike (a native form submit reloads
    // the whole page, which reads as the screen redrawing; a market or
    // basis change re-keys the snapshot, so the wait must read as
    // loading too). The pct input applies through the form's submit
    // (the Apply button), which the data-swap binding below intercepts.
    form.querySelectorAll("select").forEach((select) => {
      if (select.dataset.bound) return;
      select.dataset.bound = "1";
      select.addEventListener("change", () => {
        swapMain(formUrl(form));
      });
    });
  };

  const formUrl = (form) => {
    const url = new URL(form.action, window.location.origin);
    new FormData(form).forEach((value, key) => {
      if (typeof value === "string") url.searchParams.set(key, value);
    });
    return url.toString();
  };

  const swapMain = (url, push = true) => {
    // The shared swap carries the rendering standard (overlay, locked
    // inputs, the sequence guard) and re-binds every initXxx; the
    // acquire-panel centering is this page's own nuance.
    window.swapMainContent(url, {
      push,
      after: () => {
        if (
          new URL(url, window.location.origin).searchParams.has("acquire")
        ) {
          const panel = document.querySelector("main .residue-card");
          if (panel) panel.scrollIntoView({ block: "center" });
        }
      },
    });
  };

  document.addEventListener("click", (event) => {
    const link = event.target.closest("main a[href^='/capability']");
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    // Only same-page links swap in place; the planner, the ranked
    // page, and the sidebar navigate natively.
    if (new URL(link.href).pathname !== window.location.pathname) return;
    event.preventDefault();
    swapMain(link.href);
  });

  // The ladder's count form swaps too (a native GET submit would
  // reload the page and drop the viewport).
  document.addEventListener("submit", (event) => {
    const form = event.target.closest("main form[data-swap]");
    if (!form) return;
    event.preventDefault();
    swapMain(formUrl(form));
  });

  window.addEventListener("popstate", () => {
    swapMain(window.location.href, false);
  });

  window.initCapabilityPage();
})();
