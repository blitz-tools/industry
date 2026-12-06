/* The skill planner page (/training, M13): the target autocomplete and
   the pool controls swap <main> in place so the viewport never bounces
   (the capability page's swapMain pattern — the server is authoritative
   for every recomputation). Cross-page links (the gap report, the
   ranked products, the sidebar) navigate natively. */
(function () {
  "use strict";

  window.initTrainingPage = () => {
    const searchInput = document.getElementById("target-search");
    if (!searchInput) return;

    const dropdown = document.getElementById("target-autocomplete");
    let choices = [];
    let capped = false;
    let activeIndex = -1;
    let debounce = null;

    function hideDropdown() {
      dropdown.hidden = true;
      activeIndex = -1;
    }

    function render(active = 0) {
      dropdown.replaceChildren();
      choices.forEach((entry, index) => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = "autocomplete-row" + (index === active ? " active" : "");
        const icon = document.createElement("img");
        icon.src = `https://images.evetech.net/types/${entry.type_id}/icon?size=32`;
        icon.alt = entry.type_name;
        const text = document.createElement("div");
        const nameLine = document.createElement("div");
        nameLine.className = "ac-name";
        nameLine.textContent = entry.type_name;
        const subLine = document.createElement("div");
        subLine.className = "ac-sub";
        subLine.textContent =
          `${entry.group_name || "—"} · built from ${entry.blueprint_name}` +
          ` — ${entry.products_per_run}/run`;
        text.append(nameLine, subLine);
        row.append(icon, text);
        row.addEventListener("mousedown", (event) => {
          event.preventDefault();
          pick(entry);
        });
        dropdown.append(row);
      });
      const footer = document.createElement("div");
      footer.className = "autocomplete-footer";
      footer.textContent =
        choices.length + " match" + (choices.length === 1 ? "" : "es") +
        (capped ? " shown — refine the query for the rest" : "") +
        " · the planner's catalog search feed";
      dropdown.append(footer);
      dropdown.hidden = choices.length === 0;
      activeIndex = active;
    }

    function pick(entry) {
      searchInput.value = entry.type_name;
      hideDropdown();
      // A new target is a new skill surface: the skill focus drops, the
      // pool rides along (a pool change must not silently narrow the
      // plans).
      const next = new URLSearchParams(window.location.search);
      next.set("target", String(entry.type_id));
      next.delete("skill");
      swapMain("/training?" + next.toString(), true, true);
    }

    searchInput.addEventListener("input", () => {
      clearTimeout(debounce);
      const query = searchInput.value.trim();
      if (query.length < 2) {
        hideDropdown();
        return;
      }
      debounce = setTimeout(async () => {
        try {
          const response = await fetch(
            "/planner/search?q=" + encodeURIComponent(query),
            { headers: { "X-Requested-With": "fetch" } }
          );
          if (!response.ok) return;
          const body = await response.json();
          choices = body.entries || [];
          capped = Boolean(body.capped);
          render();
        } catch {
          // Network hiccup: keep the previous dropdown state.
        }
      }, 150);
    });

    searchInput.addEventListener("keydown", (event) => {
      if (dropdown.hidden) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 1 : -1;
        render((activeIndex + delta + choices.length) % choices.length);
      } else if (event.key === "Enter" && activeIndex >= 0) {
        event.preventDefault();
        pick(choices[activeIndex]);
      } else if (event.key === "Escape") {
        hideDropdown();
      }
    });

    // Close the autocomplete on outside clicks (re-queried at event
    // time so it survives main swaps).
    document.addEventListener("click", (event) => {
      if (
        dropdown &&
        !dropdown.hidden &&
        !dropdown.contains(event.target) &&
        event.target !== searchInput
      ) {
        dropdown.hidden = true;
      }
    });

    // The pool select navigates through the same in-place swap (a
    // native form submit reloads the whole page, which reads as the
    // screen redrawing).
    const form = document.querySelector("[data-pool-form]");
    if (form && !form.dataset.bound) {
      form.dataset.bound = "1";
      form.querySelectorAll("select").forEach((select) => {
        select.addEventListener("change", () => {
          swapMain(formUrl(form));
        });
      });
    }
  };

  const formUrl = (form) => {
    const url = new URL(form.action, window.location.origin);
    new FormData(form).forEach((value, key) => {
      if (typeof value === "string") url.searchParams.set(key, value);
    });
    return url.toString();
  };

  const swapMain = (url, push = true, top = false) => {
    const current = document.querySelector("main");
    if (!current) return;
    const scrollY = window.scrollY;
    current.classList.add("is-loading");
    fetch(url, { headers: { "X-Requested-With": "fetch" } })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.text();
      })
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        const next = doc.querySelector("main");
        if (!next) throw new Error("unexpected page shape");
        current.replaceChildren(...next.childNodes);
        if (push) history.pushState({}, "", url);
        window.initTrainingPage();
        // A picked target lands at the top (the plans start there);
        // every other swap keeps the viewport exactly where it was.
        window.scrollTo({ top: top ? 0 : scrollY });
      })
      .catch(() => {
        window.location.assign(url);
      })
      .finally(() => current.classList.remove("is-loading"));
  };

  // Only same-page links swap in place (the pool chips); the gap
  // report and the sidebar navigate natively.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("main a[href^='/training']");
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    if (new URL(link.href).pathname !== window.location.pathname) return;
    event.preventDefault();
    swapMain(link.href);
  });

  // The pool form's noscript-free path (a native GET submit would
  // reload the page and drop the viewport).
  document.addEventListener("submit", (event) => {
    const form = event.target.closest("main form[data-swap]");
    if (!form) return;
    event.preventDefault();
    swapMain(formUrl(form));
  });

  window.addEventListener("popstate", () => {
    swapMain(window.location.href, false);
  });

  window.initTrainingPage();
})();
