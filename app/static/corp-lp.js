// The loyalty page's POSTs (set balance, distribute) swap in place:
// the fetch follows the 303 back to /corp/lp (possibly carrying the
// overdraw flag) and <main>'s children are replaced — a save mid-
// workflow must not reload the page or drop the viewport. The history
// entry lands on the redirect's URL, so the overdraw notice stays
// shareable and reload-safe. Any failure falls back to the native
// navigation. Wrapped in window.initCorpLpPage() per the page-script
// convention; the swap re-runs it against fresh markup.

window.initCorpLpPage = () => {
  document.querySelectorAll("form.lp-post").forEach((form) => {
    if (form.dataset.wired) return;
    form.dataset.wired = "1";
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (form.dataset.submitting === "1") return;  // double-click lock
      form.dataset.submitting = "1";
      // The rendering standard (owner direction 2026-12-24): the
      // overlay names the save's wait and the page locks for its
      // duration — the form's double-click lock was only the form.
      window.beginRender();
      try {
        const response = await fetch(form.action, {
          method: "POST",
          body: new FormData(form),
          headers: { "X-Requested-With": "fetch" },
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const doc = new DOMParser().parseFromString(
          await response.text(), "text/html"
        );
        const current = document.querySelector("main");
        const next = doc.querySelector("main");
        if (!current || !next) throw new Error("unexpected page shape");
        current.replaceChildren(...next.childNodes);
        history.pushState({}, "", response.url);
        window.initCorpLpPage();
        window.endRender();
      } catch (error) {
        delete form.dataset.submitting;
        window.endRender();
        form.submit();  // the full navigation is the fallback
      }
    });
  });
};

window.initCorpLpPage();
