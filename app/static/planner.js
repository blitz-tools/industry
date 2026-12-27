// Planner pages (M4): the commodity-first autocomplete, the target
// stepper, participant toggles, and facility selectors all rebuild the
// URL state and swap <main> in place (the structures-page pattern) —
// the server is authoritative for every recomputation. The planner and
// plan pages share this file; each init is a no-op when its elements
// are absent, and one swapMain re-binds whichever page arrived.
// Page-scoped: base.html loads this only on /planner and /planner/plan.

window.initPlannerPage = () => {
  const searchInput = document.getElementById("target-search");
  if (!searchInput) return;

  const params = () => new URLSearchParams(window.location.search);

  // --- Autocomplete (the planner's search) --------------------------------
  const dropdown = document.getElementById("target-autocomplete");
  let choices = [];
  let capped = false;
  let activeIndex = -1;
  let debounce = null;

  function hideDropdown() {
    dropdown.hidden = true;
    activeIndex = -1;
  }

  function ownedBadge(entry) {
    if (entry.owned_originals && entry.owned_copies) {
      return `<span class="badge owned">Blueprint owned · BPO + BPC ×${entry.owned_copies}</span>`;
    }
    if (entry.owned_originals) {
      return `<span class="badge owned">Blueprint owned · BPO${entry.owned_copies ? " + BPC" : ""}</span>`;
    }
    if (entry.owned_copies) {
      return `<span class="badge owned">Blueprint owned · BPC ×${entry.owned_copies}</span>`;
    }
    return `<span class="badge missing">Blueprint not owned</span>`;
  }

  function render(active = 0) {
    dropdown.replaceChildren();
    choices.forEach((entry, index) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "autocomplete-row" + (index === active ? " active" : "");
      const icon = document.createElement("img");
      icon.src = `https://images.evetech.net/types/${entry.type_id}/icon?size=32`;
      icon.alt = entry.type_name;
      const text = document.createElement("div");
      const nameLine = document.createElement("div");
      nameLine.className = "ac-name";
      nameLine.textContent = entry.type_name;
      const subLine = document.createElement("div");
      subLine.className = "ac-sub";
      subLine.textContent =
        `${entry.group_name || "—"} · built from ${entry.blueprint_name}` +
        ` — ${entry.products_per_run}/run` +
        (entry.max_production_limit
          ? ` · max ${entry.max_production_limit} runs/job`
          : "");
      text.append(nameLine, subLine);
      const right = document.createElement("div");
      right.className = "ac-right";
      right.innerHTML = ownedBadge(entry);
      row.append(icon, text, right);
      row.addEventListener("mousedown", (event) => {
        event.preventDefault();
        pick(entry);
      });
      dropdown.append(row);
    });
    const footer = document.createElement("div");
    footer.className = "autocomplete-footer";
    // Icons come from the SDE mirror; blueprint ownership from the
    // live blueprints table.
    footer.textContent =
      choices.length + " match" + (choices.length === 1 ? "" : "es") +
      (capped ? " shown — refine the query for the rest" : "");
    dropdown.append(footer);
    dropdown.hidden = choices.length === 0;
    activeIndex = active;
  }

  function pick(entry) {
    searchInput.value = entry.type_name;
    hideDropdown();
    const next = new URLSearchParams();
    next.set("target", String(entry.type_id));
    if (searchInput.dataset.owned) next.set("owned", "1");
    // A Re-run visit keeps its fork context across a target change —
    // the re-plan is still the re-plan (the old plan is superseded on
    // save). Everything else resets: a new target is a new plan shape.
    const fork = params().get("from_plan");
    if (fork) next.set("from_plan", fork);
    swapMain("/planner?" + next.toString());
  }

  searchInput.addEventListener("input", () => {
    clearTimeout(debounce);
    const query = searchInput.value.trim();
    if (query.length < 2) {
      hideDropdown();
      return;
    }
    debounce = setTimeout(async () => {
      try {
        const owned = searchInput.dataset.owned ? "&owned=1" : "";
        const response = await fetch(
          "/planner/search?q=" + encodeURIComponent(query) + owned,
          { headers: { "X-Requested-With": "fetch" } }
        );
        if (!response.ok) return;
        const body = await response.json();
        choices = body.entries || [];
        capped = Boolean(body.capped);
        render();
      } catch {
        // Network hiccup: keep the previous dropdown state.
      }
    }, 150);
  });

  searchInput.addEventListener("keydown", (event) => {
    if (dropdown.hidden) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      render((activeIndex + delta + choices.length) % choices.length);
    } else if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      pick(choices[activeIndex]);
    } else if (event.key === "Escape") {
      hideDropdown();
    }
  });

  // --- Match From Inventory -------------------------------------------------
  const ownedToggle = document.getElementById("owned-toggle");
  ownedToggle?.addEventListener("click", () => {
    const next = params();
    if (next.get("owned")) next.delete("owned");
    else next.set("owned", "1");
    const query = next.toString();
    swapMain("/planner" + (query ? "?" + query : ""));
  });

  // --- Target count stepper ---------------------------------------------------
  document.querySelectorAll("#qty-stepper button").forEach((button) => {
    button.addEventListener("click", () => {
      const current = Number(document.getElementById("qty-stepper").dataset.qty);
      const next_qty = Math.max(1, current + Number(button.dataset.delta));
      if (next_qty === current) return;
      const next = params();
      next.set("qty", String(next_qty));
      swapMain("/planner?" + next.toString());
    });
  });

  // Direct count entry: type a number into the stepper value and press
  // Enter (or leave the field). Anything that isn't a number resets to
  // the current count — the server stays authoritative and clamps to ≥1.
  // A typed count commits QUIETLY — the URL and the Calculate link pick
  // it up without a re-resolve — because navigating on blur races a
  // Calculate click fired on the same blur (two swaps, and the stale
  // Calculate href could win, silently dropping the typed count). The
  // +/− buttons keep their live re-resolve.
  const qtyInput = document.querySelector("#qty-stepper .stepper-value");
  const resetQtyInput = () => {
    qtyInput.value = Number(
      document.getElementById("qty-stepper").dataset.qty
    ).toLocaleString("en-US");
  };
  qtyInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      qtyInput.blur();
    }
  });
  qtyInput?.addEventListener("change", () => {
    const raw = qtyInput.value.replace(/,/g, "").trim();
    if (!/^\d+$/.test(raw)) {
      resetQtyInput();
      return;
    }
    const next_qty = Math.max(1, parseInt(raw, 10));
    const stepper = document.getElementById("qty-stepper");
    if (next_qty === Number(stepper.dataset.qty)) {
      resetQtyInput();
      return;
    }
    stepper.dataset.qty = String(next_qty);
    const next = params();
    next.set("qty", String(next_qty));
    const query = next.toString();
    history.replaceState(
      {}, "", "/planner" + (query ? "?" + query : "")
    );
    const calculate = document.getElementById("calculate-link");
    if (calculate) {
      const url = new URL(calculate.href);
      url.searchParams.set("qty", String(next_qty));
      calculate.href = url.toString();
    }
  });

  // --- Participant toggles ------------------------------------------------------
  // The effective pool: an explicit `p` list, or the main's corp members
  // (the default). Toggling always serializes the resulting explicit
  // list — the server stays authoritative over who the default is.
  const participantsTable = document.getElementById("participants-table");
  const corpMembers = (participantsTable?.dataset.corpMembers || "")
    .split(",")
    .filter(Boolean)
    .map(Number);
  document.querySelectorAll(".participant-toggle").forEach((button) => {
    button.addEventListener("click", () => {
      const characterId = Number(button.dataset.character);
      const current = params();
      let pool = current.has("p")
        ? current.getAll("p").map(Number)
        : corpMembers.slice();
      pool = pool.includes(characterId)
        ? pool.filter((id) => id !== characterId)
        : [...pool, characterId];
      const next = params();
      next.delete("p");
      pool.forEach((id) => next.append("p", String(id)));
      const query = next.toString();
      swapMain("/planner" + (query ? "?" + query : ""));
    });
  });

  // --- Facility selectors (chip-model dropdowns) -------------------------------
  // Bound at the document level (the shared wired-once section below)
  // so both pages carry them: the planner's activity selectors and the
  // calculated page's Market panel picker share the mechanics.
};

