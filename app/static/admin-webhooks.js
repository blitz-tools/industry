// The webhooks admin page's delete confirmation (the structures
// delete-dialog pattern): the clicked row's endpoint id and URL fill
// the dialog; the confirm submits the form natively; Cancel/Escape/
// backdrop just close.

(function () {
  "use strict";

  const dialog = document.getElementById("webhook-delete-dialog");
  const form = document.getElementById("webhook-delete-form");
  const url = document.getElementById("webhook-delete-url");
  if (!dialog || !form || !url) {
    return;
  }

  document.querySelectorAll(".webhook-delete-open").forEach((button) => {
    button.addEventListener("click", () => {
      const id = button.dataset.endpoint;
      url.textContent = button.dataset.url;
      form.action = `/admin/webhooks/${id}/delete`;
      dialog.showModal();
    });
  });

  dialog.addEventListener("click", (event) => {
    if (
      event.target.id === "webhook-delete-cancel" ||
      event.target === dialog
    ) {
      dialog.close();
    }
  });
})();

// The edit dialog (the same fill-and-submit pattern): the clicked
// row's values fill the form. The stored secret never round-trips to
// the page — a blank field keeps it, the clear checkbox removes it.
(function () {
  "use strict";

  const dialog = document.getElementById("webhook-edit-dialog");
  const form = document.getElementById("webhook-edit-form");
  if (!dialog || !form) {
    return;
  }

  const urlInput = document.getElementById("webhook-edit-url");
  const secretInput = document.getElementById("webhook-edit-secret");
  const removeSecret = document.getElementById("webhook-edit-remove-secret");
  const secretHint = document.getElementById("webhook-edit-secret-hint");
  const KINDS = [
    "wave_ready",
    "complete",
    "sold_out",
    "invention_rearm",
    "invention_decision",
  ];

  document.querySelectorAll(".webhook-edit-open").forEach((button) => {
    button.addEventListener("click", () => {
      const id = button.dataset.endpoint;
      urlInput.value = button.dataset.url;
      secretInput.value = "";
      removeSecret.checked = false;
      const secretSet = button.dataset.secretSet === "1";
      secretHint.textContent = secretSet
        ? "A secret is set — it signs every delivery's body (X-Signature, hex HMAC-SHA256); leave the field blank to keep it, or tick the box to remove it."
        : "No secret set — deliveries go unsigned; setting one signs each body with X-Signature (hex HMAC-SHA256).";
      const active = new Set(
        (button.dataset.kinds || "").split(/\s+/).filter(Boolean),
      );
      KINDS.forEach((kind) => {
        const box = document.getElementById(`webhook-edit-kind-${kind}`);
        if (box) {
          box.checked = active.has(kind);
        }
      });
      form.action = `/admin/webhooks/${id}/edit`;
      dialog.showModal();
    });
  });

  dialog.addEventListener("click", (event) => {
    if (
      event.target.id === "webhook-edit-cancel" ||
      event.target === dialog
    ) {
      dialog.close();
    }
  });
})();
