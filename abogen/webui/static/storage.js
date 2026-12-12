// Author's Assistant: Storage & Memory panel.
//
// Any element with data-storage-panel="full" (Settings) or "compact" (Editor
// home page) is filled in and kept up to date. data-storage-api is the base
// URL of the editor API (for example /editor/api).
(() => {
  "use strict";
  const panels = [...document.querySelectorAll("[data-storage-panel]")];
  if (!panels.length) return;

  const units = ["B", "KB", "MB", "GB", "TB"];
  function size(bytes) {
    if (bytes == null) return "unknown";
    let value = Number(bytes);
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
    return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
  }
  const COLORS = { documents: "var(--accent)", models: "var(--muted)", uploads: "var(--danger)", outputs: "var(--text)" };

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) if (child != null) node.append(child.nodeType ? child : document.createTextNode(String(child)));
    return node;
  }

  function confirmButton(label, confirmLabel, action) {
    const button = el("button", { type: "button", class: "aa-storage__btn", text: label });
    let armed = false;
    let timer = null;
    button.addEventListener("click", async () => {
      if (!armed) {
        armed = true;
        button.textContent = confirmLabel;
        button.classList.add("is-armed");
        timer = setTimeout(() => { armed = false; button.textContent = label; button.classList.remove("is-armed"); }, 4000);
        return;
      }
      clearTimeout(timer);
      button.disabled = true;
      button.textContent = "Working…";
      try { await action(); } finally { button.disabled = false; }
    });
    return button;
  }

  function bar(segments, total) {
    const wrap = el("div", { class: "aa-storage__bar", role: "img", "aria-label": segments.map((s) => `${s.label} ${size(s.size)}`).join(", ") });
    for (const s of segments) {
      if (!s.size) continue;
      const pct = Math.max(0.8, (s.size / Math.max(total, 1)) * 100);
      wrap.append(el("span", { style: `width:${pct}%;background:${s.color}`, title: `${s.label}: ${size(s.size)}` }));
    }
    return wrap;
  }

  for (const panel of panels) {
    const api = panel.dataset.storageApi || "/editor/api";
    const mode = panel.dataset.storagePanel;
    let report = null;
    let message = "";

    async function call(path, body) {
      const response = await fetch(`${api}${path}`, body === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
      return data;
    }

    async function refresh() {
      try { report = await call("/storage"); } catch (error) { message = error.message; }
      render();
    }

    async function clear(what) {
      try {
        const result = await call("/storage/clear", { what });
        message = result.files
          ? `Cleared ${size(result.freed)} (${result.files} file${result.files === 1 ? "" : "s"}).`
          : "Nothing to clear.";
        if (result.skipped_busy && result.skipped_busy.length) message += " Documents that are rendering were skipped.";
      } catch (error) { message = error.message; }
      await refresh();
    }

    async function openFolder(key, extra = {}) {
      try {
        const result = await call("/storage/open", { key, ...extra });
        message = `Opened ${result.opened}`;
      } catch (error) { message = error.message; }
      render();
    }

    async function unloadVoice() {
      try { await call("/storage/unload-voice", {}); message = "Voice model unloaded. It loads again the next time you press Read to Me."; }
      catch (error) { message = error.message; }
      await refresh();
    }

    function copyPath(path, button) {
      const done = () => { button.textContent = "Copied"; setTimeout(() => { button.textContent = "Copy path"; }, 1500); };
      if (navigator.clipboard) navigator.clipboard.writeText(path).then(done, () => window.prompt("Copy this path:", path));
      else window.prompt("Copy this path:", path);
    }

    function folderButtons(path, key, extra) {
      const buttons = [];
      if (report.can_open) buttons.push(el("button", { type: "button", class: "aa-storage__btn aa-storage__btn--small", text: "Open folder", onclick: () => openFolder(key, extra) }));
      const copy = el("button", { type: "button", class: "aa-storage__btn aa-storage__btn--small aa-storage__btn--ghost", text: "Copy path" });
      copy.addEventListener("click", () => copyPath(path, copy));
      buttons.push(copy);
      return buttons;
    }

    function memoryBlock() {
      const m = report.memory || {};
      const rows = [
        el("div", { class: "aa-storage__stat" }, el("span", { text: "App memory (RAM)" }), el("strong", { text: size(m.process) })),
      ];
      if (m.gpu) {
        rows.push(el("div", { class: "aa-storage__stat" },
          el("span", { text: `Graphics card (${m.gpu.name})` }),
          el("strong", { text: `${size(m.gpu.used)} of ${size(m.gpu.total)}` })));
        rows.push(bar([{ label: "Used", size: m.gpu.used, color: "var(--accent)" }], m.gpu.total));
      }
      const voiceRow = el("div", { class: "aa-storage__stat" },
        el("span", { text: "Voice model" }),
        el("strong", { text: m.voice_loaded ? "Loaded" : "Not loaded" }));
      rows.push(voiceRow);
      if (m.voice_loaded && mode === "full") {
        rows.push(el("p", { class: "aa-storage__hint", text: "The voice model stays loaded so renders start fast, and unloads itself after 15 idle minutes." }));
        rows.push(el("div", { class: "aa-storage__actions" }, el("button", { type: "button", class: "aa-storage__btn", text: "Unload voice model now", onclick: unloadVoice })));
      }
      return rows;
    }

    function render() {
      panel.innerHTML = "";
      panel.classList.add("aa-storage", `aa-storage--${mode}`);
      if (!report) {
        panel.append(el("p", { class: "aa-storage__hint", text: message || "Measuring…" }));
        return;
      }
      const t = report.totals;
      const segments = report.locations.map((loc) => ({ label: loc.label, size: loc.size, color: COLORS[loc.key] || "var(--muted)" }));
      const head = el("div", { class: "aa-storage__head" },
        el("div", {}, el("p", { class: "aa-storage__label", text: "Disk space used by the app" }), el("p", { class: "aa-storage__total", text: size(t.all) })),
        el("button", { type: "button", class: "aa-storage__btn aa-storage__btn--small aa-storage__btn--ghost", text: "Refresh", onclick: refresh }));
      const legend = el("ul", { class: "aa-storage__legend" },
        report.locations.map((loc) => el("li", {}, el("i", { style: `background:${COLORS[loc.key] || "var(--muted)"}` }), `${loc.label} `, el("b", { text: size(loc.size) }))));
      const clearRow = el("div", { class: "aa-storage__actions" },
        confirmButton(`Clear cache (${size(t.clearable_cache)})`, `Clear ${size(t.clearable_cache)}? Click again`, () => clear("cache")),
        mode === "full" ? confirmButton(`Clear exports (${size(t.clearable_exports)})`, `Delete all exports? Click again`, () => clear("exports")) : null,
        report.can_open ? el("button", { type: "button", class: "aa-storage__btn aa-storage__btn--ghost", text: "Open documents folder", onclick: () => openFolder("documents") }) : null);
      const note = el("p", { class: "aa-storage__message", role: "status", text: message });

      if (mode === "compact") {
        panel.append(
          el("h2", { text: "Storage & memory" }),
          head, bar(segments, t.all), legend,
          el("div", { class: "aa-storage__stats" }, memoryBlock()),
          clearRow,
          el("p", { class: "aa-storage__hint" }, "Clearing the cache only removes files the app can make again. ", el("a", { href: `${panel.dataset.settingsUrl || "/settings"}#storage`, text: "Details and folders" })),
          note,
        );
        return;
      }

      const locations = el("div", { class: "aa-storage__table" },
        report.locations.map((loc) => el("div", { class: "aa-storage__row" },
          el("div", { class: "aa-storage__row-main" },
            el("div", { class: "aa-storage__row-title" }, el("i", { style: `background:${COLORS[loc.key] || "var(--muted)"}` }), loc.label, el("b", { text: size(loc.size) })),
            el("p", { class: "aa-storage__hint", text: loc.detail }),
            el("code", { class: "aa-storage__path", text: loc.path || "(not set)" })),
          loc.path ? el("div", { class: "aa-storage__row-buttons" }, folderButtons(loc.path, loc.key)) : null)));

      const docs = report.projects.length
        ? el("table", { class: "aa-storage__docs" },
            el("thead", {}, el("tr", {}, ["Document", "Audio", "Cache", "Exports", "Total", ""].map((h) => el("th", { text: h })))),
            el("tbody", {}, report.projects.map((p) => el("tr", {},
              el("td", {}, el("a", { href: `${api.replace(/\/api$/, "")}/${p.id}`, text: p.title })),
              el("td", { text: size(p.parts.audio) }),
              el("td", { text: size(p.parts.cache) }),
              el("td", { text: size(p.parts.exports) }),
              el("td", {}, el("b", { text: size(p.total) })),
              el("td", {}, report.can_open ? el("button", { type: "button", class: "aa-storage__btn aa-storage__btn--small aa-storage__btn--ghost", text: "Open folder", onclick: () => openFolder("project", { project_id: p.id }) }) : null)))))
        : el("p", { class: "aa-storage__hint", text: "No documents yet." });

      panel.append(
        head, bar(segments, t.all), legend,
        el("h3", { text: "Memory" }),
        el("div", { class: "aa-storage__stats" }, memoryBlock()),
        el("h3", { text: "Clean up" }),
        el("p", { class: "aa-storage__hint", text: "Clear cache removes the joined-up listening copies, leftover uploads and audio no paragraph uses any more. The app makes them again when needed. Clear exports deletes exported files; you can export again any time. Your documents and their recordings are kept." }),
        clearRow, note,
        el("h3", { text: "Where files are kept" }), locations,
        el("h3", { text: "Documents" }), docs,
      );
    }

    render();
    refresh();
    // Keep the numbers fresh while the panel is on screen.
    setInterval(() => { if (!document.hidden && panel.getClientRects().length) refresh(); }, 8000);
  }

  // /settings#storage opens the Storage & Memory section.
  if (window.location.hash === "#storage") {
    const nav = document.querySelector('.settings-nav__item[data-section="storage"]');
    if (nav) setTimeout(() => nav.click(), 0);
  }
})();