window.initPlanPage = () => {
  // The plan page's remaining controls are plain links the shared swap
  // handler intercepts, except the Material sources multi-select — the
  // one control both pages carry, so it binds here (initPlanPage runs
  // on both; initPlannerPage early-returns wherever the search box is
  // absent). Selections apply THEMSELVES (owner direction 2026-12-09 —
  // no Apply button): every change builds the next URL and swaps, the
  // swap keeps the viewport, and the rebuilt panel re-opens so the
  // list never collapses under a mid-selection cursor.
  // Saving is an intentional departure: clear the unsaved-plan flag on
  // submit so the export POST navigates without the guard.
  document.querySelector("main .export-form")?.addEventListener(
    "submit", () => { unsavedPlanUrl = null; }
  );

  // Mark-complete confirmation (owner direction 2026-12-15 — the
  // manual close-out for work the pool observation missed): the ✓
  // glyph opens the on-page dialog; Confirm submits the form through
  // its form= attribute — a native POST navigation, per the
  // /plans/{id}/{action} pin (action POSTs never swap in place).
  // Cancel/Escape/backdrop just close. (The abandon dialog's wiring
  // went with its header button — abandon lives in the plans list's
  // bulk bar now.)
  const completeOpen = document.getElementById("complete-open");
  const completeDialog = document.getElementById("complete-dialog");
  if (completeOpen && completeDialog) {
    completeOpen.addEventListener("click", () => completeDialog.showModal());
    completeDialog.addEventListener("click", (event) => {
      if (event.target.id === "complete-cancel" || event.target === completeDialog) {
        completeDialog.close();
      }
    });
  }

  // #518: the finish dialog — the complete pattern's sales-state twin
  // (the ✓ glyph opens it, Confirm submits the form natively,
  // Cancel/Escape/backdrop close).
  const finishOpen = document.getElementById("finish-open");
  const finishDialog = document.getElementById("finish-dialog");
  if (finishOpen && finishDialog) {
    finishOpen.addEventListener("click", () => finishDialog.showModal());
    finishDialog.addEventListener("click", (event) => {
      if (event.target.id === "finish-cancel" || event.target === finishDialog) {
        finishDialog.close();
      }
    });
  }

  // Export dialogs (↗ the acquisition list, ⚒ the ore bill, ⚗ the
  // invention inputs): each shopping list in an on-page dialog — a
  // large fixed-width text box to copy from. The ↗ link stays the
  // no-script fallback (it downloads the .txt); the ⚒ and ⚗ buttons
  // NEVER generate a file — the overlay's copy/paste contents is the
  // whole export (owner direction 2026-12-09). All lists ride the
  // page render (the same rows the tables show), so a dialog opens
  // instantly and never disagrees with its table (#188's ore export
  // joined the multibuy handler — one block, shared configs).
  const EXPORT_DIALOGS = [
    ["export-plan", "multibuy-dialog", "multibuy-text", "multibuy-copy", "multibuy-close"],
    ["export-ore", "ore-multibuy-dialog", "ore-multibuy-text", "ore-multibuy-copy", "ore-multibuy-close"],
    ["export-invention", "inv-multibuy-dialog", "inv-multibuy-text", "inv-multibuy-copy", "inv-multibuy-close"],
  ];
  for (const [linkId, dialogId, textId, copyId, closeId] of EXPORT_DIALOGS) {
    const exportLink = document.getElementById(linkId);
    const exportDialog = document.getElementById(dialogId);
    if (!exportLink || !exportDialog) continue;
    const textBox = document.getElementById(textId);
    const copyButton = document.getElementById(copyId);
    exportLink.addEventListener("click", (event) => {
      event.preventDefault();
      exportDialog.showModal();
    });
    copyButton.addEventListener("click", () => {
      textBox.select();
      const done = () => {
        copyButton.textContent = "Copied";
        setTimeout(() => { copyButton.textContent = "Copy"; }, 1500);
      };
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(textBox.value).then(done, () => {
          document.execCommand("copy");  // selection fallback
          done();
        });
      } else {
        document.execCommand("copy");  // selection fallback
        done();
      }
    });
    exportDialog.addEventListener("click", (event) => {
      if (event.target.id === closeId || event.target === exportDialog) {
        exportDialog.close();
      }
    });
  }
  const select = document.getElementById("material-source-select");
  if (select && !select.dataset.liveWired) {
    // The wiring mark: a panel preserved through a swap (swapMain's
    // panelKeepAlive) keeps its listeners and open state — re-wiring
    // would double every handler. Fresh panels (a full render, a
    // non-panel swap) carry no mark.
    select.dataset.liveWired = "1";
    const button = select.querySelector(".drop-chip");
    const panel = select.querySelector(".drop-panel");
    const noneBox = select.querySelector("#src-none-box");
    // Claimed containers (issue #212) render disabled and unchecked;
    // the none-box logic skips them entirely.
    const selectable = () =>
      [...select.querySelectorAll(".src-option:not([disabled])")];

    // "Measure nothing" (issue #225's default) is checked exactly when
    // no source is selected — re-synced after every change, so manual
    // and default paths land on the same state.
    const syncNoneBox = () => {
      noneBox.checked = selectable().every((box) => !box.checked);
    };

    // The chip's summary mirrors the template's server-side shape —
    // the only live-changing text while the panel is open.
    const syncChipLabel = () => {
      const srcCount = selectable().filter((box) => box.checked).length;
      const bufCount = [...select.querySelectorAll(".buf-option")]
        .filter((box) => box.checked).length;
      button.textContent =
        `Material sources: ${srcCount ? srcCount + " selected" : "none selected"}` +
        (bufCount ? ` · ${bufCount} buffered` : "") + " ▾";
    };

    // The ticked selection as param entries — issue #225's counted
    // refs (`src`), #413's staged refs (`buf`), #212/#244's home
    // claims (`home`) — one builder for every consumer of the live
    // state: the page URL (buildSourceUrl) and the page's
    // state-carrying references (syncStateTargets).
    const tickedEntries = () => {
      const entries = [];
      // No checked refs = no src param: absent and empty both measure
      // nothing under issue #225's default.
      [...select.querySelectorAll(".src-option")]
        .filter((box) => box.checked)
        .forEach((box) => entries.push(["src", box.value]));
      // #413's buffers ride the same state: the staged refs serialize
      // as `buf` params — hints, never counts. Absent = no buffer.
      [...select.querySelectorAll(".buf-option")]
        .filter((box) => box.checked)
        .forEach((box) => entries.push(["buf", box.value]));
      // The per-kind home radios ride the same state (issues
      // #212/#244): each facility kind's group (home-<kind>) claims
      // one container (the radio's container ref) or none (the empty
      // clearer). The entries rebuild from the groups present — a kind
      // with no pinned facility renders no group, so its stale claim
      // drops — and the server stays authoritative over whatever
      // lands.
      [...select.querySelectorAll(".home-radio")]
        .filter((radio) => radio.checked && radio.value)
        .forEach((radio) => {
          entries.push(["home", `${radio.name.slice(5)}:${radio.value}`]);
        });
      return entries;
    };

    // The URL the selections describe — the instant history touch and
    // the deferred apply's fetch target.
    const buildSourceUrl = () => {
      const next = new URLSearchParams(window.location.search);
      ["src", "buf", "home"].forEach((key) => next.delete(key));
      tickedEntries().forEach(([key, value]) => next.append(key, value));
      const query = next.toString();
      return window.location.pathname + (query ? "?" + query : "");
    };

    // The page's state-carrying references must never go stale while
    // ticks stay local (the owner's find, 2026-12-24): the entry
    // page's Calculate link and the calculated page's export form
    // both embed the source selection — the href's query, the form's
    // hidden fields — and a click racing the close-apply swap uses
    // them AS-IS. The sequence guard makes the racing click's fetch
    // the newer swap, so the STALE reference won: ticks + Calculate
    // landed on a calculated page that measured nothing (and the
    // stale calculate URL clobbered the ticked one the address bar
    // held). Patch both per tick — the typed-count precedent (qty
    // patches the Calculate href in place for exactly this race
    // class); the param shape is tickedEntries', byte-identical to
    // what the close-apply swap will fetch.
    const syncStateTargets = () => {
      const entries = tickedEntries();
      const calculate = document.getElementById("calculate-link");
      if (calculate) {
        const url = new URL(calculate.href);
        ["src", "buf", "home"].forEach((key) => url.searchParams.delete(key));
        entries.forEach(([key, value]) => url.searchParams.append(key, value));
        calculate.href = url.toString();
      }
      const form = document.querySelector("main .export-form");
      if (form) {
        form.querySelectorAll('input[type="hidden"]').forEach((input) => {
          if (
            input.name === "src" ||
            input.name === "buf" ||
            input.name === "home"
          ) {
            input.remove();
          }
        });
        entries.forEach(([key, value]) => {
          const input = document.createElement("input");
          input.type = "hidden";
          input.name = key;
          input.value = value;
          form.appendChild(input);
        });
      }
    };

    // Ticks are LOCAL and instant (owner direction 2026-12-23, the
    // second pass): the centered 90vh panel covers the page, so
    // swapping the hidden page per burst was pure disruption — the
    // scroll restore fought the reader who moved on, and the rewrite
    // landed under them mid-read. NOTHING fetches while the panel is
    // open. The URL (the state, unchanged server-side) replaceStates
    // per tick so history and the unsaved-plan guard stay current,
    // the state-carrying references patch with it, and the chip's
    // count is the live feedback.
    let dirty = false;
    const markDirty = () => {
      dirty = true;
      history.replaceState({}, "", buildSourceUrl());
      syncStateTargets();
      refreshUnsavedPlan();
      syncChipLabel();
    };

    // Closing the list IS the apply (owner direction 2026-12-23): one
    // swap at a moment the reader chose — the chip toggle, an outside
    // click, or Escape. The history entry already carries the ticked
    // URL (markDirty's replaceState), so the swap re-reads it without
    // pushing a duplicate entry; the panel-preserve mode keeps a
    // reopened panel's in-flight ticks safe when this swap lands.
    const applySelection = () => {
      if (!dirty) return;
      dirty = false;
      button.classList.add("busy");
      const done = () => button.classList.remove("busy");
      swapMain(buildSourceUrl(), false, true, true).then(done, done);
    };
    window.msPanelClosed = applySelection;

    button.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      if (panel.hidden) window.msPanelClosed();
    });
    // "Measure nothing" clears every selectable source (claimed
    // containers stay untouched); unchecking it does nothing by
    // itself until sources are picked individually. Buffered rows
    // survive the clear — staging is orthogonal to counting (#413).
    noneBox?.addEventListener("change", () => {
      if (noneBox.checked) {
        selectable().forEach((box) => (box.checked = false));
      }
      syncNoneBox();
      markDirty();
    });
    select.querySelectorAll(".src-option").forEach((box) => {
      box.addEventListener("change", () => {
        // #413's exclusivity: counting a ref unstages it — a location
        // is a counted source or a buffer, never both. The server
        // enforces the same rule (the buffer wins); the UI keeps the
        // ticks honest.
        if (box.checked) {
          const row = box.closest(".ms-option");
          const buf = row?.querySelector(".buf-option");
          if (buf) buf.checked = false;
        }
        syncNoneBox();
        markDirty();
      });
    });
    select.querySelectorAll(".buf-option").forEach((box) => {
      box.addEventListener("change", () => {
        // Staging a ref uncounts it — the same exclusivity, the other
        // direction.
        if (box.checked) {
          const row = box.closest(".ms-option");
          const src = row?.querySelector(".src-option");
          if (src) src.checked = false;
        }
        syncNoneBox();
        markDirty();
      });
    });
    select.querySelectorAll(".home-radio").forEach((radio) => {
      radio.addEventListener("change", markDirty);
    });
  }
  // The Ore panel's family table (the 2026-12-09 review call:
  // informational rows, not chips): the Refine checkbox applies
  // itself — the excluded-family set (`orexf`) rebuilds from every
  // checkbox's live state, so rapid toggles coalesce into one
  // re-solve (the 300ms trailing debounce) instead of one full
  // detail-page refetch per click. OUTSIDE the
  // sources-selector block: that block runs only where
  // #material-source-select exists (the planner pages), but the Ore
  // tab lives on the plan DETAIL page — the first wiring sat inside
  // the branch and the checkboxes were inert there (the owner's
  // review catch, 2026-12-09).
  if (document.querySelector("input.fam-option")) {
    let famTimer = null;
    const applyFamilies = () => {
      const next = new URLSearchParams(window.location.search);
      next.delete("orexf");
      const excluded = [...document.querySelectorAll("input.fam-option")]
        .filter((box) => !box.checked)
        .map((box) => box.dataset.id)
        .filter((id) => id !== "None");  // the unmapped family has no id
      if (excluded.length) next.set("orexf", excluded.join(","));
      const query = next.toString();
      swapMain(window.location.pathname + (query ? "?" + query : ""), true, true);
    };
    document.querySelectorAll("input.fam-option").forEach((box) => {
      box.addEventListener("change", () => {
        window.clearTimeout(famTimer);
        famTimer = window.setTimeout(applyFamilies, 300);
      });
    });
  }
};

