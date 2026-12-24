// Roster corporation panels: remembered open/closed per corporation
// (the corp-rows.js localStorage pattern, picker-independent — the
// assets toolbar's copy stays coupled to its Select/Deselect pills).
// Loaded immediately after the panel markup so remembered states apply
// during parsing, before the browser's first paint.

window.initRosterCorps = () => {
  const rows = document.querySelectorAll("details.roster-corp");
  rows.forEach((row) => {
    const name = row.querySelector(".corp-name").textContent.trim();
    const key = `roster-corp-open:${name}`;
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

window.initRosterCorps();

// M9's assignment toggle: the flag flip is a ~15ms write, so the toggle
// goes through fetch and updates the card in place — a JSON round trip
// beats even the DB-pure re-render (the page's live-ESI era ended
// 2026-12-12; the per-card metadata now reads the sync's rows). Any
// fetch failure falls back to the native navigation.
window.initRosterAssignment = () => {
  document.querySelectorAll("form[action$='/assignment']").forEach((form) => {
    if (form.dataset.wired) return;
    form.dataset.wired = "1";
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button.assignment-toggle");
      try {
        const response = await fetch(form.action, {
          method: "POST",
          headers: { "X-Requested-With": "fetch" },
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const state = await response.json();
        const available = state.available ? "1" : "0";
        button.dataset.available = available;
        const label = available === "1"
          ? "Exclude from plan assignment"
          : "Make available for plan assignment";
        button.title = label;
        button.setAttribute("aria-label", label);
        const value = form
          .closest(".roster-row")
          ?.querySelector("[data-assignment]");
        if (value) {
          value.textContent = available === "1" ? "available" : "excluded";
        }
      } catch (error) {
        form.submit();  // native fallback: the full POST + re-render
      }
    });
  });
};

window.initRosterAssignment();

// The roster's per-card full-POST actions: Set-as-main and Forget used
// to reload the whole roster. Both now fetch and swap in place, and
// Forget — the destructive one — confirms through the in-app dialog
// first (the structures delete-dialog pattern: pending form remembered,
// Confirm submits it, Cancel/Escape/backdrop just close; the only
// unconfirmed destructive action on the roster — its confirmation
// arrived 2026-12-12).
window.initRosterCardActions = () => {
  const swapRosterForm = (form) => {
    if (form.dataset.submitting === "1") return;  // double-click lock
    form.dataset.submitting = "1";
    // The rendering standard (owner direction 2026-12-24): the overlay
    // names the save's wait and the page locks for its duration.
    window.beginRender();
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Requested-With": "fetch" },
    })
      .then((response) => response.text())
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        document.querySelector("main").replaceChildren(
          ...doc.querySelector("main").childNodes
        );
        window.initRosterCorps();
        window.initRosterAssignment();
        window.initRosterCardActions();
        window.endRender();
      })
      .catch(() => {
        delete form.dataset.submitting;
        window.endRender();
        form.submit();  // the full navigation is the fallback
      });
  };

  document.querySelectorAll("form.main-form").forEach((form) => {
    if (form.dataset.wired) return;
    form.dataset.wired = "1";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      swapRosterForm(form);
    });
  });

  const dialog = document.getElementById("forget-dialog");
  let pendingForget = null;
  document.querySelectorAll("form.forget-form").forEach((form) => {
    if (form.dataset.wired) return;
    form.dataset.wired = "1";
    form.addEventListener("submit", (event) => {
      if (!dialog) return;  // no dialog in the markup: the native POST
      if (pendingForget === form) return;  // the confirm's pass-through
      event.preventDefault();
      pendingForget = form;
      document.getElementById("forget-dialog-name").textContent =
        form.dataset.name || "";
      dialog.onclose = () => { pendingForget = null; };  // Escape/backdrop
      dialog.showModal();
    });
  });
  if (dialog && !dialog.dataset.wired) {
    dialog.dataset.wired = "1";
    dialog.addEventListener("click", (event) => {
      if (!dialog.open) return;
      if (event.target.id === "forget-confirm") {
        dialog.close();
        const form = pendingForget;
        pendingForget = null;
        if (form) swapRosterForm(form);
      } else if (event.target.id === "forget-cancel" || event.target === dialog) {
        dialog.close();  // backdrop click; onclose clears the pending form
      }
    });
  }
};

window.initRosterCardActions();
