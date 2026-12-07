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
