// The wallets page's tag dialog (the plan departure guard's shape):
// each eligible row's tag button fills the overlay from its data
// attributes — opening never navigates, so the scroll position holds.
// Tag/Dismiss submit the form natively (a POST navigation landing on
// the journal anchor); Cancel/Escape/backdrop just close. All DOM
// writes use textContent/value — the facts and note are data.
// Wrapped in window.initWalletTags() per the page-script convention:
// the journal's filter/sort swaps replace the dialog markup, and the
// generic re-bind in app.js's swapMainContent re-runs this.

window.initWalletTags = () => {
  "use strict";

  const dialog = document.getElementById("tag-dialog");
  if (!dialog) {
    return;
  }
  const facts = document.getElementById("tag-dialog-facts");
  const note = document.getElementById("tag-dialog-note");
  const division = document.getElementById("tag-dialog-division");
  const entry = document.getElementById("tag-dialog-entry");

  document.querySelectorAll(".tag-open").forEach((button) => {
    button.addEventListener("click", () => {
      facts.textContent = button.dataset.facts;
      note.value = button.dataset.reason || "";
      division.value = button.dataset.division;
      entry.value = button.dataset.entry;
      dialog.showModal();
    });
  });

  dialog.addEventListener("click", (event) => {
    if (event.target.id === "tag-dialog-cancel" || event.target === dialog) {
      dialog.close();
    }
  });
};

window.initWalletTags();
