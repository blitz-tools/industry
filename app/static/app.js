// Page behaviors, each block self-guarded so any page can carry any subset.
// Assets-page blocks are wrapped in window.initAssetsPage() so they can be
// re-bound after an in-place content swap (see swapMainContent) — swapped
// markup carries no executing scripts of its own.

// --- Sidebar drawer (narrow screens) --------------------------------------
(function () {
  const toggle = document.querySelector(".menu-toggle");
  if (!toggle) return;

  const close = () => {
    document.body.classList.remove("nav-open");
    toggle.setAttribute("aria-expanded", "false");
  };

  toggle.addEventListener("click", () => {
    const open = document.body.classList.toggle("nav-open");
    toggle.setAttribute("aria-expanded", String(open));
  });

  document.querySelector(".backdrop").addEventListener("click", close);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") close();
  });
})();

// --- The SDE import confirmation (the structures delete-dialog pattern) ------
(function () {
  const open = document.getElementById("sde-import-open");
  const dialog = document.getElementById("sde-import-dialog");
  if (!open || !dialog) return;
  open.addEventListener("click", () => dialog.showModal());
  dialog.addEventListener("click", (event) => {
    if (event.target.id === "sde-import-cancel" || event.target === dialog) {
      dialog.close();
    }
  });
})();

// --- Collapsible nav groups (Character, Corporation) ------------------------
(function () {
  document.querySelectorAll(".nav-group").forEach((group) => {
    const toggle = group.querySelector(".nav-group-toggle");
    const items = group.querySelector(".nav-group-items");
    if (!toggle || !items) return;

    // Storage key derives from the group id: #nav-corp-group keeps its
    // existing nav-corp-open key; #nav-character-group gets its own.
    const storageKey = `nav-${group.id.replace(/-group$/, "")}-open`;

    const setOpen = (open) => {
      items.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      try {
        localStorage.setItem(storageKey, String(open));
      } catch (error) {
        /* private browsing mode */
      }
    };

    toggle.addEventListener("click", () => setOpen(items.hidden));

    // The server already expanded the group when it holds the active
    // link; otherwise apply the remembered state.
    if (!items.querySelector("a.active")) {
      let saved = null;
      try {
        saved = localStorage.getItem(storageKey);
      } catch (error) {
        /* private browsing mode */
      }
      if (saved !== null) setOpen(saved === "true");
    }
  });
})();

// --- In-place content swaps (the assets-page pattern, generalized) --------------
// Filter changes, sort headers, and pager links fetch the new page and
// swap <main>'s content instead of a full navigation — no white-flash
// redraw, and scroll position survives. The URL is kept current via
// pushState so refresh/back still work. Pages opt in: the assets
// browser keeps its #asset-filter sentinel, and the URL-state data
// pages (skills, jobs, blueprints, wallets) mark their <main> with
// data-swap-nav.
//
// The rendering standard (owner direction 2026-12-24, extending the
// 2026-12-14 overlay): every swap shows the render overlay —
// "Rendering…" plus the live elapsed count — from the moment the
// fetch is in flight, and LOCKS the inputs for the duration: <main>
// goes inert (pointer and keyboard both), so a second click can
// never fire a racing fetch. A sequence guard supersedes stale
// responses — the newest swap owns the page, the overlay, and the
// teardown. A failed fetch falls back to full navigation and the
// overlay rides through it (the arriving page carries no overlay
// element, so no manual teardown is needed; the lock dies with the
// navigating document).
const showRenderOverlay = () => {
  // One overlay per page: a second wait reuses the visible element
  // (its counter keeps its own start).
  if (document.querySelector(".render-overlay")) return;
  const overlay = document.createElement("div");
  overlay.className = "render-overlay";
  // role=status announces the wait once; the ticking counter is
  // aria-hidden so screen readers don't re-announce every 100ms.
  overlay.setAttribute("role", "status");
  const spinner = document.createElement("span");
  spinner.className = "render-spinner";
  const label = document.createElement("span");
  label.textContent = "Rendering…";
  const counter = document.createElement("span");
  counter.className = "render-counter muted";
  counter.setAttribute("aria-hidden", "true");
  overlay.append(spinner, label, counter);
  const start = performance.now();
  const timer = window.setInterval(() => {
    counter.textContent = `${((performance.now() - start) / 1000).toFixed(1)}s`;
  }, 100);
  overlay.dataset.renderStart = String(start);
  overlay.dataset.renderTimer = String(timer);
  document.body.appendChild(overlay);
};
const hideRenderOverlay = () => {
  const overlay = document.querySelector(".render-overlay");
  if (!overlay) return;
  window.clearInterval(Number(overlay.dataset.renderTimer));
  overlay.remove();
};
const lockMainForRender = () => {
  const main = document.querySelector("main");
  if (!main) return;
  main.setAttribute("aria-busy", "true");
  main.inert = true;
};
const unlockMainForRender = () => {
  const main = document.querySelector("main");
  if (!main) return;
  main.removeAttribute("aria-busy");
  main.inert = false;
};