// --- Unsaved-plan guard (M6) ---------------------------------------------------
// The calculated chain is URL state until Render plan snapshots it, so
// leaving /planner/plan without saving loses the work-in-progress.
// Departures covered: in-main link swaps (back to planner), back/forward,
// and sidebar navigation — all through the on-page dialog (the
// structures delete-dialog pattern; no browser popups). Tab close,
// refresh, and the address bar stay ungoverned: the calculation is URL
// state, so history or reopen-tab restores it. Same-page control
// rebuilds (the source selector, the acquisition toggle) never prompt,
// and the save form clears the flag on submit so the export POST
// navigates freely.

let unsavedPlanUrl = null;
let pendingLeave = null;
let pendingStay = null;

function refreshUnsavedPlan() {
  unsavedPlanUrl = document.querySelector("main .export-form")
    ? window.location.href
    : null;
}

function guardUnsavedPlanLeave(destination, onLeave, onStay) {
  if (unsavedPlanUrl === null) {
    onLeave();
    return;
  }
  const target = new URL(destination, window.location.origin);
  if (target.pathname === new URL(unsavedPlanUrl).pathname) {
    onLeave();
    return;
  }
  const dialog = document.getElementById("unsaved-plan-dialog");
  if (!dialog) {
    onLeave();  // no dialog in the markup: proceed
    return;
  }
  pendingLeave = onLeave;
  pendingStay = onStay;
  dialog.onclose = () => {  // any close without Leave = stay
    if (pendingStay) pendingStay();
    pendingLeave = pendingStay = null;
  };
  dialog.showModal();
}

