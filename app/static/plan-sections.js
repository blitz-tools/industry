// The plan screens' collapsible sections: open/closed remembered per
// browser (the roster corp-rows localStorage pattern), keyed by the
// section's data-section so the calculated page and the plan detail
// share one preference per section. Panels holding many
// sub-collapsibles (the phase tree) carry Expand-all / Collapse-all
// chips. Listeners live at document level (the structures-page rule)
// so swapped-in content — the job-allocation fragment — needs no
// rebinding; window.applyPlanSectionStates re-applies remembered
// state after a swap.

(() => {
  const keyFor = (section) => `plan-section-open:${section.dataset.section}`;

  // Remember on toggle. The toggle event doesn't bubble — capture it.
  document.addEventListener(
    "toggle",
    (event) => {
      const target = event.target;
      if (!(target instanceof HTMLDetailsElement)) return;
      if (!target.classList.contains("plan-section")) return;
      try {
        localStorage.setItem(keyFor(target), String(target.open));
      } catch (error) {
        /* private browsing mode */
      }
    },
    true
  );

  // The bulk chip: one chip carrying the state-appropriate action
  // (the owner's 2026-12-04 direction) — "Expand all" while any phase
  // row is closed, "Collapse all" once they are all open. Synced on
  // load, after a bulk flip, and on individual phase-row toggles so
  // the label never goes stale.
  const syncBulkChip = (section) => {
    const chip = section.querySelector("button.section-bulk");
    if (!chip) return;
    const rows = Array.from(section.querySelectorAll("details.phase-row"));
    const anyClosed = rows.some((row) => !row.open);
    chip.dataset.open = anyClosed ? "1" : "0";
    chip.textContent = anyClosed ? "Expand all" : "Collapse all";
  };

  document.addEventListener("click", (event) => {
    const chip = event.target.closest("button.section-bulk");
    if (!chip) return;
    const section = chip.closest(".plan-section");
    if (!section) return;
    const open = chip.dataset.open === "1";
    section.querySelectorAll("details.phase-row").forEach((row) => {
      row.open = open;
    });
    syncBulkChip(section);
  });

  // Phase-row toggles (individual clicks) keep the chip's label true.
  document.addEventListener(
    "toggle",
    (event) => {
      const target = event.target;
      if (!(target instanceof HTMLDetailsElement)) return;
      if (!target.classList.contains("phase-row")) return;
      const section = target.closest(".plan-section");
      if (section) syncBulkChip(section);
    },
    true
  );

  // Apply remembered state over the server-rendered defaults.
  window.applyPlanSectionStates = () => {
    document.querySelectorAll("details.plan-section").forEach((section) => {
      let saved = null;
      try {
        saved = localStorage.getItem(keyFor(section));
      } catch (error) {
        /* private browsing mode */
      }
      if (saved !== null) section.open = saved === "true";
      syncBulkChip(section);
    });
  };
  window.applyPlanSectionStates();
})();
