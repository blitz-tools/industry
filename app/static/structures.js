// Structures registry (M3, rebuilt #436): the panel grid renders
// server-side; this script owns the edit dialog (open/close, the
// activity-matrix and rig-picker state driven by the picked hull, the
// live calibration budget), the solar-system type-ahead (local: systems
// the syncs have resolved), and the delete confirmation. Navigation and
// saves swap <main> in place (the assets-page pattern); swapped markup
// carries no executable scripts, so initStructuresPage re-binds after
// every swap. Page-scoped: base.html loads this only on /structures.

window.initStructuresPage = () => {
  const dialog = document.getElementById("structure-dialog");
  const form = document.querySelector(".structure-form");

  // --- The edit dialog -------------------------------------------------------
  if (dialog && form) {
    if (dialog.dataset.open === "1" && !dialog.open) {
      dialog.showModal();
    }
    const cancel = form.querySelector("#structure-cancel");
    if (cancel) {
      cancel.addEventListener("click", () => dialog.close());
    }
    dialog.addEventListener("close", () => {
      // A closed dialog with an edit/add query still in the URL
      // would reopen on refresh — settle the URL, keeping the page.
      if (window.location.search) {
        window.history.replaceState({}, "", "/structures");
      }
    });
    // A backdrop click cancels (the delete dialog's own pattern).
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });

    const typeSelect = form.querySelector("#struct-type");
    const activityTypes = JSON.parse(form.dataset.activityTypes || "{}");
    const structureSizes = JSON.parse(form.dataset.structureSizes || "{}");
    const capacity = Number(form.dataset.calibrationCapacity || 400);

    function selectedType() {
      return typeSelect ? typeSelect.value : "";
    }

    // The rig picker: options carry their size class and calibration;
    // the picked hull filters what shows, and the budget line sums the
    // live selection (an option the hull cannot fit clears, exactly as
    // the save would reject it).
    const rigSelects = Array.from(form.querySelectorAll(".rig-select"));
    const budgetLine = form.querySelector("#calibration-live");

    function refreshRigOptions() {
      const size = structureSizes[selectedType()] || null;
      rigSelects.forEach((select) => {
        let selected = select.value;
        Array.from(select.options).forEach((option) => {
          const optionSize = option.dataset.size || "";
          const fits = !optionSize || (size !== null && optionSize === size);
          option.hidden = !fits;
          option.disabled = !fits;
          if (!fits && option.value === selected) {
            selected = "";
          }
        });
        select.value = selected;
      });
      refreshBudget();
    }

    function refreshBudget() {
      let total = 0;
      let slots = 0;
      rigSelects.forEach((select) => {
        const option = select.selectedOptions[0];
        if (option && option.value) {
          total += Number(option.dataset.calibration || 0);
          slots += 1;
        }
      });
      if (budgetLine) {
        const over = total > capacity;
        budgetLine.textContent =
          `${total} / ${capacity} calibration · ${slots} / ${rigSelects.length} slots` +
          (over ? " — over budget" : "");
        budgetLine.classList.toggle("over", over);
      }
    }

    rigSelects.forEach((select) =>
      select.addEventListener("change", refreshBudget)
    );

    // The registration matrix + type-gated fields: the hull decides
    // which activities can register, which flags exist, which service
    // categories fit, and which tax dials apply.
    const supercapField = form.querySelector("#scap-field");
    const servicesSection = form.querySelector("#services-section");
    const dialsSection = form.querySelector("#dials-section");
    const fittingSection = form.querySelector("#fitting-section");
    const ecTypes = new Set(["raitaru", "azbel", "sotiyo"]);

    function refreshTypeDerived() {
      const type = selectedType();
      const isStation = type === "station";
      if (supercapField) supercapField.hidden = !ecTypes.has(type);
      if (servicesSection) servicesSection.hidden = isStation;
      if (dialsSection) dialsSection.hidden = isStation;
      if (fittingSection) fittingSection.hidden = isStation;
      // The service catalog filters per ITEM hull list (the game is
      // more permissive than the SDE's group split — the
      // Reprocessing Facility fits ECs too); hidden options also
      // disable so a stale check never posts.
      form.querySelectorAll(".service-option").forEach((el) => {
        const hulls = new Set((el.dataset.hulls || "").split(","));
        const fits = hulls.has(type);
        el.hidden = !fits;
        const input = el.querySelector("input");
        if (input) input.disabled = !fits;
      });
      // The tax dials filter by their hull list the same way; the
      // offices field fits every player structure.
      form.querySelectorAll(".dial-field[data-hulls]").forEach((el) => {
        const hulls = new Set((el.dataset.hulls || "").split(","));
        const fits = hulls.has(type);
        el.hidden = !fits;
        el.querySelectorAll("input").forEach((input) => {
          input.disabled = !fits;
        });
      });
      form.querySelectorAll(".registration-row").forEach((row) => {
        const hostable = new Set((row.dataset.hostable || "").split(","));
        const enabled = hostable.has(type);
        row.classList.toggle("disabled", !enabled);
        row.querySelectorAll("input").forEach((input) => {
          input.disabled = !enabled;
        });
      });
      refreshRigOptions();
    }

    if (typeSelect) {
      typeSelect.addEventListener("change", refreshTypeDerived);
    }
    refreshTypeDerived();

    // --- System type-ahead (local: resolved systems) ------------------------
    const queryInput = form.querySelector("#system-query");
    const systemId = form.querySelector("#system-id");
    const dropdown = form.querySelector("#system-autocomplete");

    function selectSecurityChip(securityClass) {
      form.querySelectorAll('input[name="security_class"]').forEach((radio) => {
        radio.checked = radio.value === securityClass;
        radio.dataset.wasChecked = radio.checked ? "1" : "";
        radio.closest(".chip-button")?.classList.toggle(
          "selected", radio.checked
        );
      });
    }

    function syncChipStyles() {
      form.querySelectorAll(".chip-row input[type=radio]").forEach((radio) => {
        radio.closest(".chip-button")?.classList.toggle("selected", radio.checked);
      });
    }

    function setSecurityLocked(locked) {
      const row = form.querySelector("#security-chips");
      if (!row) return;
      row.classList.toggle("locked", locked);
      row.querySelectorAll("input[name=" +
        JSON.stringify("security_class") + "]").forEach((radio) => {
        radio.disabled = locked;
      });
    }

    let choices = [];
    let activeIndex = -1;
    let debounce = null;

    function hideDropdown() {
      dropdown.hidden = true;
      activeIndex = -1;
    }

    function securityBadge(system) {
      if (!system.security_class) return "";
      const classes = {
        high: "hisec", low: "lowsec", null: "nullsec",
      };
      const label = { high: "high", low: "low", null: "null" }[
        system.security_class
      ];
      return `<span class="badge ${classes[system.security_class]}">` +
        `${label} ${Number(system.security_status).toFixed(1)}</span>`;
    }

    function render(active = 0) {
      dropdown.replaceChildren();
      choices.forEach((system, index) => {
        const row = document.createElement("div");
        row.className = "autocomplete-row" + (index === active ? " active" : "");
        const text = document.createElement("div");
        const nameLine = document.createElement("div");
        nameLine.className = "ac-name";
        nameLine.textContent = system.name;
        const subLine = document.createElement("div");
        subLine.className = "ac-sub";
        subLine.textContent = system.security_class
          ? `security ${Number(system.security_status).toFixed(1)} · ` +
            `${{ high: "highsec", low: "lowsec", null: "nullsec" }[system.security_class]}`
          : "solar system · security unknown";
        text.append(nameLine, subLine);
        const right = document.createElement("div");
        right.className = "ac-right";
        right.innerHTML = securityBadge(system);
        row.append(text, right);
        row.addEventListener("mousedown", (event) => {
          event.preventDefault();
          pick(system);
        });
        dropdown.append(row);
      });
      const footer = document.createElement("div");
      footer.className = "autocomplete-footer";
      footer.textContent =
        choices.length + " match" + (choices.length === 1 ? "" : "es") +
        " · the SDE mirror's complete system list";
      dropdown.append(footer);
      dropdown.hidden = choices.length === 0;
      activeIndex = active;
    }

    function pick(system) {
      queryInput.value = system.name;
      systemId.value = system.system_id;
      form.querySelector('input[name="system_name"]').value = system.name;
      // A picked system selects its security chip and locks the group —
      // the class derives from the system (unknown security keeps the
      // chips unselected but still locked; the save resolves it).
      selectSecurityChip(system.security_class || null);
      setSecurityLocked(true);
      hideDropdown();
    }

    if (queryInput && systemId && dropdown) {
      queryInput.addEventListener("input", () => {
        // Editing the text invalidates the picked id and the derived
        // security; the chips unlock and return to the user's hand
        // until a system is picked again.
        systemId.value = "";
        form.querySelector('input[name="system_name"]').value = queryInput.value;
        selectSecurityChip(null);
        setSecurityLocked(false);
        clearTimeout(debounce);
        const query = queryInput.value.trim();
        if (query.length < 2) {
          hideDropdown();
          return;
        }
        debounce = setTimeout(async () => {
          try {
            const response = await fetch(
              "/structures/systems/search?q=" + encodeURIComponent(query),
              { headers: { "X-Requested-With": "fetch" } }
            );
            if (!response.ok) return;
            choices = (await response.json()).systems || [];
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

      // Edit state with a stored system starts locked (the import
      // prefill and a saved structure both carry one).
      setSecurityLocked(Boolean(systemId.value));

      // The security chips stay keyboard-toggleable when unlocked.
      form.querySelectorAll('input[name="security_class"]').forEach((radio) => {
        radio.addEventListener("change", syncChipStyles);
        radio.addEventListener("click", () => {
          if (radio.checked && radio.dataset.wasChecked === "1") {
            radio.checked = false;
            radio.dataset.wasChecked = "";
            syncChipStyles();
          } else if (radio.checked) {
            form.querySelectorAll('input[name="security_class"]').forEach(
              (other) => {
                other.dataset.wasChecked = other === radio ? "1" : "";
              }
            );
            syncChipStyles();
          }
        });
      });
      form.querySelector('input[name="security_class"]:checked')?.setAttribute(
        "data-was-checked", "1");
      syncChipStyles();
    }
  }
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
      window.initStructuresPage();
      // An opened dialog should land in view, like the old fragment
      // navigation did.
      const dialog = document.getElementById("structure-dialog");
      if (dialog && dialog.dataset.open === "1") {
        dialog.showModal();
        dialog.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    })
    .catch(() => {
      window.location.assign(url);
    });
}

if (!window.initStructuresPageWired) {
  window.initStructuresPageWired = true;

  // Submit a form through the in-place swap machinery. An in-flight
  // submission OWNS the form: a second submit event (the impatient
  // double-click while a slow save resolves its system at ESI) is
  // dropped — the duplicate the 2026-12-10 owner report found. The
  // re-render swaps in a fresh form, so the lock clears with the
  // response; the fetch-failure fallback releases it before the
  // native submit.
  function submitViaFetch(form) {
    if (form.dataset.submitting === "1") return;
    form.dataset.submitting = "1";
    const submitter = form.querySelector('button[type="submit"]');
    if (submitter) submitter.disabled = true;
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
        // /structures.
        history.pushState({}, "", "/structures");
        window.initStructuresPage();
        const dialog = document.getElementById("structure-dialog");
        if (dialog && dialog.dataset.open === "1") {
          dialog.showModal();
          dialog.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      })
      .catch(() => {
        delete form.dataset.submitting;
        if (submitter) submitter.disabled = false;
        form.submit();
      });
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
    dialog.querySelector('[data-role="structure"]').textContent =
      form.dataset.structureName || "";
    const count = Number(form.dataset.registrations || 0);
    dialog.querySelector('[data-role="registrations"]').textContent =
      count + " registration" + (count === 1 ? "" : "s");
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

  // Close the type-ahead dropdown on outside clicks. Re-queried at
  // event time so it survives main swaps (a per-init listener would
  // pile up on every swap).
  document.addEventListener("click", (event) => {
    const dropdown = document.getElementById("system-autocomplete");
    const queryInput = document.getElementById("system-query");
    if (dropdown && !dropdown.hidden && !dropdown.contains(event.target) &&
        event.target !== queryInput) {
      dropdown.hidden = true;
    }
  });

  // In-main links (Add structure, panel Edit, Import, clear-filters)
  // swap in place; modified clicks keep their native behavior.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("main a[href^='/structures']");
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    swapMain(link.href);
  });

  // The grid filter selects: build the URL from all three (empty
  // values INCLUDED — an explicit empty param is how "All" wins over
  // the remembered session value; omitting it would restore the old
  // filter) and swap in place.
  document.addEventListener("change", (event) => {
    const select = event.target.closest(".structure-filter-select");
    if (!select) return;
    const params = new URLSearchParams();
    document.querySelectorAll(".structure-filter-select").forEach((el) => {
      params.set(el.dataset.filter, el.value || "");
    });
    swapMain(`/structures?${params.toString()}`);
  });

  // Form posts (save structure, deletes) swap in place. Deletes route
  // through the confirmation dialog first.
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
    if (document.querySelector(".structure-panel")) {
      swapMain(window.location.href, false);
    }
  });
}

window.initStructuresPage();