window.initPlansPage = () => {
  // Plans list: bulk management (the workflow view, #538's follow-on —
  // Approve / Activate / Unapprove / Deactivate / Complete / Finish /
  // Abandon / Archive / Delete over the checkbox selection). The
  // bar offers ONLY the transitions the selection can actually take
  // (the Jira-style panel): each row's checkbox carries its plan's
  // status, each chip its source statuses from BULK_ACTION_SOURCES,
  // and every selection change re-syncs — the inapplicable chips
  // carry [hidden], nothing selected leaves the hint alone. The
  // server validates against the same map, so the hiding is the view
  // and the map is the contract; with scripting off every chip
  // submits and the applicable-subset rule holds server-side.
  // Abandon,
  // Complete, Finish, and Delete confirm through on-page dialogs
  // (the structures pattern); their bar buttons are real submits
  // carrying data-confirm, so the no-script path still works — and
  // the dialog confirms submit the same form WITHOUT data-confirm,
  // which is how the interception lets them through (no loop). The
  // reversible transitions never confirm.
  const form = document.getElementById("plans-bulk-form");
  if (!form) return;
  const dialogs = {
    abandon: document.getElementById("bulk-abandon-dialog"),
    complete: document.getElementById("bulk-complete-dialog"),
    finish: document.getElementById("bulk-finish-dialog"),
    delete: document.getElementById("bulk-delete-dialog"),
  };

  // The workflow sync: a chip is hidden unless some selected plan sits
  // in one of its source statuses — the Jira-style panel, only the
  // transitions the selection can actually take are offered (nothing
  // selected: the bar reads its hint alone). The [hidden] attribute
  // carries the state; the bulk-bar CSS enforces it (the global button
  // rule outranks the UA stylesheet's hidden handling, so the CSS must
  // say display: none itself). The server validates against the same
  // map regardless — the applicable-subset rule holds with scripting
  // off, every chip submitting.
  const chips = () =>
    Array.from(form.querySelectorAll('button[name="action"]'));
  const selectedStatuses = () =>
    new Set(
      Array.from(form.querySelectorAll('input[name="plan_id"]:checked')).map(
        (box) => box.dataset.status
      )
    );
  const syncChips = () => {
    const statuses = selectedStatuses();
    chips().forEach((chip) => {
      const sources = (chip.dataset.sources || "").split(/\s+/).filter(Boolean);
      chip.hidden = !sources.some((status) => statuses.has(status));
    });
  };

  // Header checkbox: selects/deselects every row of ITS OWN table (the
  // #387 slice-5 archived panel renders a second table in the same
  // form — its rows select individually, so a select-all never flips
  // boxes the viewer may not see), and reflects the rows back (checked
  // when all are, indeterminate on a partial selection).
  const selectAll = document.getElementById("bulk-select-all");
  if (selectAll) {
    const rowBoxes = () =>
      selectAll
        .closest("table")
        .querySelectorAll('input[name="plan_id"]');
    const syncSelectAll = () => {
      const boxes = Array.from(rowBoxes());
      selectAll.checked = boxes.length > 0 && boxes.every((box) => box.checked);
      selectAll.indeterminate =
        boxes.some((box) => box.checked) && !selectAll.checked;
    };
    selectAll.addEventListener("change", () => {
      rowBoxes().forEach((box) => { box.checked = selectAll.checked; });
      syncSelectAll();
      syncChips();
    });
    form.addEventListener("change", (event) => {
      if (event.target.name === "plan_id") {
        syncSelectAll();
        syncChips();
      }
    });
    syncSelectAll();
  }
  syncChips();
  form.addEventListener("submit", (event) => {
    const kind = event.submitter?.dataset?.confirm;
    if (!kind || !dialogs[kind]) return;
    event.preventDefault();
    dialogs[kind].showModal();
  });
  Object.values(dialogs).forEach((dialog) => {
    if (!dialog) return;
    dialog.addEventListener("click", (event) => {
      if (event.target.closest("[data-cancel]") || event.target === dialog) {
        dialog.close();
      }
    });
  });
};

