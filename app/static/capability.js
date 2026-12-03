/* Capability pages (/capability and the gap report): same-page
   navigation — paging, the group filter, the pool picker, the
   character chips, the count form, the Acquire panels — swaps <main>
   in place so the viewport never bounces (the owner's standing rule;
   the planner's swapMain pattern). While a swap is pending the main
   dims under a Loading chip (a pool change's first-visit match takes
   seconds — the wait must read as loading, not a dead page), and an
   opened Acquire panel scrolls into view (the 2026-12-03 review
   directions). Cross-page links (Plan →, Open in planner, the
   sidebar) navigate natively. */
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
    const current = document.querySelector("main");
    if (!current) return;
    const scrollY = window.scrollY;
    current.classList.add("is-loading");
    fetch(url, { headers: { "X-Requested-With": "fetch" } })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.text();
      })
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        const next = doc.querySelector("main");
        if (!next) throw new Error("unexpected page shape");
        current.replaceChildren(...next.childNodes);
        if (push) history.pushState({}, "", url);
        window.initCapabilityPage();
        // An opened acquisition panel centers in the viewport (the
        // clicked row may sit anywhere on the page); every other swap
        // keeps the viewport exactly where it was.
        if (
          new URL(url, window.location.origin).searchParams.has("acquire")
        ) {
          const panel = current.querySelector(".residue-card");
          if (panel) panel.scrollIntoView({ block: "center" });
        } else {
          window.scrollTo({ top: scrollY });
        }
      })
      .catch(() => {
        window.location.assign(url);
      })
      .finally(() => current.classList.remove("is-loading"));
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
