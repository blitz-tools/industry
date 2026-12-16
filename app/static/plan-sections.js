// The plan screens' collapsible sections: open/closed remembered per
// browser (the roster corp-rows localStorage pattern), keyed by the
// section's data-section so the calculated page and the plan detail
// share one preference per section. Panels holding many
// sub-collapsibles (the phase tree) carry Expand-all / Collapse-all
// chips — scoped to whichever wrapper holds them, a collapsible
// section (the calculated page) or a tab panel (the detail's tab
// layout; the panels render inside either wrapper unchanged).
// Listeners live at document level (the structures-page rule)
// so swapped-in content — the job-allocation fragment — needs no
// rebinding; window.applyPlanSectionStates re-applies remembered
// state after a swap.

(() => {
  const keyFor = (section) => `plan-section-open:${section.dataset.section}`;

  // The bulk chip's scope: the wrapper the phase rows live in.
  const chipScope = (element) =>
    element.closest(".plan-section, .plan-tab-panel");

  // Remember on toggle. The toggle event doesn't bubble — capture it.
  // Keyed on data-section (not the plan-section class) so sections
  // without that styling — the market tab's tag-offers block — join
  // the same per-browser memory.
  document.addEventListener(
    "toggle",
    (event) => {
      const target = event.target;
      if (!(target instanceof HTMLDetailsElement)) return;
      if (!target.dataset.section) return;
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
    const section = chipScope(chip);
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
      const section = chipScope(target);
      if (section) syncBulkChip(section);
    },
    true
  );

  // Apply remembered state over the server-rendered defaults. The tab
  // panels carry no remembered state of their own (the tab is URL
  // state), but their bulk chips sync here so a swap that restores
  // collapsed phase rows never leaves the label stale. data-section
  // (not the plan-section class) drives the selector — the same
  // memory serves unstyled sections like the tag-offers block, so a
  // tag post's round trip re-opens it where the reader left off.
  window.applyPlanSectionStates = () => {
    document.querySelectorAll("details[data-section]").forEach((section) => {
      let saved = null;
      try {
        saved = localStorage.getItem(keyFor(section));
      } catch (error) {
        /* private browsing mode */
      }
      if (saved !== null) section.open = saved === "true";
      syncBulkChip(section);
    });
    document.querySelectorAll(".plan-tab-panel").forEach((panel) => {
      syncBulkChip(panel);
    });
  };
  window.applyPlanSectionStates();
})();