// --- In-place page swaps (no full refreshes) ----------------------------------

// A swapped-in page carries its own page_scripts (plan.html loads
// plan-sections.js; the planner entry that swapped into it doesn't),
// and a <main> swap never executes them — the arriving page's script
// tags sit outside main. Reconcile: every script the arriving document
// carries that this one lacks gets injected, so a swapped arrival
// behaves exactly as a full load of it (the Collapse-all chip and the
// remembered section states live in plan-sections.js; without this,
// arriving via Calculate left both dead — the owner's 2026-12-07
// report). Compared by pathname, not the full ?v= URL, so a cache-
// buster bump between renders never double-loads a file.
const ensurePageScripts = (doc) => {
  const present = new Set(
    Array.from(document.querySelectorAll("script[src]")).map((node) =>
      new URL(node.getAttribute("src"), window.location.origin).pathname
    )
  );
  const loads = [];
  doc.querySelectorAll("script[src]").forEach((node) => {
    const src = node.getAttribute("src");
    const path = new URL(src, window.location.origin).pathname;
    if (present.has(path)) return;
    present.add(path);
    loads.push(
      new Promise((resolve) => {
        const script = document.createElement("script");
        script.src = src;
        script.onload = resolve;
        script.onerror = resolve;  // a failed asset never blocks the swap
        document.body.appendChild(script);
      })
    );
  });
  return Promise.all(loads);
};