// The rendering standard's paired halves: begin shows the overlay AND
// locks the inputs (never one without the other — a wait you can click
// through is a race window), end releases both. Exposed for every
// swap path — the shared GET swap below, the planner's specialized
// swaps, and the page scripts' POST-save swaps — so a new surface
// adopts the standard by calling two functions, not by copying a
// third implementation.
window.beginRender = () => {
  showRenderOverlay();
  lockMainForRender();
};
window.endRender = () => {
  hideRenderOverlay();
  unlockMainForRender();
};

// The content swaps' sequence guard: any in-flight swap is superseded
// by a newer one, and only the newest owns the teardown (the overlay
// and the lock outlive their starter's staleness — a lock window can
// overlap a newer fetch only when the inputs were NOT locked, never
// under the standard).
let contentSwapSeq = 0;

// The one shared main-content swap (#495's sweep, owner direction
// 2026-12-24): GET a page, swap <main>'s children, push the URL, and
// re-bind every window.initXxx behavior — under the rendering
// standard (overlay + locked inputs + sequence guard). `top` lands
// the arriving page at the top (a new surface's natural arrival);
// the default keeps the viewport where it was (the standing rule).
// `after(main)` runs post-swap for a page's own nuance (an opened
// panel to reveal) — the page scripts' swapMains delegate here
// instead of reimplementing the fetch/parse/swap/rebind pipeline.
window.swapMainContent = async (
  url,
  { push = true, top = false, after } = {}
) => {
  const scrollY = window.scrollY;
  window.beginRender();
  const mySeq = ++contentSwapSeq;
  try {
    const response = await fetch(url, { headers: { "X-Requested-With": "fetch" } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const html = await response.text();
    if (mySeq !== contentSwapSeq) return; // a newer swap owns the page
    const doc = new DOMParser().parseFromString(html, "text/html");
    const current = document.querySelector("main");
    const next = doc.querySelector("main");
    if (!current || !next) throw new Error("unexpected page shape");
    current.replaceChildren(...next.childNodes);
    if (push) history.pushState({}, "", url);
    // Swapped markup carries script tags that do not execute — re-bind
    // its behaviors by hand, synchronously, before the next paint.
    // Every page script follows the window.initXxx() convention and
    // self-guards on its own elements, so calling all of them rebinds
    // whatever this page carries.
    Object.keys(window).forEach((key) => {
      if (/^init[A-Z]/.test(key) && typeof window[key] === "function") {
        window[key]();
      }
    });
    window.scrollTo({ top: top ? 0 : scrollY });
    if (after) after(current);
  } catch (error) {
    // Anything unexpected: fall back to a full navigation (the lock
    // and the overlay ride through it).
    if (mySeq === contentSwapSeq) window.location.assign(url);
    return;
  }
  if (mySeq !== contentSwapSeq) return; // a newer swap owns the page
  window.endRender();
};

const swapPageEligible = () =>
  !!document.querySelector("#asset-filter") ||
  !!document.querySelector("main [data-swap-nav], main[data-swap-nav]");

window.addEventListener("popstate", () => {
  if (swapPageEligible()) {
    swapMainContent(window.location.href, { push: false });
  }
});

// --- Filter forms that submit on change ---------------------------------------
// Simple dropdown filters (character picker on the data pages): changing
// the select navigates; <noscript> fallbacks carry an Apply button.
// Inside a swap-eligible page the "navigation" is the in-place swap —
// a select change must not reload the page or drop the viewport to
// the top. Delegated at the document level so it survives swaps
// without re-binding.
document.addEventListener("change", (event) => {
  const form = event.target.closest("form[data-autosubmit]");
  if (!form) return;
  if (event.target.name === "cat" && form.querySelector('select[name="grp"]')) {
    // Cascading selects inside an autosubmit form (the blueprints
    // pages' type > sub-type pair): a "cat" change resets the
    // dependent "grp" select BEFORE the form submits — the select
    // only disables on the next render, so clearing or swapping the
    // type would otherwise carry a stale sub-type into the URL.
    // Registered first, so it runs before the submit below.
    form.querySelector('select[name="grp"]').value = "";
  }
  if (!swapPageEligible() || !form.closest("[data-swap-nav]")) {
    form.submit();
    return;
  }
  const params = new URLSearchParams(new FormData(form));
  const query = params.toString();
  const action = form.getAttribute("action") || window.location.pathname;
  swapMainContent(action + (query ? `?${query}` : ""));
});

// --- Sort headers and pager links inside a swap-nav page -----------------------
// The data pages' column sorts and paged navigation fetch in place —
// the same URL-state links as before, minus the full reload. The
// assets browser's per-structure fragment sorts stay panel-local
// (scoped out by the marker) and keep their own handler.
document.addEventListener("click", (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest("thead a.sort-link, .pagination a");
  if (!link || !link.closest("[data-swap-nav]")) return;
  event.preventDefault();
  swapMainContent(link.href);
});

// --- The opportunities controls (the scan's chip links) ------------------------
// The scan is seconds-scale: the target chips, the markup floors, the
// near-miss toggle, and the blueprint slice re-run it, so their clicks
// swap in place under the rendering standard — the overlay names the
// wait and the locked inputs make a racing second scan impossible.
// Scoped to the scan region's id (never the generic data-swap-nav:
// other pages' chip buttons keep their own semantics); links marked
// data-no-swap (the Plan chip navigates to the planner for real — that
// page carries its own scripts) sit inside the region but navigate.
document.addEventListener("click", (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const region = document.getElementById("opportunities-scan");
  if (!region) return;
  const link = event.target.closest("a.chip-button");
  if (!link || !region.contains(link) || link.hasAttribute("data-no-swap")) {
    return;
  }
  event.preventDefault();
  swapMainContent(link.href);
});

// --- Assets page behaviors (re-bound after every swap) ------------------------
window.initAssetsPage = () => {
  // Asset structure panels. The fragment route is page-specific (character
  // vs corporation browser) and travels on the filter form.
  const structures = document.querySelectorAll("details.structure");
  if (structures.length) {
    const fragmentBase =
      document.querySelector("#asset-filter")?.dataset.fragmentBase ||
      "/assets/structure";
    const load = async (details, params) => {
      const body = details.querySelector(".structure-body");
      body.textContent = "Loading…";
      try {
        const response = await fetch(
          `${fragmentBase}/${details.dataset.locationId}?${params}`
        );
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        body.innerHTML = await response.text();
      } catch (error) {
        body.innerHTML = '<p class="warn">Failed to load — try again.</p>';
      }
    };

    // First expansion: page 1, carrying the page-level character and
    // category filters. The character selection may live only in the
    // session (bare /assets URL), so fall back to the picker's embedded
    // effective selection.
    const initialParams = () => {
      const params = new URLSearchParams();
      params.set("page", "1");
      const pageQuery = new URLSearchParams(window.location.search);
      let chars = pageQuery.get("chars");
      if (chars === null) {
        const picker = document.querySelector(".char-picker");
        chars = picker ? picker.dataset.chars || "" : "";
      }
      if (chars) params.set("chars", chars);
      const category = pageQuery.get("category");
      if (category) params.set("category", category);
      return params;
    };

    structures.forEach((details) => {
      // First expansion fetches page 1; later expansions are instant.
      details.addEventListener("toggle", () => {
        if (details.open && !details.dataset.loaded) {
          details.dataset.loaded = "1";
          load(details, initialParams());
        }
      });
      // Pagination and column-sort links inside the panel fetch and swap
      // in place; their hrefs already carry every param (page, chars,
      // category, sort, dir), so the link's own query is the fetch's
      // query.
      details.addEventListener("click", (event) => {
        const link = event.target.closest(".pagination a, thead a.sort-link");
        if (!link) return;
        event.preventDefault();
        load(details, new URLSearchParams(new URL(link.href).search));
      });
    });
  }

  // Assets filter form: submit on change via in-place swap. The form's
  // action is the page it belongs to (character or corporation browser);
  // the character selection only exists on the character page.
  const form = document.querySelector("#asset-filter");
  if (form) {
    const apply = () => {
      const params = new URLSearchParams();
      const boxes = [...form.querySelectorAll('input[name="chars"]')];
      if (boxes.length) {
        const checked = boxes.filter((box) => box.checked).map((box) => box.value);
        // Always carry the selection: "all" when every box is checked (so
        // the session remembers All, not a stale partial list), the joined
        // ids otherwise — empty for none.
        params.set(
          "chars",
          checked.length === boxes.length ? "all" : checked.join(",")
        );
      }
      for (const name of ["region", "category"]) {
        const value = form.querySelector(`select[name="${name}"]`).value;
        if (value) params.set(name, value);
      }
      const query = params.toString();
      const action = form.getAttribute("action") || "/assets";
      swapMainContent(action + (query ? `?${query}` : ""));
    };

    form.addEventListener("change", apply);

    // Select All / None and per-corporation toggles set checkbox state,
    // then apply like any other change.
    form.addEventListener("click", (event) => {
      const select = event.target.closest("[data-select]");
      if (select) {
        const check = select.dataset.select === "all";
        form.querySelectorAll('input[name="chars"]').forEach((box) => {
          box.checked = check;
        });
        apply();
        return;
      }
      const corp = event.target.closest(".corp-toggle");
      if (corp) {
        event.preventDefault(); // don't toggle the row's open/closed state
        const row = corp.closest(".corp-row");
        const boxes = [...row.querySelectorAll('input[name="chars"]')];
        const check = !boxes.every((box) => box.checked);
        boxes.forEach((box) => {
          box.checked = check;
        });
        apply();
      }
    });
  }

  // Sync button feedback.
  const syncForm = document.querySelector(".sync-form");
  if (syncForm) {
    syncForm.addEventListener("submit", () => {
      const button = syncForm.querySelector("button");
      if (button) {
        button.disabled = true;
        button.textContent = "Syncing…";
      }
    });
  }
};

window.initAssetsPage();
