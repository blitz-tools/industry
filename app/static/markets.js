// Markets page (M15's market manager): the kind select toggles the
// region/structure fields, and both fields are type-aheads (regions via
// the ESI universe catalog, player structures via the asset sync's
// sightings) that set their hidden ids on pick. Navigation and saves
// swap <main> in place (the assets-page pattern) instead of full page
// loads; swapped markup carries no executable scripts, so
// initMarketsPage re-binds after every swap. Page-scoped: base.html
// loads this only on /markets.

window.initMarketsPage = () => {
  const form = document.querySelector(".market-form");
  if (!form) return;

  // --- Kind-driven field visibility ---------------------------------------

  const kindInput = form.querySelector("#market-kind");
  const regionField = form.querySelector("#field-region");
  const structureField = form.querySelector("#field-structure");

  function refreshKindFields() {
    if (!kindInput) return;
    const kind = kindInput.value;
    if (regionField) regionField.hidden = kind !== "region";
    if (structureField) structureField.hidden = kind !== "structure";
  }

  if (kindInput && kindInput.tagName === "SELECT") {
    kindInput.addEventListener("change", refreshKindFields);
  }
  refreshKindFields();

  // --- Type-aheads (the planner autocomplete, repurposed) ------------------

  function makeTypeAhead({ queryId, dropdownId, hiddenId, endpoint, key,
                            subLine, rightBadge, footerNote, onPick }) {
    const queryInput = form.querySelector(queryId);
    const hidden = form.querySelector(hiddenId);
    const dropdown = form.querySelector(dropdownId);
    if (!queryInput || !hidden || !dropdown) return;

    let choices = [];
    let activeIndex = -1;
    let debounce = null;

    function hideDropdown() {
      dropdown.hidden = true;
      activeIndex = -1;
    }

    function render(active = 0) {
      dropdown.replaceChildren();
      choices.forEach((choice, index) => {
        const row = document.createElement("div");
        row.className = "autocomplete-row" + (index === active ? " active" : "");
        const text = document.createElement("div");
        const nameLine = document.createElement("div");
        nameLine.className = "ac-name";
        nameLine.textContent = choice.name;
        const sub = document.createElement("div");
        sub.className = "ac-sub";
        sub.textContent = subLine(choice);
        text.append(nameLine, sub);
        const right = document.createElement("div");
        right.className = "ac-right";
        const badge = rightBadge(choice);
        if (badge) {
          const span = document.createElement("span");
          span.className = badge.class;
          span.textContent = badge.label;
          right.append(span);
        }
        row.append(text, right);
        row.addEventListener("mousedown", (event) => {
          event.preventDefault();
          pick(choice);
        });
        dropdown.append(row);
      });
      const footer = document.createElement("div");
      footer.className = "autocomplete-footer";
      footer.textContent =
        choices.length + " match" + (choices.length === 1 ? "" : "es") +
        " · " + footerNote;
      dropdown.append(footer);
      dropdown.hidden = choices.length === 0;
      activeIndex = active;
    }

    function pick(choice) {
      queryInput.value = choice.name;
      hidden.value = choice[key];
      if (onPick) onPick(choice);
      hideDropdown();
    }

    queryInput.addEventListener("input", () => {
      // Editing the text invalidates the picked id until a row is
      // picked again.
      hidden.value = "";
      clearTimeout(debounce);
      const query = queryInput.value.trim();
      if (query.length < 2) {
        hideDropdown();
        return;
      }
      debounce = setTimeout(async () => {
        try {
          const response = await fetch(
            endpoint + encodeURIComponent(query),
            { headers: { "X-Requested-With": "fetch" } }
          );
          if (!response.ok) return;
          choices = (await response.json())[key === "region_id" ? "regions" : "structures"] || [];
          render();
        } catch {
          // Network hiccup: keep the previous dropdown state.
        }
      }, 150);
    });

    queryInput.addEventListener("keydown", (event) => {
      if (dropdown.hidden) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 1 : -1;
        const next = (activeIndex + delta + choices.length) % choices.length;
        render(next);
      } else if (event.key === "Enter" && activeIndex >= 0) {
        event.preventDefault();
        pick(choices[activeIndex]);
      } else if (event.key === "Escape") {
        hideDropdown();
      }
    });
  }

  // Regions: ESI's universe catalog, cached locally after the first
  // search. Seeded regions badge their hub state — adding one of those
  // is an idempotent no-op, so the badge is the honest warning.
  makeTypeAhead({
    queryId: "#region-query",
    dropdownId: "#region-autocomplete",
    hiddenId: "#region-id",
    endpoint: "/markets/regions/search?q=",
    key: "region_id",
    subLine: (region) =>
      "region " + region.region_id +
      (region.hub_system ? " · " + region.hub_system : ""),
    rightBadge: (region) => {
      if (region.hub_state === "enabled") {
        return { class: "badge owned", label: "enabled" };
      }
      if (region.hub_state === "disabled") {
        return { class: "badge plan-state", label: "disabled" };
      }
      return null;
    },
    footerNote: "regions via ESI /universe, cached like other universe data",
  });

  // Player structures: the asset sync's sightings (the structures
  // import card's source).
  makeTypeAhead({
    queryId: "#structure-query",
    dropdownId: "#structure-autocomplete",
    hiddenId: "#structure-id",
    endpoint: "/markets/structures/search?q=",
    key: "location_id",
    subLine: (structure) =>
      structure.system_name
        ? structure.system_name + " · structure sighting"
        : "structure sighting · system unknown",
    rightBadge: () => null,
    footerNote: "universe_locations sightings — restricted structures excluded",
  });
};