// --- The rendering standard (owner direction 2026-12-24, extending
// 2026-12-14) -----------------------------------------------------------
// A swap fetch can land in a slow window (tick contention, cold
// caches) with no signal the click landed. The shared helpers in
// app.js (loaded on every page) name the wait — "Rendering…" plus the
// live elapsed count — and LOCK the inputs for the duration (<main>
// goes inert: a second click can never fire a racing fetch), with the
// sequence guard below superseding stale responses so only the newest
// swap owns the page and the teardown. A failed fetch falls back to
// full navigation and the overlay rides through it. One overlay per
// page: a second wait reuses the visible element's start.

// Any in-flight swap is superseded by a newer one (the sequence
// guard): the ms panel's live applies can overlap — a burst paused
// mid-selection fires one fetch, the next burst another — and the
// older response must never land over the newer page state.
let swapSeq = 0;

function swapMain(url, push = true, keepScroll = true, panelKeepAlive = false) {
  const scrollY = window.scrollY;
  // An in-place swap that keeps the viewport must also keep the phase
  // tree's expanded rows (the sourcing swap's rule): fresh markup
  // re-renders them at the default open state, the page shrinks above
  // the viewport, and the content moves under the restored pixel
  // offset — the reader's screen moves even though the scroll number
  // does not. Cross-page swaps land at the top with the default rows.
  const openRows = keepScroll
    ? Array.from(document.querySelectorAll("details.phase-row")).map(
        (row) => row.open
      )
    : [];
  // The Material sources panel rides its own swap as a live island
  // (owner direction 2026-12-23): the render overlay stays OFF for
  // these swaps — the panel must stay clickable while the recompute
  // runs behind it, and the drop-chip's busy state is the wait's
  // signal instead. The live panel node grafts into the incoming
  // content below, so every tick made in flight survives the swap.
  // The live panel exception (owner direction 2026-12-23) keeps the
  // standard OFF this path: the panel must stay clickable while the
  // recompute runs behind it, and the drop-chip's busy state is the
  // wait's signal instead.
  if (!panelKeepAlive) window.beginRender();
  const mySeq = ++swapSeq;
  return fetch(url, { headers: { "X-Requested-With": "fetch" } })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.text();
    })
    .then(async (html) => {
      if (mySeq !== swapSeq) {
        // A newer swap owns the page — this response is stale, and
        // with it the overlay and the lock: never torn down here.
        return;
      }
      const doc = new DOMParser().parseFromString(html, "text/html");
      const current = document.querySelector("main");
      const next = doc.querySelector("main");
      if (!current || !next) throw new Error("unexpected page shape");
      if (panelKeepAlive) {
        const liveSelect = document.getElementById("material-source-select");
        const incomingSelect = next.querySelector("#material-source-select");
        if (liveSelect && incomingSelect) incomingSelect.replaceWith(liveSelect);
      }
      current.replaceChildren(...next.childNodes);
      if (push) history.pushState({}, "", url);
      refreshUnsavedPlan();
      window.initPlannerPage();
      window.initPlanPage();
      window.initPlansPage();
      if (keepScroll) {
        document.querySelectorAll("details.phase-row").forEach((row, i) => {
          if (i < openRows.length) row.open = openRows[i];
        });
      }
      // The arriving page's own scripts load before the section states
      // apply — plan-sections.js defines the apply function itself.
      await ensurePageScripts(doc);
      // The collapsible sections restore over the server defaults
      // (the remembered per-browser state), and the bulk chips sync
      // AFTER the phase rows land at their restored state — a chip
      // labeled against the server defaults would read stale.
      window.applyPlanSectionStates?.();
      // Interactions keep the viewport where it was (the owner's
      // standing call: a control deep in the page must never bounce the
      // reader to the top); only cross-page navigations (Calculate,
      // back to planner) land at the top of the arriving page.
      // Panel-preserve swaps never touch the viewport at all (owner
      // direction 2026-12-23, the second pass): restoring the
      // apply-time position fought readers who moved on during the
      // fetch — the swap lands wherever they are now.
      if (!keepScroll) window.scrollTo({ top: 0 });
      else if (!panelKeepAlive) window.scrollTo({ top: scrollY });
      if (!panelKeepAlive) window.endRender();
    })
    .catch(() => {
      if (mySeq === swapSeq) window.location.assign(url);
    });
}

