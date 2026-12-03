/* Capability page: the pool picker's select submits its form on
   change (the noscript fallback keeps the Go button), and same-page
   navigation — paging, the group filter, the character chips — swaps
   <main> in place so the viewport never bounces to the top (the
   owner's standing rule; the planner's swapMain pattern). Cross-page
   links (Plan →, Report →, the sidebar) navigate natively. */
(function () {
  "use strict";

  window.initCapabilityPage = () => {
    const form = document.querySelector("[data-pool-form]");
    if (!form) return;
    const select = form.querySelector("select[name=pool]");
    if (!select || select.dataset.bound) return;
    select.dataset.bound = "1";
    select.addEventListener("change", () => form.submit());
  };

  const swapMain = (url, push = true) => {
    const scrollY = window.scrollY;
    fetch(url, { headers: { "X-Requested-With": "fetch" } })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.text();
      })
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        const current = document.querySelector("main");
        const next = doc.querySelector("main");
        if (!current || !next) throw new Error("unexpected page shape");
        current.replaceChildren(...next.childNodes);
        if (push) history.pushState({}, "", url);
        window.initCapabilityPage();
        window.scrollTo({ top: scrollY });
      })
      .catch(() => {
        window.location.assign(url);
      });
  };

  document.addEventListener("click", (event) => {
    const link = event.target.closest("main a[href^='/capability']");
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    // Only same-page links swap in place; the report, the planner, and
    // anything else navigate natively.
    if (new URL(link.href).pathname !== window.location.pathname) return;
    event.preventDefault();
    swapMain(link.href);
  });

  window.addEventListener("popstate", () => {
    if (document.querySelector("[data-pool-form]")) {
      swapMain(window.location.href, false);
    }
  });

  window.initCapabilityPage();
})();
