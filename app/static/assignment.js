// M9 9b: the job-allocation section's live re-deal. The per-node
// character chips and the mode control are native links (the no-JS
// fallback re-renders the whole page with the toggled state); when
// fetch is available, the click swaps the section in place via the
// /planner/allocation fragment, pushes the new URL, and updates the
// export form's hidden mode/deal inputs so the save snapshots the
// tuned suggestion. Any fetch failure falls back to navigation.

window.initJobAllocation = () => {
  const section = document.getElementById("job-allocation");
  if (!section || section.dataset.wired) return;
  section.dataset.wired = "1";
  section.addEventListener("click", async (event) => {
    const chip = event.target.closest("a.deal-chip, a.mode-chip");
    if (!chip) return;
    event.preventDefault();
    try {
      const url = new URL(chip.href);
      url.pathname = "/planner/allocation";
      const response = await fetch(url, {
        headers: { "X-Requested-With": "fetch" },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      const holder = document.createElement("div");
      holder.innerHTML = payload.html;
      const replacement = holder.querySelector("#job-allocation");
      if (!replacement) throw new Error("no section in fragment");
      section.replaceWith(replacement);
      // The swapped-in section lands at the server default (closed) —
      // re-apply the remembered state so editing never collapses the
      // panel being edited.
      window.applyPlanSectionStates?.();
      history.pushState({}, "", payload.qs);
      // The export form's hidden inputs carry the new assignment
      // state (only mode/deal move — every other pair is unchanged).
      const form = document.querySelector("form.export-form");
      if (form) {
        form
          .querySelectorAll('input[name="mode"], input[name="deal"]')
          .forEach((input) => input.remove());
        for (const [key, value] of payload.pairs) {
          if (key !== "mode" && key !== "deal") continue;
          const input = document.createElement("input");
          input.type = "hidden";
          input.name = key;
          input.value = value;
          form.appendChild(input);
        }
      }
      window.initJobAllocation(); // the new section needs wiring
    } catch (error) {
      window.location.href = chip.href;
    }
  });
};

window.initJobAllocation();