if (!window.initPlannerPageWired) {
  window.initPlannerPageWired = true;

  // Close the autocomplete and any open dropdown panel on outside
  // clicks. Re-queried at event time so it survives main swaps.
  document.addEventListener("click", (event) => {
    const dropdown = document.getElementById("target-autocomplete");
    const searchInput = document.getElementById("target-search");
    if (dropdown && !dropdown.hidden && !dropdown.contains(event.target) &&
        event.target !== searchInput) {
      dropdown.hidden = true;
    }
    let closedSourcePanel = false;
    document.querySelectorAll(".drop-panel").forEach((panel) => {
      if (!panel.hidden && !panel.parentElement.contains(event.target)) {
        panel.hidden = true;
        if (panel.parentElement.id === "material-source-select") {
          closedSourcePanel = true;
        }
      }
    });
    // The Material sources panel's deferred apply (owner direction
    // 2026-12-23): closing the list IS the apply — one swap, at a
    // moment the reader chose.
    if (closedSourcePanel) window.msPanelClosed?.();
  });

  // Escape closes the Material sources panel too — same deferred
  // apply. Re-queried at event time so it survives main swaps.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const select = document.getElementById("material-source-select");
    const panel = select?.querySelector(".drop-panel");
    if (panel && !panel.hidden) {
      panel.hidden = true;
      window.msPanelClosed?.();
    }
  });

  // Facility/market selectors (chip-model dropdowns), delegated at the
  // document level so both pages carry them — the planner's activity
  // selectors and the calculated page's Market panel picker share the
  // mechanics. Same semantics as the selects they replaced: picking
  // the registry default drops the URL param (absence-means-default
  // keeps links honest); anything else serializes the override.
  // Selection applies immediately — one option per activity — and the
  // swap targets the CURRENT page, so the picker works wherever it
  // renders.
  document.addEventListener("click", (event) => {
    const drop = event.target.closest(".facility-drop");
    if (!drop) return;
    const trigger = drop.querySelector(".drop-chip");
    const panel = drop.querySelector(".drop-panel");
    if (event.target === trigger || trigger.contains(event.target)) {
      panel.hidden = !panel.hidden;
      return;
    }
    const option = event.target.closest(".drop-option");
    if (!option || !drop.contains(option) || !panel || panel.hidden) return;
    // #503: a drop carrying data-post-url PINS to the plan — a POST
    // carrying the picked value plus the page's current view state
    // (the ore context fields, the cost basis, the tab), never a URL
    // swap. Plan-of-record semantics: the redirect lands back at the
    // pin, and the Overview composes the same fact. Re-clicking the
    // pinned value re-pins — the write-through affordance.
    if (drop.dataset.postUrl) {
      const form = document.createElement("form");
      form.method = "post";
      form.action = drop.dataset.postUrl;
      const params = new URLSearchParams(window.location.search);
      const fields = [["mode", option.dataset.id]];
      const carried = [
        "orep", "oref", "orei", "ores", "orexf", "orex",
        "basis", "pct", "tab",
      ];
      for (const key of carried) {
        const value = params.get(key);
        if (value !== null) fields.push([key, value]);
      }
      fields.forEach(([name, value]) => {
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        form.appendChild(input);
      });
      document.body.appendChild(form);
      form.submit();
      return;
    }
    const next = new URLSearchParams(window.location.search);
    const activity = drop.dataset.activity;
    if (option.dataset.id === drop.dataset.defaultId) {
      next.delete(activity);
    } else {
      next.set(activity, option.dataset.id);
    }
    const query = next.toString();
    swapMain(window.location.pathname + (query ? "?" + query : ""), true, true);
  });

  // The cost-basis control's percentage applies (the Market panel,
  // both plan pages): each input row serializes its mode with its
  // value — basis=custom&pct=N for the ask-walk percentage,
  // basis=bid&pct=N for the buy-order margin. The plain options alone
  // land at the server's defaults (90 / 5).
  document.addEventListener("click", (event) => {
    const apply = event.target.closest(".basis-apply");
    if (!apply) return;
    const drop = apply.closest(".drop-select");
    const input = drop
      ? drop.querySelector(apply.dataset.input || ".basis-pct")
      : null;
    const next = new URLSearchParams(window.location.search);
    next.set("basis", apply.dataset.basis || "custom");
    const value = parseFloat(input ? input.value : NaN);
    if (!Number.isNaN(value) && value > 0 && value <= 100) {
      next.set("pct", String(value));
    }
    const query = next.toString();
    swapMain(window.location.pathname + (query ? "?" + query : ""), true, true);
  });

  // In-main planner and plans links (Calculate, back to planner, plan
  // detail, list) swap in place; modified clicks keep their native
  // behavior. Cross-page links land at the top of the arriving page;
  // same-page links (the acquisition table's view toggle) and anything
  // carrying data-keep-scroll keep the viewport where it was.
  document.addEventListener("click", (event) => {
    const link = event.target.closest(
      "main a[href^='/planner'], main a[href^='/plans'], main a[data-panel]"
    );
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    // Plan action links (/plans/{id}/copy, /rerun — later /multibuy)
    // are one-shot redirects and must NOT swap in place: the swap
    // pushStates the action URL, whose empty query strip wipes the
    // planner state on the next control click (the target stepper
    // rebuilt /planner?qty=11 with no target — the whole selection
    // cleared). Let the browser follow the redirect natively so the
    // address bar lands on the real URL.
    const path = new URL(link.href).pathname;
    if (/^\/plans\/\d+\/[a-z]+$/.test(path)) return;
    // Plan-detail tab links: every panel is server-rendered on the
    // SAME page (the hidden attribute owns visibility), so switching
    // is a pure client-side toggle — no refetch of the whole detail
    // route (the 2026-12-11 slowness find: each switch re-ran dozens
    // of queries and rebuilt <main>), and the in-tab view state (ore
    // context, cost basis, the invention-inputs selection) stays
    // exactly as left (the same day's reset find — the pre-rendered
    // tab hrefs never carried the live view params, so every fetch
    // landed at defaults). replaceState keeps the CURRENT query,
    // changing only the tab param: the URL stays shareable, reload
    // lands on the tab, and back/forward never steps through tab
    // flips. The href stays the no-script fallback; modified clicks
    // keep their native behavior above. In-copy cross-reference links
    // (the invention cards' "Invention tab" links) carry data-panel
    // and join the same toggle — before, they full-navigated to a
    // bare ?tab= URL and dropped every other live query param.
    if (link.dataset.panel) {
      event.preventDefault();
      const panel = document.getElementById(link.dataset.panel || "");
      const nextTab = new URL(link.href).searchParams.get("tab");
      if (panel) {
        document.querySelectorAll(".plan-tab-panel").forEach((node) => {
          node.hidden = true;
        });
        panel.hidden = false;
        document.querySelectorAll(".plan-tab").forEach((node) => {
          node.classList.toggle("selected", node === link);
        });
        const next = new URLSearchParams(window.location.search);
        if (nextTab) {
          next.set("tab", nextTab);
        } else {
          next.delete("tab");  // the first tab serializes to nothing
        }
        const query = next.toString();
        history.replaceState(
          null, "", window.location.pathname + (query ? "?" + query : "")
        );
      }
      return;
    }
    event.preventDefault();
    // Leaving an unsaved calculation prompts first (Stay keeps this
    // page — the default was already prevented).
    guardUnsavedPlanLeave(link.href, () => {
      const samePage =
        new URL(link.href).pathname === window.location.pathname;
      swapMain(
        link.href, true,
        link.hasAttribute("data-keep-scroll") || samePage
      );
    }, null);
  });

  // Purchase⇄Build markings (chips and phase-bulk) POST to
  // /plans/{id}/sourcing. Scripting off: the native POST 303s back to
  // the detail (landing at #phase-row-{phase} — every phase row is
  // open by default). Scripting
  // on: the POST swaps the page in place instead — the viewport never
  // moves (the no-JS anchor would snap it), and the phase tree's
  // expanded/collapsed rows are restored over the fresh markup so
  // flipping a chip deep in the tree doesn't collapse context. The
  // history entry is the FINAL detail URL from the redirect, never the
  // action URL (the /plans/{id}/{action} pin), with the no-JS landing
  // anchor stripped — scripting already restored the state — but the
  // redirect's QUERY survives: the cost basis rides the marking
  // actions' redirects, so the panel the viewer acted from is the
  // panel they land on.
  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[action$='/sourcing']");
    if (!form) return;
    event.preventDefault();
    const scrollY = window.scrollY;
    const openRows = Array.from(
      document.querySelectorAll("details.phase-row")
    ).filter((row) => row.open).map((row) => row.id);
    window.beginRender();
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Requested-With": "fetch" },
    })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        // The fetch path renders the detail directly (no 303 to
        // follow) and names the final URL in a header.
        return response.text().then(
          (html) => ({ url: response.headers.get("X-Final-Url") || response.url, html })
        );
      })
      .then(async ({ url, html }) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        const current = document.querySelector("main");
        const next = doc.querySelector("main");
        if (!current || !next) throw new Error("unexpected page shape");
        current.replaceChildren(...next.childNodes);
        const clean = new URL(url, window.location.origin);
        clean.hash = "";
        history.pushState({}, "", clean.pathname + clean.search);
        refreshUnsavedPlan();
        window.initPlannerPage();
        window.initPlanPage();
        window.initPlansPage();
        document.querySelectorAll("details.phase-row").forEach((row) => {
          row.open = openRows.includes(row.id);
        });
        // The arriving page's scripts reconcile here too (the detail
        // reached via a list swap may never have loaded them).
        await ensurePageScripts(doc);
        // The collapsible sections ride the marking swap too — an
        // action inside an open panel (Apply buy verdicts) must never
        // collapse the panel it acted from — and the bulk chips sync
        // after the phase rows land at their restored state.
        window.applyPlanSectionStates?.();
        window.scrollTo({ top: scrollY });
        window.endRender();
      })
      .catch(() => {
        form.submit();  // native fallback: the full-navigation POST
      });
  });

  window.addEventListener("popstate", () => {
    const run = () => {
      if (document.getElementById("target-search") ||
          document.querySelector(
            "main a[href^='/planner'], main a[href^='/plans']"
          )) {
        swapMain(window.location.href, false);
      }
    };
    // Back/forward off an unsaved plan page prompts; staying restores
    // the plan URL on top of the history (the DOM never left).
    guardUnsavedPlanLeave(
      window.location.href,
      run,
      () => history.pushState({}, "", unsavedPlanUrl)
    );
  });

  // Sidebar navigation is a departure too, but it leaves the page
  // entirely (no swap): while a plan is unsaved, route it through the
  // same on-page dialog — Leave navigates for real. Re-queried at
  // event time so it survives main swaps. Tab close, refresh, and the
  // address bar stay ungoverned by design: no browser popups (the
  // owner's call — the structures delete-dialog is the confirmation
  // pattern of record), and the calculation is URL state, so history
  // or reopen-tab restores it.
  document.addEventListener("click", (event) => {
    if (unsavedPlanUrl === null) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("aside a[href]");
    if (!link) return;
    const href = link.getAttribute("href") || "";
    if (!href || href.startsWith("#")) return;
    event.preventDefault();
    guardUnsavedPlanLeave(link.href, () => {
      window.location.assign(link.href);
    }, null);
  });

  // The guard dialog's buttons (the structures delete-dialog pattern:
  // the pending action is stored; Leave submits through the swap path;
  // Cancel/Escape/backdrop just close). Re-queried at event time so it
  // survives main swaps.
  document.addEventListener("click", (event) => {
    const dialog = document.getElementById("unsaved-plan-dialog");
    if (!dialog || !dialog.open) return;
    if (event.target.id === "unsaved-plan-leave") {
      const leave = pendingLeave;
      pendingLeave = pendingStay = null;
      unsavedPlanUrl = null;  // leaving intentionally — prompt once
      dialog.close();
      if (leave) leave();
    } else if (event.target.id === "unsaved-plan-stay" ||
               event.target === dialog) {  // backdrop click
      dialog.close();
    }
  });
}

window.initPlannerPage();
window.initPlanPage();
window.initPlansPage();
refreshUnsavedPlan();
