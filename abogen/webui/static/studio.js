// Author's Assistant editor.
//
// Two panes side by side: on the left the text exactly as it was recorded,
// with the spoken word highlighted; on the right the text you edit, with the
// differences from the recording marked. Talks to the /editor/api endpoints.
(() => {
  "use strict";

  const root = document.getElementById("studio");
  if (!root) return;

  const api = root.dataset.apiBase; // /editor/api/projects/<id>
  const editorBase = api.replace(/\/projects\/[^/]+$/, ""); // /editor/api
  const $ = (id) => document.getElementById(id);
  const docEl = $("studio-doc");
  const sectionsEl = $("studio-sections");
  const audio = $("studio-audio");
  const canvas = $("studio-wave-canvas");
  const waveEl = $("studio-wave");
  const waveEmpty = $("studio-wave-empty");
  const statusEl = $("studio-status");
  const saveEl = $("studio-save");
  const playBtn = $("studio-play");
  const followBox = $("studio-follow");
  const pageInput = $("page-input");

  const hasHighlights = typeof CSS !== "undefined" && CSS.highlights && typeof Highlight !== "undefined";
  const hl = {};
  for (const name of ["studio-word", "studio-removed", "studio-added"]) {
    hl[name] = hasHighlights ? new Highlight() : null;
    if (hl[name]) CSS.highlights.set(name, hl[name]);
  }
  const diffRanges = new Map(); // pid -> {removed: Range[], added: Range[]}

  const state = {
    project: null,
    range: { type: "all" },
    timeline: { duration: 0, gap: 0, paragraphs: [] },
    words: [],
    entries: new Map(), // pid -> timeline entry
    peaks: [],
    job: null,
    pollTimer: null,
    saveTimers: new Map(), // pid -> timeout
    saving: new Set(),
    activePid: null,
    activeWord: -1,
    lastUserScroll: 0,
    currentPage: 1,
    revision: null, // server revision of the project we last saw
  };

  // ------------------------------------------------------------------ utils
  async function request(path, options = {}) {
    const response = await fetch(api + path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!response.ok) {
      let message = response.statusText;
      try { message = (await response.json()).error || message; } catch (_) {}
      throw new Error(message);
    }
    return response.json();
  }

  const formatTime = (seconds) => {
    if (!isFinite(seconds) || seconds < 0) seconds = 0;
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    return (h ? `${h}:${String(m).padStart(2, "0")}` : String(m)) + `:${String(s).padStart(2, "0")}`;
  };
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const setStatus = (text) => { statusEl.textContent = text || ""; };
  const setSave = (text) => { saveEl.textContent = text || ""; };

  function allParagraphs() {
    const list = [];
    for (const section of state.project.sections) {
      for (const p of section.paragraphs) list.push({ section, p });
    }
    return list;
  }
  function findParagraph(pid) {
    for (const section of state.project.sections) {
      const index = section.paragraphs.findIndex((p) => p.id === pid);
      if (index >= 0) return { section, index, p: section.paragraphs[index] };
    }
    return null;
  }
  const pageCount = () => state.project.page_count || 1;
  const hasChapters = () => state.project.section_label === "chapters" && state.project.sections.length > 1;
  function sectionPages(section) {
    if (!section.paragraphs.length) return null;
    return [section.paragraphs[0].page, section.paragraphs[section.paragraphs.length - 1].page];
  }

  // ------------------------------------------------------------------ range
  function inRange(section, p) {
    const r = state.range;
    if (r.type === "section") return section.id === r.id;
    if (r.type === "pages") return p.page >= r.from && p.page <= r.to;
    return true;
  }
  function rangeQuery() {
    const r = state.range;
    if (r.type === "section") return `sections=${encodeURIComponent(r.id)}`;
    if (r.type === "pages") return `pages=${r.from}-${r.to}`;
    return "";
  }
  function rangeBody() {
    const r = state.range;
    if (r.type === "section") return { section_ids: [r.id] };
    if (r.type === "pages") return { pages: [r.from, r.to] };
    return {};
  }
  function rangeLabel() {
    const r = state.range;
    if (r.type === "section") {
      const section = state.project.sections.find((s) => s.id === r.id);
      const pages = section && sectionPages(section);
      const span = pages ? (pages[0] === pages[1] ? `page ${pages[0]}` : `pages ${pages[0]}–${pages[1]}`) : "";
      return `${section ? section.title : ""}${span ? ` · ${span}` : ""}`;
    }
    if (r.type === "pages") return r.from === r.to ? `Page ${r.from}` : `Pages ${r.from}–${r.to}`;
    return `Whole document · ${plural(pageCount(), "page")}`;
  }

  async function setRange(range, { focusPage } = {}) {
    await flushSaves();
    // Pick up edits made elsewhere before showing a new part of the text.
    try {
      const info = await request("/version");
      if (info.revision && info.revision !== state.revision && !state.saveTimers.size && !state.saving.size) {
        state.project = await request("");
        state.revision = state.project.revision || info.revision;
      }
    } catch (_) {}
    state.range = range;
    renderSidebar();
    renderDoc();
    $("range-label").textContent = rangeLabel();
    $("studio-now").textContent = rangeLabel();
    await loadAudio({ keepPosition: false });
    if (focusPage) scrollToPage(focusPage);
  }

  function defaultRange() {
    if (hasChapters()) return { type: "section", id: state.project.sections[0].id };
    if (state.project.section_label === "pages" && state.project.sections.length > 1) {
      return { type: "pages", from: 1, to: Math.min(pageCount(), 5) };
    }
    return { type: "all" };
  }

  // A page outside what's shown: show its chapter, or a few pages around it.
  function rangeForPage(page) {
    if (hasChapters()) {
      const section = state.project.sections.find((s) => {
        const span = sectionPages(s);
        return span && page >= span[0] && page <= span[1];
      });
      if (section) return { type: "section", id: section.id };
    }
    return { type: "pages", from: page, to: Math.min(pageCount(), page + 4) };
  }

  // --------------------------------------------------------------- sidebar
  function renderSidebar() {
    const project = state.project;
    $("studio-doc-meta").textContent = `${plural(pageCount(), "page")}${project.page_source === "estimated" ? " (about 300 words each)" : ""}`;
    document.querySelector('[data-range="all"]').classList.toggle("is-active", state.range.type === "all");
    $("range-from").max = pageCount();
    $("range-to").max = pageCount();
    if (state.range.type === "pages") {
      $("range-from").value = state.range.from;
      $("range-to").value = state.range.to;
    }
    sectionsEl.innerHTML = "";
    for (const section of project.sections) {
      const counts = { ready: 0, stale: 0, missing: 0 };
      section.paragraphs.forEach((p) => { counts[p.status] += 1; });
      const li = document.createElement("li");
      li.className = "studio-section";
      const button = document.createElement("button");
      button.type = "button";
      button.classList.toggle("is-active", state.range.type === "section" && state.range.id === section.id);
      const title = document.createElement("span");
      title.className = "studio-section__title";
      title.textContent = section.title || "Untitled";
      const meta = document.createElement("span");
      meta.className = "studio-section__meta";
      const total = section.paragraphs.length;
      const span = sectionPages(section);
      const pages = span ? (span[0] === span[1] ? `p. ${span[0]}` : `pp. ${span[0]}–${span[1]}`) : "";
      if (total && counts.ready === total) { meta.dataset.state = "ready"; meta.textContent = `✓ ${pages}`; }
      else if (counts.stale) { meta.dataset.state = "stale"; meta.textContent = `${counts.stale} changed · ${pages}`; }
      else meta.textContent = pages;
      button.append(title, meta);
      button.addEventListener("click", () => setRange({ type: "section", id: section.id }));
      li.append(button);
      sectionsEl.append(li);
    }
  }

  // ------------------------------------------------------------- document
  function rowElement(section, p) {
    const row = document.createElement("div");
    row.className = "studio-row";
    row.dataset.pid = p.id;
    row.dataset.page = p.page;
    row.dataset.status = p.status;
    const rec = document.createElement("div");
    rec.className = "studio-rec";
    const divider = document.createElement("div");
    divider.className = "studio-row__divider";
    const edit = document.createElement("div");
    edit.className = "studio-edit";
    edit.contentEditable = "true";
    edit.dataset.pid = p.id;
    edit.textContent = p.text;
    row.append(rec, divider, edit);
    fillRecorded(row, p);
    return row;
  }

  function fillRecorded(row, p) {
    const rec = row.querySelector(".studio-rec");
    if (p.recorded_text) {
      rec.textContent = p.recorded_text;
      rec.classList.remove("is-empty");
      rec.title = p.status === "stale" ? "Recorded before your latest edits" : "";
    } else {
      rec.textContent = "Not rendered yet";
      rec.classList.add("is-empty");
      rec.title = "";
    }
    row.dataset.status = p.status;
  }

  function chapterHeader(section) {
    const header = document.createElement("div");
    header.className = "studio-chapter";
    header.dataset.sectionId = section.id;
    const h2 = document.createElement("h2");
    h2.textContent = section.title || "Untitled";
    const meta = document.createElement("div");
    meta.className = "studio-chapter__meta";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "studio-btn studio-btn--tiny";
    button.textContent = `Read this ${state.project.section_label === "pages" ? "page" : "chapter"} to me`;
    button.addEventListener("click", () => generate(true, { section_ids: [section.id] }));
    meta.append(button);
    header.append(h2, meta);
    return header;
  }

  function pageBreak(page) {
    const div = document.createElement("div");
    div.className = "studio-page-break";
    div.dataset.pageBreak = page;
    const label = document.createElement("span");
    label.textContent = `Page ${page}`;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "studio-btn studio-btn--tiny";
    button.textContent = "Read this page to me";
    button.addEventListener("click", () => generate(true, { pages: [page, page] }));
    div.append(label, button);
    return div;
  }

  function renderDoc() {
    docEl.innerHTML = "";
    diffRanges.clear();
    Object.values(hl).forEach((h) => h && h.clear());
    const showPageHeadings = state.project.section_label !== "pages";
    let lastPage = null;
    let any = false;
    for (const section of state.project.sections) {
      const chosen = section.paragraphs.filter((p) => inRange(section, p));
      if (!chosen.length && !(state.range.type === "section" && state.range.id === section.id)) continue;
      any = true;
      docEl.append(chapterHeader(section));
      if (!chosen.length) {
        // Empty chapter: give it a row so there is somewhere to type.
        const empty = { id: "", text: "", page: lastPage || 1, status: "missing", recorded_text: null };
        const row = rowElement(section, empty);
        row.dataset.sectionId = section.id;
        docEl.append(row);
      }
      for (const p of chosen) {
        if (p.page !== lastPage && (showPageHeadings || lastPage !== null)) {
          if (!(state.project.section_label === "pages")) docEl.append(pageBreak(p.page));
        }
        lastPage = p.page;
        const row = rowElement(section, p);
        row.dataset.sectionId = section.id;
        docEl.append(row);
        updateDiff(row);
      }
    }
    if (!any) {
      const empty = document.createElement("p");
      empty.className = "studio-muted studio-doc__empty";
      empty.textContent = "Nothing in this range.";
      docEl.append(empty);
    }
    updatePageIndicator();
  }

  function rowFor(pid) { return docEl.querySelector(`.studio-row[data-pid="${pid}"]`); }

  // Re-render one section's rows (after a split or merge) without touching
  // the rest of the document.
  function rerenderSection(section, focus) {
    const rows = [...docEl.querySelectorAll(`.studio-row[data-section-id="${section.id}"]`)];
    if (!rows.length) { renderDoc(); return; }
    const anchor = rows[0];
    const fragment = document.createDocumentFragment();
    for (const p of section.paragraphs.filter((x) => inRange(section, x))) {
      const row = rowElement(section, p);
      row.dataset.sectionId = section.id;
      fragment.append(row);
    }
    anchor.before(fragment);
    rows.forEach((row) => { diffRanges.delete(row.dataset.pid); row.remove(); });
    rebuildDiffHighlights();
    for (const p of section.paragraphs) { const row = rowFor(p.id); if (row) updateDiff(row); }
    if (focus) {
      const edit = rowFor(focus.pid)?.querySelector(".studio-edit");
      if (edit) { edit.focus(); placeCaret(edit, focus.offset); }
    }
  }

  // ------------------------------------------------------------ text utils
  function textPosition(el, offset) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let remaining = offset;
    let node;
    let last = null;
    while ((node = walker.nextNode())) {
      last = node;
      if (remaining <= node.length) return { node, offset: remaining };
      remaining -= node.length;
    }
    return last ? { node: last, offset: last.length } : null;
  }
  function makeRange(el, start, end) {
    const a = textPosition(el, start);
    const b = textPosition(el, end);
    if (!a || !b) return null;
    const range = document.createRange();
    try { range.setStart(a.node, a.offset); range.setEnd(b.node, b.offset); } catch (_) { return null; }
    return range;
  }
  function offsetIn(el, node, offset) {
    const range = document.createRange();
    range.selectNodeContents(el);
    try { range.setEnd(node, offset); } catch (_) { return 0; }
    return range.toString().length;
  }
  function caretOffset(el) {
    const selection = window.getSelection();
    if (!selection.rangeCount || !el.contains(selection.anchorNode)) return null;
    return offsetIn(el, selection.anchorNode, selection.anchorOffset);
  }
  function placeCaret(el, offset) {
    const pos = textPosition(el, offset);
    const range = document.createRange();
    if (pos) range.setStart(pos.node, pos.offset); else range.setStart(el, 0);
    range.collapse(true);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }
  const editText = (el) => (el.innerText || el.textContent || "").replace(/ /g, " ").replace(/\n+$/, "");

  // ------------------------------------------------------------------ diff
  function tokens(text) {
    const out = [];
    const re = /\s+|[^\s]+/g;
    let m;
    while ((m = re.exec(text))) out.push({ t: m[0], start: m.index, end: m.index + m[0].length });
    return out;
  }

  // Word-level longest-common-subsequence diff. Returns ops with offsets.
  function diffWords(oldText, newText) {
    const a = tokens(oldText);
    const b = tokens(newText);
    if (a.length * b.length > 600000) {
      return [{ type: "del", a: [0, oldText.length] }, { type: "ins", b: [0, newText.length] }];
    }
    const dp = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i -= 1) {
      for (let j = b.length - 1; j >= 0; j -= 1) {
        dp[i][j] = a[i].t === b[j].t ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const ops = [];
    let i = 0;
    let j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i].t === b[j].t) { ops.push({ type: "same", a: a[i], b: b[j] }); i += 1; j += 1; }
      else if (j >= b.length || (i < a.length && dp[i + 1][j] >= dp[i][j + 1])) { ops.push({ type: "del", tok: a[i] }); i += 1; }
      else { ops.push({ type: "ins", tok: b[j] }); j += 1; }
    }
    return ops;
  }

  function updateDiff(row) {
    const pid = row.dataset.pid;
    if (!pid || !hasHighlights) return;
    const found = findParagraph(pid);
    const recorded = found && found.p.recorded_text;
    const recEl = row.querySelector(".studio-rec");
    const editEl = row.querySelector(".studio-edit");
    const current = editText(editEl);
    const ranges = { removed: [], added: [] };
    if (recorded != null && recorded !== current) {
      for (const op of diffWords(recorded, current)) {
        if (op.type === "del" && op.tok && /\S/.test(op.tok.t)) {
          const r = makeRange(recEl, op.tok.start, op.tok.end);
          if (r) ranges.removed.push(r);
        } else if (op.type === "ins" && op.tok && /\S/.test(op.tok.t)) {
          const r = makeRange(editEl, op.tok.start, op.tok.end);
          if (r) ranges.added.push(r);
        } else if (op.type === "del" && op.a) {
          const r = makeRange(recEl, op.a[0], op.a[1]);
          if (r) ranges.removed.push(r);
        } else if (op.type === "ins" && op.b) {
          const r = makeRange(editEl, op.b[0], op.b[1]);
          if (r) ranges.added.push(r);
        }
      }
    }
    const old = diffRanges.get(pid);
    if (old) {
      old.removed.forEach((r) => hl["studio-removed"].delete(r));
      old.added.forEach((r) => hl["studio-added"].delete(r));
    }
    ranges.removed.forEach((r) => hl["studio-removed"].add(r));
    ranges.added.forEach((r) => hl["studio-added"].add(r));
    diffRanges.set(pid, ranges);
  }

  function rebuildDiffHighlights() {
    if (!hasHighlights) return;
    hl["studio-removed"].clear();
    hl["studio-added"].clear();
    for (const ranges of diffRanges.values()) {
      ranges.removed.forEach((r) => hl["studio-removed"].add(r));
      ranges.added.forEach((r) => hl["studio-added"].add(r));
    }
  }

  // --------------------------------------------------------------- editing
  docEl.addEventListener("input", (event) => {
    const edit = event.target.closest(".studio-edit");
    if (!edit) return;
    const row = edit.closest(".studio-row");
    const pid = edit.dataset.pid;
    if (!pid) { scheduleNewParagraph(row); return; }
    const found = findParagraph(pid);
    if (found) found.p.text = editText(edit);
    updateDiff(row);
    if (found && found.p.recorded_text != null) {
      row.dataset.status = found.p.text === found.p.recorded_text && found.p.status !== "missing" ? row.dataset.status : "stale";
    }
    scheduleSave(pid);
  });

  docEl.addEventListener("paste", (event) => {
    const edit = event.target.closest(".studio-edit");
    if (!edit) return;
    event.preventDefault();
    const text = (event.clipboardData || window.clipboardData).getData("text/plain").replace(/\r\n?/g, "\n");
    const parts = text.split(/\n\s*\n/);
    if (parts.length === 1) {
      document.execCommand("insertText", false, text.replace(/\n/g, " "));
      return;
    }
    // Several paragraphs: insert them as separate paragraphs.
    const offset = caretOffset(edit) ?? editText(edit).length;
    const current = editText(edit);
    const combined = current.slice(0, offset) + parts.map((p) => p.replace(/\n/g, " ")).join("\n\n") + current.slice(offset);
    replaceParagraphText(edit.dataset.pid, combined, null);
  });

  docEl.addEventListener("keydown", (event) => {
    const edit = event.target.closest(".studio-edit");
    if (!edit) return;
    const pid = edit.dataset.pid;
    if (event.key === "Enter") {
      event.preventDefault();
      if (!pid) return;
      const text = editText(edit);
      const offset = caretOffset(edit) ?? text.length;
      const before = text.slice(0, offset).trimEnd();
      const after = text.slice(offset).trimStart();
      if (!before || !after) {
        // Enter at the start or end: add an empty paragraph to type in.
        if (!after) splitParagraph(pid, text, "", true);
        return;
      }
      splitParagraph(pid, before, after, false);
    } else if (event.key === "Backspace" && pid) {
      const selection = window.getSelection();
      if (!selection.isCollapsed || caretOffset(edit) !== 0) return;
      const found = findParagraph(pid);
      if (!found || found.index === 0) return;
      event.preventDefault();
      mergeWithPrevious(found);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const text = editText(edit);
      const offset = caretOffset(edit);
      const atEdge = event.key === "ArrowDown" ? offset === text.length : offset === 0;
      if (!atEdge) return;
      const edits = [...docEl.querySelectorAll(".studio-edit")];
      const next = edits[edits.indexOf(edit) + (event.key === "ArrowDown" ? 1 : -1)];
      if (next) { event.preventDefault(); next.focus(); placeCaret(next, event.key === "ArrowDown" ? 0 : editText(next).length); }
    }
  });

  function scheduleSave(pid) {
    setSave("Editing…");
    clearTimeout(state.saveTimers.get(pid));
    state.saveTimers.set(pid, setTimeout(() => saveParagraph(pid), 650));
  }

  async function saveParagraph(pid) {
    state.saveTimers.delete(pid);
    const found = findParagraph(pid);
    if (!found) return;
    if (state.saving.has(pid)) { scheduleSave(pid); return; }
    state.saving.add(pid);
    setSave("Saving…");
    try {
      const result = await request(`/paragraphs/${pid}`, { method: "PUT", body: JSON.stringify({ text: found.p.text }) });
      applySectionResult(result, null, { rerender: !result.paragraphs.some((p) => p.id === pid) });
      setSave("Saved");
    } catch (error) {
      setSave(`Not saved: ${error.message}`);
    } finally {
      state.saving.delete(pid);
    }
  }

  function applySectionResult(result, focus, { rerender = true } = {}) {
    if (result.revision) state.revision = result.revision;
    const section = state.project.sections.find((s) => s.id === result.section_id);
    if (!section) return;
    // Keep text the author typed after this save was sent.
    const pending = new Map();
    for (const p of section.paragraphs) if (state.saveTimers.has(p.id)) pending.set(p.id, p.text);
    section.paragraphs = result.paragraphs.map((p) => (pending.has(p.id) ? { ...p, text: pending.get(p.id) } : p));
    if (rerender) rerenderSection(section, focus);
    else {
      for (const p of section.paragraphs) {
        const row = rowFor(p.id);
        if (!row) continue;
        row.dataset.status = pending.has(p.id) ? "stale" : p.status;
      }
    }
    renderSidebar();
    drawWave();
  }

  async function putSection(section, texts, focus) {
    await flushSaves();
    setSave("Saving…");
    try {
      const result = await request(`/sections/${section.id}`, {
        method: "PUT",
        body: JSON.stringify({ text: texts.filter((t) => t.trim()).join("\n\n") }),
      });
      result.section_id = section.id;
      applySectionResult(result, null, { rerender: false });
      const refreshed = state.project.sections.find((s) => s.id === section.id);
      let target = null;
      if (focus) {
        const p = refreshed.paragraphs[focus.index];
        if (p) target = { pid: p.id, offset: focus.offset };
      }
      rerenderSection(refreshed, target);
      setSave("Saved");
    } catch (error) {
      setSave(`Not saved: ${error.message}`);
    }
  }

  function splitParagraph(pid, before, after, newEmpty) {
    const found = findParagraph(pid);
    if (!found) return;
    const texts = found.section.paragraphs.map((p) => p.text);
    if (newEmpty) {
      // Empty paragraphs aren't stored; open a scratch row to type into.
      const row = rowFor(pid);
      const scratch = rowElement(found.section, { id: "", text: "", page: found.p.page, status: "missing", recorded_text: null });
      scratch.dataset.sectionId = found.section.id;
      scratch.dataset.after = pid;
      row.after(scratch);
      scratch.querySelector(".studio-edit").focus();
      return;
    }
    texts.splice(found.index, 1, before, after);
    putSection(found.section, texts, { index: found.index + 1, offset: 0 });
  }

  function mergeWithPrevious(found) {
    const texts = found.section.paragraphs.map((p) => p.text);
    const prev = texts[found.index - 1];
    const joiner = prev && !/\s$/.test(prev) ? " " : "";
    texts.splice(found.index - 1, 2, prev + joiner + texts[found.index]);
    putSection(found.section, texts, { index: found.index - 1, offset: prev.length + joiner.length });
  }

  // Typing into a scratch row (empty chapter, or after Enter at the end).
  const newParagraphTimers = new WeakMap();
  function scheduleNewParagraph(row) {
    clearTimeout(newParagraphTimers.get(row));
    newParagraphTimers.set(row, setTimeout(async () => {
      const edit = row.querySelector(".studio-edit");
      const text = editText(edit);
      if (!text.trim() || !row.isConnected) return;
      const section = state.project.sections.find((s) => s.id === row.dataset.sectionId);
      const texts = section.paragraphs.map((p) => p.text);
      const after = row.dataset.after;
      const index = after ? texts.length && section.paragraphs.findIndex((p) => p.id === after) + 1 : texts.length;
      texts.splice(index, 0, text);
      const offset = caretOffset(edit) ?? text.length;
      row.remove();
      await putSection(section, texts, { index, offset });
    }, 800));
  }

  async function replaceParagraphText(pid, text, focus) {
    const found = findParagraph(pid);
    if (!found) return;
    const texts = found.section.paragraphs.map((p) => p.text);
    texts.splice(found.index, 1, text);
    await putSection(found.section, texts, focus);
  }

  async function flushSaves() {
    const pending = [...state.saveTimers.keys()];
    for (const pid of pending) {
      clearTimeout(state.saveTimers.get(pid));
      await saveParagraph(pid);
    }
  }

  // ----------------------------------------------------------------- pages
  function updatePageIndicator() {
    $("page-total").textContent = pageCount();
    pageInput.max = pageCount();
    const box = docEl.getBoundingClientRect();
    let page = null;
    for (const row of docEl.querySelectorAll(".studio-row")) {
      const rect = row.getBoundingClientRect();
      if (rect.bottom > box.top + 8) { page = Number(row.dataset.page); break; }
    }
    if (page == null) {
      const first = docEl.querySelector(".studio-row");
      page = first ? Number(first.dataset.page) : 1;
    }
    state.currentPage = page;
    if (document.activeElement !== pageInput) pageInput.value = page;
  }

  function scrollToPage(page) {
    const rows = [...docEl.querySelectorAll(".studio-row")];
    const target = rows.find((row) => Number(row.dataset.page) >= page);
    if (!target) return false;
    const marker = docEl.querySelector(`[data-page-break="${target.dataset.page}"]`) || target;
    state.lastUserScroll = Date.now();
    docEl.scrollTo({ top: marker.offsetTop - docEl.offsetTop - 8, behavior: "smooth" });
    return Number(target.dataset.page) === page || rows.some((r) => Number(r.dataset.page) === page);
  }

  async function goToPage(page) {
    page = Math.max(1, Math.min(pageCount(), Math.round(page) || 1));
    const shown = [...docEl.querySelectorAll(".studio-row")].some((row) => Number(row.dataset.page) === page);
    if (shown) scrollToPage(page);
    else await setRange(rangeForPage(page), { focusPage: page });
    pageInput.value = page;
  }

  docEl.addEventListener("scroll", () => {
    if (docEl._ticking) return;
    docEl._ticking = true;
    requestAnimationFrame(() => { docEl._ticking = false; updatePageIndicator(); });
  }, { passive: true });
  docEl.addEventListener("wheel", () => { state.lastUserScroll = Date.now(); }, { passive: true });
  pageInput.addEventListener("change", () => goToPage(Number(pageInput.value)));
  pageInput.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); goToPage(Number(pageInput.value)); } });
  $("page-range-form").addEventListener("submit", (event) => {
    event.preventDefault();
    let from = Number($("range-from").value) || 1;
    let to = Number($("range-to").value) || from;
    if (from > to) [from, to] = [to, from];
    from = Math.max(1, Math.min(pageCount(), from));
    to = Math.max(1, Math.min(pageCount(), to));
    setRange({ type: "pages", from, to });
  });

  // ------------------------------------------------------ playback mapping
  function wordIndexAt(time) {
    const words = state.words;
    let lo = 0;
    let hi = words.length - 1;
    let found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (words[mid].start <= time) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return found;
  }

  function entryAt(time) {
    for (const entry of state.timeline.paragraphs) {
      if (entry.start != null && time >= entry.start && time <= entry.end + state.timeline.gap) return entry;
    }
    return null;
  }

  function highlightAt(time, follow = true) {
    const entry = entryAt(time);
    const pid = entry ? entry.paragraph_id : null;
    if (pid !== state.activePid) {
      if (state.activePid) rowFor(state.activePid)?.classList.remove("is-speaking");
      if (pid) rowFor(pid)?.classList.add("is-speaking");
      state.activePid = pid;
      if (entry) $("studio-now").textContent = `Page ${entry.page} · ${rangeLabel()}`;
    }
    const index = wordIndexAt(time);
    if (index === state.activeWord) return;
    state.activeWord = index;
    if (hl["studio-word"]) hl["studio-word"].clear();
    if (index < 0) return;
    const word = state.words[index];
    if (word.pid !== pid || word.char_start < 0 || time > word.end + 0.6) return;
    const rec = rowFor(word.pid)?.querySelector(".studio-rec");
    if (!rec || rec.classList.contains("is-empty")) return;
    const range = makeRange(rec, word.char_start, word.char_end);
    if (!range) return;
    if (hl["studio-word"]) hl["studio-word"].add(range);
    if (follow && followBox.checked && Date.now() - state.lastUserScroll > 2500 && !rowFor(word.pid).contains(document.activeElement)) {
      const rect = range.getBoundingClientRect();
      const box = docEl.getBoundingClientRect();
      if (rect.top < box.top + 40 || rect.bottom > box.bottom - 40) {
        docEl.scrollTo({ top: docEl.scrollTop + rect.top - box.top - box.height / 3, behavior: "smooth" });
      }
    }
  }

  function timeForPosition(pid, offset) {
    const entry = state.entries.get(pid);
    if (!entry || entry.start == null) return null;
    let best = null;
    for (const word of entry.words) {
      if (word.char_start < 0) continue;
      if (word.char_start <= offset) best = word; else break;
    }
    return best ? best.start : entry.start;
  }

  function caretFromPoint(x, y) {
    if (document.caretPositionFromPoint) {
      const pos = document.caretPositionFromPoint(x, y);
      return pos ? { node: pos.offsetNode, offset: pos.offset } : null;
    }
    if (document.caretRangeFromPoint) {
      const range = document.caretRangeFromPoint(x, y);
      return range ? { node: range.startContainer, offset: range.startOffset } : null;
    }
    return null;
  }

  // Click a word in the recording to hear it from there.
  docEl.addEventListener("click", (event) => {
    const rec = event.target.closest(".studio-rec");
    const edit = event.target.closest(".studio-edit");
    if (edit && !event.altKey) return;
    if (!rec && !edit) return;
    const selection = window.getSelection();
    if (rec && selection && !selection.isCollapsed) return;
    const row = (rec || edit).closest(".studio-row");
    const pid = row.dataset.pid;
    let time = null;
    if (rec && !rec.classList.contains("is-empty")) {
      const pos = caretFromPoint(event.clientX, event.clientY);
      time = pos ? timeForPosition(pid, offsetIn(rec, pos.node, pos.offset)) : null;
    } else if (edit) {
      time = state.entries.get(pid)?.start ?? null;
    }
    if (time == null) {
      setStatus(rowFor(pid)?.dataset.status === "missing" ? "That paragraph isn't rendered yet. Press “Read to Me”." : "That paragraph isn't in what you're listening to.");
      return;
    }
    seek(time);
    play();
  });

  // ---------------------------------------------------------------- player
  function play() { if (audio.src) audio.play().catch(() => {}); }
  function seek(time) {
    const duration = state.timeline.duration || audio.duration || 0;
    audio.currentTime = Math.max(0, Math.min(time, duration));
    state.activeWord = -2;
    state.lastUserScroll = 0;
    highlightAt(audio.currentTime);
    drawWave();
    $("studio-time-current").textContent = formatTime(audio.currentTime);
  }
  function tick() {
    if (audio.paused) return;
    highlightAt(audio.currentTime);
    drawWave();
    $("studio-time-current").textContent = formatTime(audio.currentTime);
    requestAnimationFrame(tick);
  }
  audio.addEventListener("play", () => { playBtn.textContent = "❚❚"; requestAnimationFrame(tick); });
  audio.addEventListener("pause", () => { playBtn.textContent = "▶"; drawWave(); });
  audio.addEventListener("ended", () => { playBtn.textContent = "▶"; });
  audio.addEventListener("seeked", () => { highlightAt(audio.currentTime); drawWave(); });

  async function loadAudio({ keepPosition = true } = {}) {
    const position = keepPosition ? audio.currentTime || 0 : 0;
    const wasPlaying = !audio.paused;
    const query = rangeQuery();
    const [timeline, peaks] = await Promise.all([
      request(`/timeline?${query}`),
      request(`/peaks?${query}`),
    ]);
    state.timeline = timeline;
    state.entries = new Map(timeline.paragraphs.map((p) => [p.paragraph_id, p]));
    state.words = [];
    for (const entry of timeline.paragraphs) {
      for (const word of entry.words) state.words.push({ ...word, pid: entry.paragraph_id });
    }
    state.peaks = peaks.peaks || [];
    $("studio-time-total").textContent = formatTime(timeline.duration);
    const empty = !(timeline.duration > 0);
    waveEmpty.hidden = !empty;
    canvas.style.visibility = empty ? "hidden" : "visible";
    if (!empty) {
      audio.src = `${api}/mix.wav?${query}&v=${Date.now()}`;
      audio.addEventListener("loadedmetadata", () => {
        audio.currentTime = Math.min(position, audio.duration || 0);
        if (wasPlaying) play();
      }, { once: true });
    } else {
      audio.removeAttribute("src");
      audio.load();
    }
    state.activeWord = -2;
    state.activePid = null;
    docEl.querySelectorAll(".studio-row.is-speaking").forEach((row) => row.classList.remove("is-speaking"));
    highlightAt(position, false);
    drawWave();
  }

  // -------------------------------------------------------------- waveform
  const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  function drawWave() {
    const dpr = window.devicePixelRatio || 1;
    const width = waveEl.clientWidth;
    const height = waveEl.clientHeight;
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const duration = state.timeline.duration;
    if (!(duration > 0)) return;
    const accentRgb = cssVar("--accent-rgb") || "201, 165, 76";
    const mutedRgb = cssVar("--muted-rgb") || "156, 150, 138";
    const xFor = (t) => (t / duration) * width;
    for (const entry of state.timeline.paragraphs) {
      if (entry.start == null) continue;
      const status = findParagraph(entry.paragraph_id)?.p.status || entry.status;
      if (status === "stale") {
        ctx.fillStyle = "rgba(217, 164, 65, 0.16)";
        ctx.fillRect(xFor(entry.start), 0, Math.max(1, xFor(entry.end) - xFor(entry.start)), height);
      }
      if (entry.paragraph_id === state.activePid) {
        ctx.fillStyle = `rgba(${accentRgb}, 0.10)`;
        ctx.fillRect(xFor(entry.start), 0, Math.max(1, xFor(entry.end) - xFor(entry.start)), height);
      }
      ctx.fillStyle = `rgba(${mutedRgb}, 0.25)`;
      ctx.fillRect(xFor(entry.start), 0, 1, height);
    }
    const peaks = state.peaks;
    const pairs = peaks.length / 2;
    const mid = height / 2;
    const played = xFor(audio.currentTime || 0);
    for (let x = 0; x < width && pairs > 0; x += 1) {
      const from = Math.floor((x / width) * pairs);
      const to = Math.max(from + 1, Math.floor(((x + 1) / width) * pairs));
      let lo = 0;
      let hi = 0;
      for (let i = from; i < to && i < pairs; i += 1) {
        lo = Math.min(lo, peaks[i * 2]);
        hi = Math.max(hi, peaks[i * 2 + 1]);
      }
      const top = mid - hi * mid * 0.95;
      const bottom = mid - lo * mid * 0.95;
      ctx.fillStyle = x <= played ? `rgb(${accentRgb})` : `rgba(${mutedRgb}, 0.65)`;
      ctx.fillRect(x, top, 1, Math.max(1, bottom - top));
    }
    ctx.fillStyle = cssVar("--text") || "#fff";
    ctx.fillRect(Math.round(played), 0, 2, height);
  }

  function timeFromPointer(event) {
    const rect = waveEl.getBoundingClientRect();
    return Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * (state.timeline.duration || 0);
  }
  let scrubbing = false;
  waveEl.addEventListener("pointerdown", (event) => {
    if (!(state.timeline.duration > 0)) return;
    scrubbing = true;
    waveEl.setPointerCapture(event.pointerId);
    seek(timeFromPointer(event));
  });
  waveEl.addEventListener("pointermove", (event) => { if (scrubbing) seek(timeFromPointer(event)); });
  waveEl.addEventListener("pointerup", () => { scrubbing = false; });
  waveEl.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") { seek(audio.currentTime - 2); event.preventDefault(); }
    if (event.key === "ArrowRight") { seek(audio.currentTime + 2); event.preventDefault(); }
    if (event.key === " ") { audio.paused ? play() : audio.pause(); event.preventDefault(); }
  });
  window.addEventListener("resize", drawWave);
  window.addEventListener("themechange", drawWave);

  // ------------------------------------------------------------- resizing
  const layout = (() => { try { return JSON.parse(localStorage.getItem("aa-editor-layout") || "{}"); } catch (_) { return {}; } })();
  function applyLayout() {
    if (layout.sidebar) root.style.setProperty("--sidebar-w", `${layout.sidebar}px`);
    if (layout.wave) root.style.setProperty("--wave-h", `${layout.wave}px`);
    if (layout.split) root.style.setProperty("--split", `${layout.split}%`);
  }
  applyLayout();
  root.addEventListener("pointerdown", (event) => {
    const handle = event.target.closest("[data-resize]");
    if (!handle) return;
    event.preventDefault();
    const kind = handle.dataset.resize;
    const startX = event.clientX;
    const startY = event.clientY;
    const startSidebar = $("studio-sidebar").getBoundingClientRect().width;
    const startWave = waveEl.getBoundingClientRect().height;
    const columns = $("studio-columns").getBoundingClientRect();
    handle.classList.add("is-dragging");
    document.body.classList.add("is-resizing");
    const move = (e) => {
      if (kind === "sidebar") layout.sidebar = Math.round(Math.min(480, Math.max(200, startSidebar + e.clientX - startX)));
      if (kind === "player") layout.wave = Math.round(Math.min(320, Math.max(48, startWave - (e.clientY - startY))));
      if (kind === "split") layout.split = Math.round(Math.min(80, Math.max(20, ((e.clientX - columns.left - 14) / (columns.width - 28)) * 100)));
      applyLayout();
      drawWave();
    };
    const up = () => {
      handle.classList.remove("is-dragging");
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      try { localStorage.setItem("aa-editor-layout", JSON.stringify(layout)); } catch (_) {}
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  });

  // ------------------------------------------------------------ recording
  // "Read to Me": render what's new or changed, and start playing as soon
  // as there is something to hear.
  async function generate(onlyNeeded, scope, { autoplay = true } = {}) {
    await flushSaves();
    const body = { ...(scope || rangeBody()), only_needed: onlyNeeded };
    try {
      const job = await request("/generate", { method: "POST", body: JSON.stringify(body) });
      if (job.total === 0) {
        if (autoplay && state.timeline.duration > 0) {
          setStatus("Everything here is up to date. Playing…");
          if (scope && !scope.paragraph_ids) seekToScope(scope);
          play();
        } else {
          setStatus("Everything here is up to date.");
        }
        return;
      }
      state.job = job;
      state.autoplay = autoplay;
      state.autoplayScope = scope || null;
      showJob(job);
      pollJob();
    } catch (error) {
      setStatus(`Could not start: ${error.message}`);
    }
  }

  // Start of a chapter or page within what's loaded, for playing it.
  function seekToScope(scope) {
    const entry = state.timeline.paragraphs.find((e) => {
      if (e.start == null) return false;
      if (scope.section_ids) return scope.section_ids.includes(e.section_id);
      if (scope.pages) return e.page >= scope.pages[0] && e.page <= scope.pages[1];
      return true;
    });
    if (entry) seek(entry.start);
  }

  // ------------------------------------------------------------ disk use
  const diskEl = $("studio-disk");
  const storageApi = api.replace(/\/projects\/[^/]+$/, "");
  const fmtSize = (bytes) => {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let value = Number(bytes) || 0;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
    return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
  };
  let diskTimer = null;
  async function refreshDisk() {
    if (!diskEl) return;
    try {
      const info = await request("/storage");
      diskEl.innerHTML = "";
      diskEl.append("On disk: ");
      const total = document.createElement("b");
      total.textContent = fmtSize(info.total);
      diskEl.append(total);
      if (info.exports) diskEl.append(` (exports ${fmtSize(info.exports)})`);
      const open = document.createElement("button");
      open.type = "button";
      open.textContent = "Open folder";
      open.addEventListener("click", async () => {
        const response = await fetch(`${storageApi}/storage/open`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: "project", project_id: root.dataset.projectId }),
        });
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          setStatus(data.error || "Couldn't open the folder.");
        }
      });
      diskEl.append(open);
    } catch (_) { /* not important */ }
  }
  function refreshDiskSoon() {
    clearTimeout(diskTimer);
    diskTimer = setTimeout(refreshDisk, 1500);
  }

  let renderLoader = null;
  function showRenderProgress(job, active) {
    const box = $("studio-render-progress");
    if (!box || !window.aaLoader) return;
    if (!active) {
      if (renderLoader) { renderLoader.remove(); renderLoader = null; }
      box.hidden = true;
      return;
    }
    if (!renderLoader) renderLoader = window.aaLoader.mount(box, { size: "small" });
    box.hidden = false;
    const total = job.total || 0;
    if (job.status === "queued" || !job.done) {
      renderLoader.set({
        title: "Rendering to recreate the recording",
        detail: job.status === "queued" ? "Getting ready" : "Warming up the voice",
        progress: null,
      });
    } else {
      renderLoader.set({
        title: "Rendering to recreate the recording",
        detail: `${job.done} of ${plural(total, "paragraph")}`,
        progress: total ? job.done / total : null,
      });
    }
  }

  function showJob(job) {
    const active = job.status === "queued" || job.status === "running";
    $("studio-stop").hidden = !active;
    root.classList.toggle("is-rendering", active);
    showRenderProgress(job, active);
    refreshDiskSoon();
    const listen = audio.paused ? " Press ▶ to listen while it works." : "";
    if (job.status === "queued") setStatus(`Rendering to recreate the recording… getting ready (${plural(job.total, "paragraph")}).`);
    else if (job.status === "running" && job.done === 0) setStatus(`Rendering to recreate the recording… warming up the voice (${plural(job.total, "paragraph")}).`);
    else if (job.status === "running") setStatus(`Rendering to recreate the recording… ${job.done} of ${job.total} paragraphs.${listen}`);
    else if (job.status === "done") setStatus(`Ready: ${plural(job.done, "paragraph")} rendered.${audio.paused ? " Press ▶ to listen." : ""}`);
    else if (job.status === "failed") setStatus(`Rendering failed: ${job.error}`);
    else if (job.status === "cancelled") setStatus("Rendering stopped.");
  }

  function pollJob() {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(async () => {
      if (!state.job) return;
      let job;
      try { job = await request(`/jobs/${state.job.id}`); } catch (_) { pollJob(); return; }
      const progressed = job.done !== state.job.done;
      state.job = job;
      const finished = ["done", "failed", "cancelled"].includes(job.status);
      if (finished) state.job = null;
      if (progressed && state.autoplay && job.done > 0) {
        // First audio is ready: start reading.
        state.autoplay = false;
        await refreshProject();
        await loadAudio({ keepPosition: false });
        await whenLoaded();
        if (state.autoplayScope && !state.autoplayScope.paragraph_ids) seekToScope(state.autoplayScope);
        play();
      } else if (finished || (progressed && audio.paused)) {
        await refreshProject();
        await loadAudio();
      } else if (progressed) {
        await refreshProject();
        state.pendingAudio = true; // picked up when playback reaches the end
      }
      showJob(job);
      if (!finished) pollJob();
      else if (state.pendingAudio && !audio.paused) { state.pendingAudio = false; await loadAudio(); }
    }, 1200);
  }

  function whenLoaded() {
    return new Promise((resolve) => {
      if (!audio.src || audio.readyState >= 1) { resolve(); return; }
      audio.addEventListener("loadedmetadata", () => setTimeout(resolve, 0), { once: true });
      setTimeout(resolve, 4000);
    });
  }

  // Playing while rendering: when playback reaches the end of what's ready,
  // load the newly rendered paragraphs and keep going.
  audio.addEventListener("ended", async () => {
    if (!(state.pendingAudio || state.job)) return;
    state.pendingAudio = false;
    const position = audio.currentTime;
    await loadAudio();
    await whenLoaded();
    if (state.timeline.duration > position + 0.2) { seek(position); play(); }
  });

  async function stopRecording() {
    if (!state.job) return;
    try {
      const job = await request(`/jobs/${state.job.id}/cancel`, { method: "POST" });
      showJob(job);
      setStatus("Stopping after the current paragraph…");
    } catch (error) {
      setStatus(`Could not stop: ${error.message}`);
    }
  }

  // Notice changes made somewhere else: another window, the assistant, or an
  // outside agent connected through MCP. Cheap to ask, so ask every few
  // seconds while the page is visible.
  async function checkForOutsideChanges() {
    if (document.visibilityState !== "visible" || !state.project) return;
    let info;
    try { info = await request("/version"); } catch (_) { return; }
    if (info.job && !state.job) {
      state.job = info.job;
      showJob(info.job);
      pollJob();
    }
    if (state.job) return; // the recording poll keeps the page up to date
    if (!info.revision || info.revision === state.revision) return;
    // Wait until our own edits are saved, then catch up.
    if (state.saveTimers.size || state.saving.size) return;
    await refreshProject({ reloadAudio: true });
  }
  setInterval(checkForOutsideChanges, 3000);

  // Bring the page up to date with the server without disturbing what's
  // being typed: statuses, recorded text, and edits made elsewhere.
  const shape = (project) => project.sections.map((s) => `${s.id}:${s.paragraphs.map((p) => p.id).join(",")}`).join("|");
  const recordings = (project) => project.sections.map((s) => s.paragraphs.map((p) => `${p.id}=${p.recorded_text ?? ""}`).join("\n")).join("\n");

  async function refreshProject({ reloadAudio = false } = {}) {
    const fresh = await request("");
    const typing = new Map();
    for (const { p } of allParagraphs()) if (state.saveTimers.has(p.id) || state.saving.has(p.id)) typing.set(p.id, p.text);
    const structural = shape(fresh) !== shape(state.project) || fresh.page_count !== state.project.page_count;
    const audioChanged = recordings(fresh) !== recordings(state.project);
    const focused = document.activeElement && document.activeElement.closest ? document.activeElement.closest(".studio-edit") : null;
    const focusPid = focused ? focused.dataset.pid : null;
    const caret = focused ? caretOffset(focused) : null;
    state.project = fresh;
    state.revision = fresh.revision || state.revision;
    for (const { p } of allParagraphs()) if (typing.has(p.id)) p.text = typing.get(p.id);
    if (structural && !typing.size) {
      if (state.range.type === "section" && !fresh.sections.some((s) => s.id === state.range.id)) state.range = defaultRange();
      const scroll = docEl.scrollTop;
      renderDoc();
      docEl.scrollTop = scroll;
      $("range-label").textContent = rangeLabel();
      if (focusPid) {
        const edit = rowFor(focusPid)?.querySelector(".studio-edit");
        if (edit) { edit.focus(); placeCaret(edit, Math.min(caret ?? 0, editText(edit).length)); }
      }
    } else {
      for (const { p } of allParagraphs()) {
        const row = rowFor(p.id);
        if (!row) continue;
        const edit = row.querySelector(".studio-edit");
        if (!typing.has(p.id) && editText(edit) !== p.text) {
          edit.textContent = p.text;
          if (edit === focused) placeCaret(edit, Math.min(caret ?? 0, p.text.length));
        }
        fillRecorded(row, p);
        if (typing.has(p.id)) row.dataset.status = "stale";
        updateDiff(row);
      }
    }
    renderSidebar();
    if (reloadAudio && (audioChanged || structural)) await loadAudio();
    else drawWave();
  }

  // ----------------------------------------------------------------- voice
  const voiceProvider = $("voice-provider");
  const voiceLanguage = $("voice-language");
  const voiceName = $("voice-name");
  const voiceSpeed = $("voice-speed");
  const voiceGpu = $("voice-gpu");
  const voiceLists = JSON.parse(voiceName.dataset.voices || "{}");

  const playerVoice = $("player-voice");
  const ACCENTS = { a: "American", b: "British", e: "Spanish", f: "French", h: "Hindi", i: "Italian", j: "Japanese", p: "Portuguese", z: "Mandarin" };
  // "af_heart" -> "Heart · American female"; other names are shown as they are.
  function voiceLabel(name) {
    const m = /^([a-z])([fm])_(.+)$/.exec(name || "");
    if (!m || !ACCENTS[m[1]]) return name;
    const nice = m[3].replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    return `${nice} · ${ACCENTS[m[1]]} ${m[2] === "f" ? "female" : "male"}`;
  }
  function fillVoices(provider, selected) {
    const voices = voiceLists[provider] || [];
    const list = voices.length ? voices.slice() : [];
    if (selected && !list.includes(selected)) list.unshift(selected);
    for (const select of [voiceName, playerVoice]) {
      select.innerHTML = "";
      for (const name of list) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = voiceLabel(name);
        select.append(option);
      }
      select.value = selected || list[0] || "";
    }
  }
  function showVoice(voice) {
    voiceProvider.value = voice.tts_provider;
    voiceLanguage.value = voice.language;
    fillVoices(voice.tts_provider, voice.voice);
    voiceSpeed.value = voice.speed;
    $("voice-speed-value").textContent = `${Number(voice.speed).toFixed(2)}×`;
    voiceGpu.checked = !!voice.use_gpu;
  }
  async function saveVoice() {
    try {
      await request("/voice", {
        method: "PUT",
        body: JSON.stringify({
          tts_provider: voiceProvider.value,
          language: voiceLanguage.value,
          voice: voiceName.value,
          speed: Number(voiceSpeed.value),
          use_gpu: voiceGpu.checked,
        }),
      });
      await refreshProject();
      drawWave();
      return true;
    } catch (error) {
      setStatus(`Voice not saved: ${error.message}`);
      return false;
    }
  }
  voiceProvider.addEventListener("change", () => { fillVoices(voiceProvider.value, null); saveVoice(); });
  voiceLanguage.addEventListener("change", saveVoice);
  voiceName.addEventListener("change", () => { playerVoice.value = voiceName.value; saveVoice().then(voiceChanged); });
  playerVoice.addEventListener("change", () => { voiceName.value = playerVoice.value; saveVoice().then(voiceChanged); });
  function voiceChanged(ok) {
    if (ok) setStatus(`Voice set to ${voiceLabel(voiceName.value)}. Press “Read to Me” to hear it.`);
  }

  // Playback speed: changes how fast the audio plays, without re-rendering.
  const playerRate = $("player-rate");
  function applyRate() {
    const rate = Number(playerRate.value) || 1;
    audio.defaultPlaybackRate = rate;
    audio.playbackRate = rate;
    audio.preservesPitch = true;
  }
  try {
    const savedRate = localStorage.getItem("aa-playback-rate");
    if (savedRate && [...playerRate.options].some((o) => o.value === savedRate)) playerRate.value = savedRate;
  } catch (_) {}
  playerRate.addEventListener("change", () => {
    applyRate();
    try { localStorage.setItem("aa-playback-rate", playerRate.value); } catch (_) {}
  });
  audio.addEventListener("loadedmetadata", applyRate);
  audio.addEventListener("play", applyRate);
  applyRate();
  voiceSpeed.addEventListener("input", () => { $("voice-speed-value").textContent = `${Number(voiceSpeed.value).toFixed(2)}×`; });
  voiceSpeed.addEventListener("change", saveVoice);
  voiceGpu.addEventListener("change", saveVoice);

  // ---------------------------------------------------------------- export
  const exportEl = $("studio-export");
  const exportScope = $("export-scope");
  const exportNote = $("export-note");
  function exportQuery() { return exportScope.value === "all" ? "" : rangeQuery(); }
  function updateExportNote() {
    let missing = 0;
    let stale = 0;
    for (const { section, p } of allParagraphs()) {
      if (exportScope.value !== "all" && !inRange(section, p)) continue;
      if (p.status === "missing") missing += 1;
      if (p.status === "stale") stale += 1;
    }
    const notes = [];
    if (missing) notes.push(`${plural(missing, "paragraph")} not rendered yet will be left out`);
    if (stale) notes.push(`${plural(stale, "edited paragraph")} still ${stale === 1 ? "has its" : "have their"} old recording`);
    exportNote.textContent = notes.length ? `Audio: ${notes.join("; ")}. Press “Read to Me” first to include them.` : "";
  }
  async function runExport(kind, format) {
    await flushSaves();
    exportNote.textContent = kind === "audio" ? "Preparing audio…" : "Preparing document…";
    try {
      const response = await fetch(`${api}/export/${kind}?format=${format}&${exportQuery()}`);
      if (!response.ok) {
        let message = response.statusText;
        try { message = (await response.json()).error || message; } catch (_) {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      const plain = disposition.match(/filename="?([^";]+)"?/i);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = encoded ? decodeURIComponent(encoded[1]) : plain ? plain[1] : `export.${format}`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
      updateExportNote();
    } catch (error) {
      exportNote.textContent = `Export failed: ${error.message}`;
    }
  }
  exportEl.addEventListener("toggle", () => { if (exportEl.open) updateExportNote(); });
  exportScope.addEventListener("change", updateExportNote);
  exportEl.addEventListener("click", (event) => {
    const button = event.target.closest("[data-export]");
    if (button) Promise.resolve(runExport(button.dataset.export, button.dataset.format)).finally(refreshDiskSoon);
  });
  document.addEventListener("click", (event) => {
    if (event.isTrusted && exportEl.open && !exportEl.contains(event.target)) exportEl.open = false;
  });

  // ------------------------------------------------------------- assistant
  const assistantEl = $("studio-assistant");
  const assistantToggle = $("studio-assistant-toggle");
  const assistantStatus = $("assistant-status");
  const assistantResults = $("assistant-results");
  const assistantInstruction = $("assistant-instruction");
  let lastSelected = [];

  function captureSelection() {
    const selection = window.getSelection();
    if (!selection.rangeCount || !docEl.contains(selection.anchorNode)) return;
    const range = selection.getRangeAt(0);
    const ids = [...docEl.querySelectorAll(".studio-edit[data-pid]")]
      .filter((el) => el.dataset.pid && range.intersectsNode(el))
      .map((el) => el.dataset.pid);
    if (ids.length) lastSelected = ids;
  }
  document.addEventListener("selectionchange", captureSelection);
  docEl.addEventListener("mouseup", () => setTimeout(captureSelection, 0));
  docEl.addEventListener("keyup", captureSelection);
  docEl.addEventListener("focusout", captureSelection);
  assistantEl.addEventListener("pointerdown", captureSelection, true);

  async function toggleAssistant() {
    const open = assistantEl.hidden;
    assistantEl.hidden = !open;
    root.classList.toggle("has-assistant", open);
    assistantToggle.setAttribute("aria-expanded", String(open));
    drawWave();
    if (!open) return;
    assistantInstruction.focus();
    try {
      const status = await (await fetch(`${editorBase}/assistant/status`)).json();
      const modelLine = $("assistant-model");
      if (status.configured) {
        modelLine.textContent = "Using ";
        const strong = document.createElement("strong");
        strong.textContent = status.model;
        modelLine.append(strong, document.createTextNode(". Change it under Settings › LLM."));
      } else {
        modelLine.innerHTML = 'No AI model set up yet. Add an address, API key and model under <a class="studio-link" href="/settings/">Settings › LLM</a>. Local models (Ollama, LM Studio) and cloud APIs (OpenAI, Claude, OpenRouter) all work.';
      }
    } catch (_) {}
  }

  function renderSuggestionDiff(container, oldText, newText) {
    for (const op of diffWords(oldText, newText)) {
      if (op.type === "same") container.append(document.createTextNode(op.b.t));
      else {
        const el = document.createElement(op.type);
        el.textContent = op.tok ? op.tok.t : (op.type === "del" ? oldText : newText);
        container.append(el);
      }
    }
  }

  async function askAssistant() {
    const instruction = assistantInstruction.value.trim();
    if (!instruction) { assistantStatus.textContent = "Type an instruction first."; return; }
    const scope = document.querySelector('input[name="assistant-scope"]:checked').value;
    const payload = { instruction };
    if (scope === "selection") {
      captureSelection();
      const shown = new Set([...docEl.querySelectorAll(".studio-edit[data-pid]")].map((el) => el.dataset.pid));
      let ids = lastSelected.filter((id) => shown.has(id));
      if (!ids.length && state.activePid && shown.has(state.activePid)) ids = [state.activePid];
      if (!ids.length) { assistantStatus.textContent = "Select some text or click in a paragraph on the right first."; return; }
      payload.paragraph_ids = ids;
    } else {
      Object.assign(payload, rangeBody());
    }
    await flushSaves();
    assistantStatus.textContent = "Thinking…";
    assistantResults.innerHTML = "";
    try {
      showSuggestions(await request("/assistant", { method: "POST", body: JSON.stringify(payload) }));
    } catch (error) {
      assistantStatus.textContent = error.message;
    }
  }

  function showSuggestions(result) {
    assistantResults.innerHTML = "";
    const count = result.edits.length;
    assistantStatus.textContent = count ? `${plural(count, "suggested edit")}. Review each one, or accept them all.` : "No changes suggested.";
    if (result.summary) {
      const summary = document.createElement("p");
      summary.className = "studio-assistant__summary studio-muted";
      summary.textContent = result.summary;
      assistantResults.append(summary);
    }
    if (count > 1) {
      const all = document.createElement("button");
      all.type = "button";
      all.className = "studio-btn";
      all.textContent = "Accept all";
      all.addEventListener("click", async () => {
        for (const card of assistantResults.querySelectorAll(".studio-suggestion:not([data-state])")) await acceptSuggestion(card, false);
        if ($("assistant-autogen").checked) generate(true, null, { autoplay: false });
      });
      assistantResults.append(all);
    }
    for (const edit of result.edits) {
      const card = document.createElement("div");
      card.className = "studio-suggestion";
      card._edit = edit;
      const diff = document.createElement("div");
      diff.className = "studio-suggestion__diff";
      if (edit.new_text) renderSuggestionDiff(diff, edit.old_text, edit.new_text);
      else {
        const del = document.createElement("del");
        del.textContent = edit.old_text;
        diff.append(del, document.createTextNode(" (delete paragraph)"));
      }
      const buttons = document.createElement("div");
      buttons.className = "studio-suggestion__buttons";
      const accept = document.createElement("button");
      accept.type = "button";
      accept.className = "studio-btn studio-btn--primary";
      accept.textContent = "Accept";
      accept.addEventListener("click", () => acceptSuggestion(card, true));
      const reject = document.createElement("button");
      reject.type = "button";
      reject.className = "studio-btn";
      reject.textContent = "Reject";
      reject.addEventListener("click", () => { card.dataset.state = "rejected"; buttons.remove(); });
      const goto = document.createElement("button");
      goto.type = "button";
      goto.className = "studio-link studio-suggestion__goto";
      goto.textContent = "Show in text";
      goto.addEventListener("click", () => rowFor(edit.paragraph_id)?.scrollIntoView({ behavior: "smooth", block: "center" }));
      buttons.append(accept, reject, goto);
      card.append(diff, buttons);
      assistantResults.append(card);
    }
  }

  async function acceptSuggestion(card, record) {
    const edit = card._edit;
    try {
      const result = await request(`/paragraphs/${edit.paragraph_id}`, {
        method: "PUT",
        body: JSON.stringify({ text: edit.new_text, expected_text: edit.old_text }),
      });
      applySectionResult(result, null, { rerender: true });
      card.dataset.state = "accepted";
      card.querySelector(".studio-suggestion__buttons")?.querySelectorAll(".studio-btn").forEach((b) => b.remove());
      if (record && $("assistant-autogen").checked) generate(true, { paragraph_ids: result.paragraphs.filter((p) => p.status !== "ready").map((p) => p.id) }, { autoplay: false });
    } catch (error) {
      assistantStatus.textContent = `Couldn't apply that edit: ${error.message}`;
    }
  }

  // --------------------------------------------------------------- actions
  root.addEventListener("click", (event) => {
    const rangeButton = event.target.closest("[data-range]");
    if (rangeButton) { setRange({ type: rangeButton.dataset.range }); return; }
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "play") audio.paused ? play() : audio.pause();
    else if (action === "back") seek(audio.currentTime - 5);
    else if (action === "forward") seek(audio.currentTime + 5);
    else if (action === "generate") generate(true);
    else if (action === "regenerate-all") generate(false);
    else if (action === "prev-page") goToPage(state.currentPage - 1);
    else if (action === "next-page") goToPage(state.currentPage + 1);
    else if (action === "toggle-assistant") toggleAssistant();
    else if (action === "assistant-ask") askAssistant();
    else if (action === "stop") stopRecording();
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    if (event.code === "Space") { event.preventDefault(); audio.paused ? play() : audio.pause(); }
    else if (event.key === "ArrowLeft" && event.altKey) { event.preventDefault(); seek(audio.currentTime - 5); }
    else if (event.key === "ArrowRight" && event.altKey) { event.preventDefault(); seek(audio.currentTime + 5); }
  });

  window.addEventListener("beforeunload", (event) => {
    if (state.saveTimers.size || state.saving.size) { event.preventDefault(); event.returnValue = ""; }
  });

  async function init() {
    try {
      state.project = await request("");
    } catch (error) {
      docEl.textContent = `Could not load the document: ${error.message}`;
      return;
    }
    state.revision = state.project.revision || null;
    showVoice(state.project.voice);
    refreshDisk();
    await setRange(defaultRange());
    try {
      const running = (await request("/jobs")).jobs.find((j) => j.status === "running" || j.status === "queued");
      if (running) { state.job = running; showJob(running); pollJob(); }
    } catch (_) {}
  }

  init();
})();
