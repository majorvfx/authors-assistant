// Author's Assistant: loading animation with a progress bar.
//
//   const loader = aaLoader.mount(element, { title, detail, size: "small" });
//   loader.set({ progress: 0.4, detail: "4 of 10 paragraphs" });
//   loader.set({ progress: null });   // unknown amount: the bar sweeps
//   loader.remove();
//
//   const overlay = aaLoader.overlay({ title });  // covers the whole page
(() => {
  "use strict";
  const template = document.getElementById("aa-loader-template");
  if (!template) return;

  function mount(container, options = {}) {
    const root = template.content.firstElementChild.cloneNode(true);
    if (options.size) root.classList.add(`aa-loader--${options.size}`);
    const title = root.querySelector(".aa-loader__title");
    const detail = root.querySelector(".aa-loader__detail");
    const bar = root.querySelector(".aa-loader__bar");
    const fill = bar.querySelector("span");
    const percent = root.querySelector(".aa-loader__percent");
    const api = {
      element: root,
      set(next = {}) {
        if ("title" in next) title.textContent = next.title || "";
        if ("detail" in next) detail.textContent = next.detail || "";
        if ("progress" in next) {
          const value = next.progress;
          const known = typeof value === "number" && Number.isFinite(value);
          root.classList.toggle("is-indeterminate", !known);
          if (known) {
            const pct = Math.round(Math.max(0, Math.min(1, value)) * 100);
            fill.style.width = `${pct}%`;
            percent.textContent = `${pct}%`;
            bar.setAttribute("aria-valuenow", String(pct));
          } else {
            fill.style.width = "";
            percent.textContent = "";
            bar.removeAttribute("aria-valuenow");
          }
        }
        return api;
      },
      remove() { root.remove(); },
    };
    api.set({ title: options.title, detail: options.detail, progress: "progress" in options ? options.progress : null });
    container.append(root);
    return api;
  }

  function overlay(options = {}) {
    const shade = document.createElement("div");
    shade.className = "aa-loader-overlay";
    document.body.append(shade);
    const loader = mount(shade, options);
    const remove = loader.remove;
    loader.remove = () => { remove(); shade.remove(); };
    return loader;
  }

  window.aaLoader = { mount, overlay };
})();