// --- In-place page swaps (no full refresh) -----------------------------------
// Registered once: swaps <main> from a fetched page and re-binds the
// page's behaviors. Falls back to a full navigation on any surprise.

function swapMain(url, push = true) {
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
      window.initMarketsPage();
      // An opened panel (add/edit) should land in view, like the old
      // fragment navigation did.
      const panel = document.getElementById("market-form");
      if (panel && !panel.hidden) panel.scrollIntoView({ behavior: "smooth" });
    })
    .catch(() => {
      window.location.assign(url);
    });
}

if (!window.initMarketsPageWired) {
  window.initMarketsPageWired = true;

  // Submit a form through the in-place swap machinery.
  function submitViaFetch(form) {
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Requested-With": "fetch" },
    })
      .then((response) => response.text())
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        document.querySelector("main").replaceChildren(
          ...doc.querySelector("main").childNodes);
        // Both the success redirect and a 422 error re-render land on
        // /markets.
        history.pushState({}, "", "/markets");
        window.initMarketsPage();
      })
      .catch(() => form.submit());
  }

  // Delete confirmations: the in-app dialog, not the browser popup.
  // The pending form is remembered; Confirm submits it through the
  // swap path, Cancel/Escape/backdrop just close.
  let pendingDelete = null;

  function openDeleteDialog(form) {
    const dialog = document.getElementById("delete-dialog");
    if (!dialog) {
      submitViaFetch(form);  // no dialog in the markup: proceed
      return;
    }
    pendingDelete = form;
    dialog.querySelector('[data-role="hub"]').textContent =
      form.dataset.hubName || "";
    dialog.onclose = () => { pendingDelete = null; };  // Escape/backdrop
    dialog.showModal();
  }

  document.addEventListener("click", (event) => {
    const dialog = document.getElementById("delete-dialog");
    if (!dialog || !dialog.open) return;
    if (event.target.id === "delete-confirm") {
      dialog.close();
      if (pendingDelete) submitViaFetch(pendingDelete);
      pendingDelete = null;
    } else if (event.target.id === "delete-cancel" ||
               event.target === dialog) {  // backdrop click
      dialog.close();
      pendingDelete = null;
    }
  });

  // Close the type-ahead dropdowns on outside clicks. Re-queried at
  // event time so they survive main swaps (a per-init listener would
  // pile up on every swap).
  document.addEventListener("click", (event) => {
    for (const id of ["region-autocomplete", "structure-autocomplete"]) {
      const dropdown = document.getElementById(id);
      if (dropdown && !dropdown.hidden && !dropdown.contains(event.target) &&
          !event.target.classList.contains("search-input")) {
        dropdown.hidden = true;
      }
    }
  });

  // In-main links (Add market, row Edit, Cancel) swap in place;
  // modified clicks keep their native behavior.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("main a[href^='/markets']");
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    swapMain(link.href);
  });

  // Form posts (save market, toggles, deletes) swap in place. Deletes
  // route through the confirmation dialog first.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.closest("main") || form.method.toLowerCase() !== "post") return;
    if (event.defaultPrevented) return;
    event.preventDefault();
    if (form.classList.contains("delete-form")) {
      openDeleteDialog(form);
      return;
    }
    submitViaFetch(form);
  });

  window.addEventListener("popstate", () => {
    if (document.getElementById("market-form")) {
      swapMain(window.location.href, false);
    }
  });
}

window.initMarketsPage();
