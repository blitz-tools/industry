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

// M9's assignment toggle: the flag flip is a ~15ms write — the native
// POST's redirect re-renders the whole roster (live per-card ESI
// metadata, seconds once the ETag fresh-window has expired; measured
// 2026-12-04), so the toggle goes through fetch and updates the card
// in place. Any fetch failure falls back to the native navigation.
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
