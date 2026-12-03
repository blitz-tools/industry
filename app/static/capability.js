/* Capability page: the pool picker's select submits its form on
   change (the noscript fallback keeps the Go button). Everything else
   on the page is links — the character chips, paging, and the refresh
   POST all work without this file. */
(function () {
  "use strict";
  const form = document.querySelector("[data-pool-form]");
  if (!form) return;
  const select = form.querySelector("select[name=pool]");
  if (!select) return;
  select.addEventListener("change", () => form.submit());
})();
