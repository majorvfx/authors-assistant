// Editor: plain-text manuscript editor with a waveform timeline and
// spoken-word highlighting. Talks to the /editor/api JSON endpoints.
(() => {
  "use strict";

  const root = document.getElementById("studio");
  if (!root) return;

  const api = root.dataset.apiBase; // /editor/api/projects/<id>
  const $ = (id) => document.getElementById(id);
  const editorEl = $("studio-editor");
  const sectionsEl = $("studio-sections");
  const audio = $("studio-audio");
  const canvas = $("studio-wave-canvas");
  const waveEl = $("studio-wave");
  const waveEmpty = $("studio-wave-empty");
  const statusEl = $("studio-status");
  const saveEl = $("studio-save");
  const playBtn = $("studio-play");
  const followBox = $("studio-follow");

  const supportsHighlights = typeof CSS !== "undefined" && CSS.highlights && typeof Highlight !== "undefined";
  const wordHighlight = supportsHighlights ? new Highlight() : null;
  if (wordHighlight) CSS.highlights.set("studio-word", wordHighlight);

  const state = {
    project: null,
    selected: new Set(),
    timeline: { duration: 0, paragraphs: [] },
    words: [], // flat list: {start, end, char_start, char_end, pid}
    paragraphsById: new Map(), // pid -> timeline entry
    peaks: [],
    job: null,
    pollTimer: null,
    saveTimers: new Map(), // section id -> timeout
    savingSections: new Set(),
    activePid: null,
    activeWord: -1,
    lastUserScroll: 0,
    mixVersion: 0,
  };

  // ------------------------------------------------------------------ utils
  async function request(path, options = {}) {
    const response = await fetch(api + path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!response.ok) {
      let message = response.statusText;
      try {
        const data = await response.json();
        message = data.error || message;
      } catch (_) {}
      throw new Error(message);
    }
    return response.json();
  }

  const formatTime = (seconds) => {
    if (!isFinite(seconds) || seconds < 0) seconds = 0;
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    const mm = h ? String(m).padStart(2, "0") : String(m);
    return (h ? `${h}:` : "") + `${mm}:${String(s).padStart(2, "0")}`;
  };

  const setStatus = (text) => { statusEl.textContent = text || ""; };
  const setSave = (text) => { saveEl.textContent = text || ""; };
  const selectedIds = () => state.project.sections.filter((s) => state.selected.has(s.id)).map((s) => s.id);
  const sectionsQuery = () => `sections=${encodeURIComponent(selectedIds().join(","))}`;

  // --------------------------------------------------------------- sidebar
  function renderSidebar() {
    sectionsEl.innerHTML = "";
    for (const section of state.project.sections) {
      const counts = { ready: 0, stale: 0, missing: 0 };
      section.paragraphs.forEach((p) => { counts[p.status] += 1; });
      const li = document.createElement("li");
      li.className = "studio-section";
      li.dataset.sectionId = section.id;
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = state.selected.has(section.id);
      box.addEventListener("change", () => {
        if (box.checked) state.selected.add(section.id); else state.selected.delete(section.id);
        onSelectionChanged();
      });
      const name = document.createElement("span");
      name.className = "studio-section__title";
      name.textContent = section.title || "Untitled";
      const badge = document.createElement("span");
      badge.className = "studio-section__badge";
      const total = section.paragraphs.length;
      if (total && counts.ready === total) { badge.textContent = "✓"; badge.title = "All audio up to date"; badge.dataset.state = "ready"; }
      else if (counts.stale) { badge.textContent = `${counts.stale} changed`; badge.dataset.state = "stale"; }
      else if (counts.ready) { badge.textContent = `${counts.ready}/${total}`; badge.dataset.state = "partial"; }
      else { badge.textContent = ""; }
      label.append(box, name, badge);
      li.append(label);
      name.addEventListener("dblclick", (event) => {
        event.preventDefault();
        const target = editorEl.querySelector(`[data-section-id="${section.id}"]`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      sectionsEl.append(li);
    }
  }

  // ---------------------------------------------------------------- editor
  function paragraphElement(paragraph) {
    const p = document.createElement("p");
    p.dataset.pid = paragraph.id;
    p.dataset.status = paragraph.status;
    p.textContent = paragraph.text;
    return p;
  }

  function renderEditor() {
    editorEl.innerHTML = "";
    const ids = selectedIds();
    if (!ids.length) {
      const hint = document.createElement("p");
      hint.className = "studio-muted";
      hint.textContent = `Select one or more ${state.project.section_label} on the left.`;
      editorEl.append(hint);
      return;
    }
    for (const section of state.project.sections) {
      if (!state.selected.has(section.id)) continue;
      const wrap = document.createElement("article");
      wrap.className = "studio-doc-section";
      wrap.dataset.sectionId = section.id;
      const heading = document.createElement("h2");
      heading.className = "studio-doc-section__title";
      heading.textContent = section.title || "Untitled";
      // Chapters usually start with their own heading text; don't show it twice.
      const firstText = section.paragraphs[0]?.text?.trim();
      if (firstText && firstText === (section.title || "").trim()) heading.hidden = true;
      const body = document.createElement("div");
      body.className = "studio-doc-section__body";
      body.contentEditable = "true";
      body.dataset.sectionId = section.id;
      if (!section.paragraphs.length) body.append(document.createElement("p"));
      section.paragraphs.forEach((p) => body.append(paragraphElement(p)));
      body.addEventListener("input", () => scheduleSave(section.id));
      body.addEventListener("paste", onPaste);
      body.addEventListener("keydown", onEditorKeydown);
      wrap.append(heading, body);
      editorEl.append(wrap);
    }
  }

  function onPaste(event) {
    event.preventDefault();
    const text = (event.clipboardData || window.clipboardData).getData("text/plain");
    // Blank lines in pasted text become separate paragraphs.
    const parts = text.replace(/\r\n?/g, "\n").split(/\n\s*\n/);
    parts.forEach((part, index) => {
      if (index) document.execCommand("insertParagraph");
      document.execCommand("insertText", false, part.replace(/\n/g, " "));
    });
  }

  function onEditorKeydown(event) {
    if (event.key === "Enter" && event.shiftKey) {
      // Keep paragraphs as plain text: Shift+Enter behaves like Enter.
      event.preventDefault();
      document.execCommand("insertParagraph");
    }
  }

  function readSectionText(body) {
    const blocks = [];
    body.childNodes.forEach((node) => {
      const text = (node.nodeType === Node.TEXT_NODE ? node.textContent : node.innerText || node.textContent || "")
        .replace(/ /g, " ")
        .trim();
      blocks.push({ node, text });
    });
    return blocks;
  }

  function scheduleSave(sectionId) {
    setSave("Editing…");
    clearTimeout(state.saveTimers.get(sectionId));
    state.saveTimers.set(sectionId, setTimeout(() => saveSection(sectionId), 700));
  }

  async function saveSection(sectionId) {
    const body = editorEl.querySelector(`.studio-doc-section__body[data-section-id="${sectionId}"]`);
    if (!body) return;
    if (state.savingSections.has(sectionId)) {
      scheduleSave(sectionId);
      return;
    }
    state.savingSections.add(sectionId);
    const blocks = readSectionText(body);
    const text = blocks.filter((b) => b.text).map((b) => b.text).join("\n\n");
    setSave("Saving…");
    try {
      const result = await request(`/sections/${sectionId}`, {
        method: "PUT",
        body: JSON.stringify({ text }),
      });
      const section = state.project.sections.find((s) => s.id === sectionId);
      section.paragraphs = result.paragraphs;
      applyParagraphIds(body, result.paragraphs);
      renderSidebar();
      drawWave();
      setSave("Saved");
    } catch (error) {
      setSave(`Not saved: ${error.message}`);
    } finally {
      state.savingSections.delete(sectionId);
    }
  }

  // Line the saved paragraphs up with the editor's blocks without
  // re-rendering, so the cursor stays where it is.
  function applyParagraphIds(body, paragraphs) {
    const blocks = readSectionText(body).filter((b) => b.text);
    const textNodes = blocks.some((b) => b.node.nodeType !== Node.ELEMENT_NODE);
    if (blocks.length !== paragraphs.length || textNodes) {
      const caret = saveCaret(body);
      body.innerHTML = "";
      paragraphs.forEach((p) => body.append(paragraphElement(p)));
      restoreCaret(body, caret);
      return;
    }
    blocks.forEach((block, index) => {
      block.node.dataset.pid = paragraphs[index].id;
      block.node.dataset.status = paragraphs[index].status;
    });
  }

  function saveCaret(body) {
    const selection = window.getSelection();
    if (!selection.rangeCount || !body.contains(selection.anchorNode)) return null;
    const range = document.createRange();
    range.selectNodeContents(body);
    range.setEnd(selection.anchorNode, selection.anchorOffset);
    return range.toString().length;
  }

  function restoreCaret(body, offset) {
    if (offset == null) return;
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    let remaining = offset;
    let node;
    while ((node = walker.nextNode())) {
      if (remaining <= node.length) {
        const range = document.createRange();
        range.setStart(node, remaining);
        range.collapse(true);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        return;
      }
      remaining -= node.length;
    }
  }

  // ------------------------------------------------------ text <-> timeline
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

  function offsetInElement(el, node, offset) {
    const range = document.createRange();
    range.selectNodeContents(el);
    range.setEnd(node, offset);
    return range.toString().length;
  }

  function paragraphEl(pid) {
    return editorEl.querySelector(`p[data-pid="${pid}"]`);
  }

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

  function paragraphAt(time) {
    for (const entry of state.timeline.paragraphs) {
      if (entry.start != null && time >= entry.start && time <= entry.end + state.timeline.gap) return entry;
    }
    return null;
  }

  function highlightAt(time) {
    const entry = paragraphAt(time);
    const pid = entry ? entry.paragraph_id : null;
    if (pid !== state.activePid) {
      if (state.activePid) paragraphEl(state.activePid)?.classList.remove("is-speaking");
      if (pid) paragraphEl(pid)?.classList.add("is-speaking");
      state.activePid = pid;
    }
    const index = wordIndexAt(time);
    if (index === state.activeWord) return;
    state.activeWord = index;
    if (wordHighlight) wordHighlight.clear();
    if (index < 0) return;
    const word = state.words[index];
    if (word.pid !== pid || word.char_start < 0 || time > word.end + 0.6) return;
    const el = paragraphEl(word.pid);
    if (!el || el.dataset.status === "stale") return; // text changed; offsets may be wrong
    const start = textPosition(el, word.char_start);
    const end = textPosition(el, word.char_end);
    if (!start || !end) return;
    const range = document.createRange();
    try {
      range.setStart(start.node, start.offset);
      range.setEnd(end.node, end.offset);
    } catch (_) {
      return;
    }
    if (wordHighlight) wordHighlight.add(range);
    if (followBox.checked && Date.now() - state.lastUserScroll > 2500) {
      const rect = range.getBoundingClientRect();
      const box = editorEl.getBoundingClientRect();
      if (rect.top < box.top + 40 || rect.bottom > box.bottom - 40) {
        editorEl.scrollTo({ top: editorEl.scrollTop + rect.top - box.top - box.height / 3, behavior: "smooth" });
      }
    }
  }

  function timeForTextPosition(el, offset) {
    const pid = el.dataset.pid;
    const entry = state.paragraphsById.get(pid);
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

  editorEl.addEventListener("click", (event) => {
    if (!(event.altKey || !audio.paused)) return;
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed) return;
    const pos = caretFromPoint(event.clientX, event.clientY);
    if (!pos) return;
    const el = (pos.node.nodeType === Node.ELEMENT_NODE ? pos.node : pos.node.parentElement)?.closest("p[data-pid]");
    if (!el) return;
    const time = timeForTextPosition(el, offsetInElement(el, pos.node, pos.offset));
    if (time == null) {
      setStatus("That paragraph has no audio yet.");
      return;
    }
    seek(time);
    if (event.altKey && audio.paused) play();
  });

  editorEl.addEventListener("wheel", () => { state.lastUserScroll = Date.now(); }, { passive: true });

  function playFromCursor() {
    const selection = window.getSelection();
    if (!selection.rangeCount) return;
    const node = selection.anchorNode;
    const el = (node && (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement))?.closest("p[data-pid]");
    if (!el) { setStatus("Click in the text first."); return; }
    const time = timeForTextPosition(el, offsetInElement(el, node, selection.anchorOffset));
    if (time == null) { setStatus("That paragraph has no audio yet."); return; }
    seek(time);
    play();
  }

  // --------------------------------------------------------------- player
  function play() {
    if (!audio.src) return;
    audio.play().catch(() => {});
  }

  function seek(time) {
    const duration = state.timeline.duration || audio.duration || 0;
    audio.currentTime = Math.max(0, Math.min(time, duration));
    state.activeWord = -2;
    highlightAt(audio.currentTime);
    drawWave();
    $("studio-time-current").textContent = formatTime(audio.currentTime);
  }

  function tick() {
    if (!audio.paused) {
      highlightAt(audio.currentTime);
      drawWave();
      $("studio-time-current").textContent = formatTime(audio.currentTime);
      requestAnimationFrame(tick);
    }
  }

  audio.addEventListener("play", () => { playBtn.textContent = "❚❚"; requestAnimationFrame(tick); });
  audio.addEventListener("pause", () => { playBtn.textContent = "▶"; drawWave(); });
  audio.addEventListener("ended", () => { playBtn.textContent = "▶"; });
  audio.addEventListener("seeked", () => { highlightAt(audio.currentTime); drawWave(); });

  async function loadAudio({ keepPosition = true } = {}) {
    const position = keepPosition ? audio.currentTime || 0 : 0;
    const wasPlaying = !audio.paused;
    const ids = selectedIds();
    if (!ids.length) {
      state.timeline = { duration: 0, gap: 0, paragraphs: [] };
      state.words = [];
      state.peaks = [];
      audio.removeAttribute("src");
      audio.load();
      updateWaveVisibility();
      drawWave();
      return;
    }
    const [timeline, peaks] = await Promise.all([
      request(`/timeline?${sectionsQuery()}`),
      request(`/peaks?${sectionsQuery()}`),
    ]);
    state.timeline = timeline;
    state.paragraphsById = new Map(timeline.paragraphs.map((p) => [p.paragraph_id, p]));
    state.words = [];
    for (const entry of timeline.paragraphs) {
      for (const word of entry.words) state.words.push({ ...word, pid: entry.paragraph_id });
    }
    state.peaks = peaks.peaks || [];
    $("studio-time-total").textContent = formatTime(timeline.duration);
    updateWaveVisibility();
    if (timeline.duration > 0) {
      state.mixVersion += 1;
      audio.src = `${api}/mix.wav?${sectionsQuery()}&v=${Date.now()}`;
      audio.addEventListener("loadedmetadata", () => {
        audio.currentTime = Math.min(position, audio.duration || 0);
        if (wasPlaying) play();
      }, { once: true });
    } else {
      audio.removeAttribute("src");
      audio.load();
    }
    state.activeWord = -2;
    drawWave();
  }

  function updateWaveVisibility() {
    const empty = !(state.timeline.duration > 0);
    waveEmpty.hidden = !empty;
    canvas.style.visibility = empty ? "hidden" : "visible";
  }

  // ------------------------------------------------------------- waveform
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
    const xFor = (t) => (t / duration) * width;

    // Paragraph spans: amber for changed text, faint stripes between them.
    for (const entry of state.timeline.paragraphs) {
      if (entry.start == null) continue;
      if (entry.status === "stale") {
        ctx.fillStyle = "rgba(251, 191, 36, 0.16)";
        ctx.fillRect(xFor(entry.start), 0, Math.max(1, xFor(entry.end) - xFor(entry.start)), height);
      }
      if (entry.paragraph_id === state.activePid) {
        ctx.fillStyle = "rgba(56, 189, 248, 0.10)";
        ctx.fillRect(xFor(entry.start), 0, Math.max(1, xFor(entry.end) - xFor(entry.start)), height);
      }
      ctx.fillStyle = "rgba(148, 163, 184, 0.25)";
      ctx.fillRect(xFor(entry.start), 0, 1, height);
    }

    const peaks = state.peaks;
    const pairs = peaks.length / 2;
    const mid = height / 2;
    const played = xFor(audio.currentTime || 0);
    if (pairs > 0) {
      for (let x = 0; x < width; x += 1) {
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
        ctx.fillStyle = x <= played ? "#38bdf8" : "rgba(226, 232, 240, 0.55)";
        ctx.fillRect(x, top, 1, Math.max(1, bottom - top));
      }
    }
    ctx.fillStyle = "#f8fafc";
    ctx.fillRect(Math.round(played), 0, 2, height);
  }

  function timeFromPointer(event) {
    const rect = waveEl.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    return ratio * (state.timeline.duration || 0);
  }

  let dragging = false;
  waveEl.addEventListener("pointerdown", (event) => {
    if (!(state.timeline.duration > 0)) return;
    dragging = true;
    waveEl.setPointerCapture(event.pointerId);
    state.lastUserScroll = 0; // follow the scrub in the document
    seek(timeFromPointer(event));
  });
  waveEl.addEventListener("pointermove", (event) => {
    if (dragging) seek(timeFromPointer(event));
  });
  waveEl.addEventListener("pointerup", () => { dragging = false; });
  waveEl.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") { seek(audio.currentTime - 2); event.preventDefault(); }
    if (event.key === "ArrowRight") { seek(audio.currentTime + 2); event.preventDefault(); }
    if (event.key === " ") { audio.paused ? play() : audio.pause(); event.preventDefault(); }
  });
  window.addEventListener("resize", drawWave);

  // ----------------------------------------------------------- generation
  async function generate(onlyNeeded) {
    const ids = selectedIds();
    if (!ids.length) { setStatus(`Select ${state.project.section_label} first.`); return; }
    await flushSaves();
    try {
      const job = await request("/generate", {
        method: "POST",
        body: JSON.stringify({ section_ids: ids, only_needed: onlyNeeded }),
      });
      if (job.total === 0) {
        setStatus("All selected audio is up to date.");
        return;
      }
      state.job = job;
      showJob(job);
      pollJob();
    } catch (error) {
      setStatus(`Could not start: ${error.message}`);
    }
  }

  function showJob(job) {
    if (job.status === "queued") setStatus(`Waiting to generate ${job.total} paragraphs…`);
    else if (job.status === "running") setStatus(`Generating… ${job.done} of ${job.total} paragraphs`);
    else if (job.status === "done") setStatus(`Done: ${job.done} paragraph${job.done === 1 ? "" : "s"} generated.`);
    else if (job.status === "failed") setStatus(`Generation failed: ${job.error}`);
    else if (job.status === "cancelled") setStatus("Generation cancelled.");
  }

  function pollJob() {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(async () => {
      if (!state.job) return;
      let job;
      try {
        job = await request(`/jobs/${state.job.id}`);
      } catch (_) {
        pollJob();
        return;
      }
      const progressed = job.done !== state.job.done;
      state.job = job;
      showJob(job);
      const finished = ["done", "failed", "cancelled"].includes(job.status);
      if (finished || (progressed && audio.paused)) {
        await refreshProject();
        await loadAudio();
      }
      if (!finished) pollJob();
    }, 1200);
  }

  async function flushSaves() {
    const pending = [...state.saveTimers.entries()];
    state.saveTimers.clear();
    for (const [sectionId, timer] of pending) {
      clearTimeout(timer);
      await saveSection(sectionId);
    }
  }

  // ----------------------------------------------------------------- voice
  const voiceProvider = $("voice-provider");
  const voiceLanguage = $("voice-language");
  const voiceName = $("voice-name");
  const voiceSpeed = $("voice-speed");
  const voiceGpu = $("voice-gpu");
  const voiceLists = JSON.parse(voiceName.dataset.voices || "{}");

  function fillVoices(provider, selected) {
    voiceName.innerHTML = "";
    const voices = voiceLists[provider] || [];
    const list = voices.length ? voices : [selected];
    for (const name of list) {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      voiceName.append(option);
    }
    if (selected && !list.includes(selected)) {
      const option = document.createElement("option");
      option.value = selected;
      option.textContent = selected;
      voiceName.prepend(option);
    }
    voiceName.value = selected || list[0];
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
      const project = await request("/voice", {
        method: "PUT",
        body: JSON.stringify({
          tts_provider: voiceProvider.value,
          language: voiceLanguage.value,
          voice: voiceName.value,
          speed: Number(voiceSpeed.value),
          use_gpu: voiceGpu.checked,
        }),
      });
      state.project = project;
      renderSidebar();
      updateStatuses();
      await loadAudio();
    } catch (error) {
      setStatus(`Voice not saved: ${error.message}`);
    }
  }

  voiceProvider.addEventListener("change", () => { fillVoices(voiceProvider.value, null); saveVoice(); });
  voiceLanguage.addEventListener("change", saveVoice);
  voiceName.addEventListener("change", saveVoice);
  voiceSpeed.addEventListener("input", () => { $("voice-speed-value").textContent = `${Number(voiceSpeed.value).toFixed(2)}×`; });
  voiceSpeed.addEventListener("change", saveVoice);
  voiceGpu.addEventListener("change", saveVoice);

  // --------------------------------------------------------------- project
  function updateStatuses() {
    for (const section of state.project.sections) {
      for (const paragraph of section.paragraphs) {
        const el = paragraphEl(paragraph.id);
        if (el) el.dataset.status = paragraph.status;
      }
    }
  }

  async function refreshProject() {
    state.project = await request("");
    renderSidebar();
    updateStatuses();
  }

  async function onSelectionChanged() {
    await flushSaves();
    renderSidebar();
    renderEditor();
    await loadAudio({ keepPosition: false });
  }

  // ---------------------------------------------------------------- export
  const exportEl = $("studio-export");
  const exportScope = $("export-scope");
  const exportNote = $("export-note");

  function exportSections() {
    return exportScope.value === "all" ? state.project.sections.map((s) => s.id) : selectedIds();
  }

  function updateExportNote() {
    const ids = new Set(exportSections());
    let missing = 0;
    let stale = 0;
    for (const section of state.project.sections) {
      if (!ids.has(section.id)) continue;
      for (const p of section.paragraphs) {
        if (p.status === "missing") missing += 1;
        if (p.status === "stale") stale += 1;
      }
    }
    const notes = [];
    if (missing) notes.push(`${missing} paragraph${missing === 1 ? " has" : "s have"} no audio and will be left out`);
    if (stale) notes.push(`${stale} changed paragraph${stale === 1 ? " still has its" : "s still have their"} old audio`);
    exportNote.textContent = notes.length ? `Audio export: ${notes.join("; ")}. Press Generate audio first to include them.` : "";
  }

  async function runExport(kind, format) {
    await flushSaves();
    const ids = exportSections();
    if (!ids.length) { exportNote.textContent = "Nothing selected to export."; return; }
    const url = `${api}/export/${kind}?format=${format}&sections=${encodeURIComponent(ids.join(","))}`;
    exportNote.textContent = kind === "audio" ? "Preparing audio…" : "Preparing document…";
    try {
      const response = await fetch(url);
      if (!response.ok) {
        let message = response.statusText;
        try { message = (await response.json()).error || message; } catch (_) {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = disposition.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = match ? decodeURIComponent(match[1]) : `export.${format}`;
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
    if (button) runExport(button.dataset.export, button.dataset.format);
  });
  document.addEventListener("click", (event) => {
    // Ignore the synthetic click on the download link.
    if (event.isTrusted && exportEl.open && !exportEl.contains(event.target)) exportEl.open = false;
  });

  // ------------------------------------------------------------- assistant
  const assistantEl = $("studio-assistant");
  const assistantToggle = $("studio-assistant-toggle");
  const assistantStatus = $("assistant-status");
  const assistantResults = $("assistant-results");
  const assistantInstruction = $("assistant-instruction");
  const editorBase = api.replace(/\/projects\/[^/]+$/, "");
  let lastEditorParagraphs = [];

  // Remember which paragraphs the author last selected or clicked in, since
  // clicking the assistant panel clears the editor's selection.
  function captureSelection(event) {
    const selection = window.getSelection();
    if (!selection.rangeCount || !editorEl.contains(selection.anchorNode)) return;
    const range = selection.getRangeAt(0);
    const ids = [...editorEl.querySelectorAll("p[data-pid]")]
      .filter((el) => range.intersectsNode(el))
      .map((el) => el.dataset.pid);
    if (ids.length) { lastEditorParagraphs = ids; root.dataset.lastParagraphs = ids.join(","); }
  }
  document.addEventListener("selectionchange", captureSelection);
  editorEl.addEventListener("mouseup", () => setTimeout(captureSelection, 0));
  editorEl.addEventListener("keyup", captureSelection);
  editorEl.addEventListener("focusout", captureSelection);
  assistantEl.addEventListener("pointerdown", captureSelection, true);

  async function toggleAssistant() {
    const open = assistantEl.hidden;
    assistantEl.hidden = !open;
    root.classList.toggle("has-assistant", open);
    assistantToggle.setAttribute("aria-expanded", String(open));
    drawWave();
    if (open) {
      assistantInstruction.focus();
      try {
        const response = await fetch(`${editorBase}/assistant/status`);
        const status = await response.json();
        $("assistant-model").innerHTML = status.configured
          ? `Using <strong></strong>. Change it under Settings › LLM.`
          : `No AI model set up yet. Add an address, API key and model under <a class="studio-link" href="/settings/#llm">Settings › LLM</a>. Local models (Ollama, LM Studio) and cloud APIs (OpenAI, Claude, OpenRouter) both work.`;
        const strong = $("assistant-model").querySelector("strong");
        if (strong) strong.textContent = status.model;
      } catch (_) {}
    }
  }

  function words(text) {
    return text.match(/\s+|[^\s]+/g) || [];
  }

  // Word-level diff (longest common subsequence) for showing suggestions.
  function diffHtml(oldText, newText) {
    const a = words(oldText);
    const b = words(newText);
    if (a.length * b.length > 400000) {
      return [{ type: "del", text: oldText }, { type: "ins", text: newText }];
    }
    const dp = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i -= 1) {
      for (let j = b.length - 1; j >= 0; j -= 1) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const parts = [];
    const push = (type, text) => {
      const last = parts[parts.length - 1];
      if (last && last.type === type) last.text += text; else parts.push({ type, text });
    };
    let i = 0;
    let j = 0;
    while (i < a.length && j < b.length) {
      if (a[i] === b[j]) { push("same", a[i]); i += 1; j += 1; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { push("del", a[i]); i += 1; }
      else { push("ins", b[j]); j += 1; }
    }
    while (i < a.length) { push("del", a[i]); i += 1; }
    while (j < b.length) { push("ins", b[j]); j += 1; }
    return parts;
  }

  function renderDiff(container, oldText, newText) {
    for (const part of diffHtml(oldText, newText)) {
      const node = part.type === "same" ? document.createTextNode(part.text) : document.createElement(part.type);
      if (part.type !== "same") node.textContent = part.text;
      container.append(node);
    }
  }

  async function askAssistant() {
    const instruction = assistantInstruction.value.trim();
    if (!instruction) { assistantStatus.textContent = "Type an instruction first."; return; }
    const scope = document.querySelector('input[name="assistant-scope"]:checked').value;
    const payload = { instruction };
    if (scope === "selection") {
      const visible = new Set([...editorEl.querySelectorAll("p[data-pid]")].map((el) => el.dataset.pid));
      captureSelection();
      let ids = lastEditorParagraphs.filter((id) => visible.has(id));
      if (!ids.length && state.activePid && visible.has(state.activePid)) ids = [state.activePid];
      if (!ids.length) { assistantStatus.textContent = "Select some text or click in a paragraph first."; return; }
      payload.paragraph_ids = ids;
    } else {
      payload.section_ids = selectedIds();
      if (!payload.section_ids.length) { assistantStatus.textContent = `Select ${state.project.section_label} first.`; return; }
    }
    await flushSaves();
    assistantStatus.textContent = "Thinking…";
    assistantResults.innerHTML = "";
    try {
      const result = await request("/assistant", { method: "POST", body: JSON.stringify(payload) });
      showSuggestions(result);
    } catch (error) {
      assistantStatus.textContent = error.message;
    }
  }

  function showSuggestions(result) {
    assistantResults.innerHTML = "";
    const count = result.edits.length;
    assistantStatus.textContent = count
      ? `${count} suggested edit${count === 1 ? "" : "s"}. Review each one, or accept them all.`
      : "No changes suggested.";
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
        for (const card of assistantResults.querySelectorAll('.studio-edit:not([data-state])')) {
          await acceptEdit(card, false);
        }
        maybeRegenerate();
      });
      assistantResults.append(all);
    }
    for (const edit of result.edits) {
      const card = document.createElement("div");
      card.className = "studio-edit";
      card.dataset.pid = edit.paragraph_id;
      card._edit = edit;
      const diff = document.createElement("div");
      diff.className = "studio-edit__diff";
      if (edit.new_text) renderDiff(diff, edit.old_text, edit.new_text);
      else { const del = document.createElement("del"); del.textContent = edit.old_text; diff.append(del, document.createTextNode(" (delete paragraph)")); }
      const buttons = document.createElement("div");
      buttons.className = "studio-edit__buttons";
      const accept = document.createElement("button");
      accept.type = "button";
      accept.className = "studio-btn studio-btn--primary";
      accept.textContent = "Accept";
      accept.addEventListener("click", async () => { await acceptEdit(card, true); });
      const reject = document.createElement("button");
      reject.type = "button";
      reject.className = "studio-btn";
      reject.textContent = "Reject";
      reject.addEventListener("click", () => { card.dataset.state = "rejected"; buttons.remove(); });
      const goto = document.createElement("button");
      goto.type = "button";
      goto.className = "studio-link studio-edit__goto";
      goto.textContent = "Show in text";
      goto.addEventListener("click", () => paragraphEl(edit.paragraph_id)?.scrollIntoView({ behavior: "smooth", block: "center" }));
      buttons.append(accept, reject, goto);
      card.append(diff, buttons);
      assistantResults.append(card);
    }
  }

  async function acceptEdit(card, regenerate) {
    const edit = card._edit;
    try {
      const result = await request(`/paragraphs/${edit.paragraph_id}`, {
        method: "PUT",
        body: JSON.stringify({ text: edit.new_text, expected_text: edit.old_text }),
      });
      const section = state.project.sections.find((s) => s.id === result.section_id);
      if (section) section.paragraphs = result.paragraphs;
      const body = editorEl.querySelector(`.studio-doc-section__body[data-section-id="${result.section_id}"]`);
      if (body) {
        body.innerHTML = "";
        result.paragraphs.forEach((p) => body.append(paragraphElement(p)));
      }
      card.dataset.state = "accepted";
      card.querySelector(".studio-edit__buttons .studio-btn--primary")?.remove();
      card.querySelector(".studio-edit__buttons .studio-btn")?.remove();
      renderSidebar();
      drawWave();
      if (regenerate) maybeRegenerate();
    } catch (error) {
      assistantStatus.textContent = `Couldn't apply that edit: ${error.message}`;
    }
  }

  function maybeRegenerate() {
    if ($("assistant-autogen").checked) generate(true);
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "play") audio.paused ? play() : audio.pause();
    else if (action === "back") seek(audio.currentTime - 5);
    else if (action === "forward") seek(audio.currentTime + 5);
    else if (action === "play-cursor") playFromCursor();
    else if (action === "generate") generate(true);
    else if (action === "regenerate-all") generate(false);
    else if (action === "select-all") { state.project.sections.forEach((s) => state.selected.add(s.id)); onSelectionChanged(); }
    else if (action === "select-none") { state.selected.clear(); onSelectionChanged(); }
    else if (action === "toggle-assistant") toggleAssistant();
    else if (action === "assistant-ask") askAssistant();
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    if (event.code === "Space") { event.preventDefault(); audio.paused ? play() : audio.pause(); }
    else if (event.key === "ArrowLeft" && event.altKey) { event.preventDefault(); seek(audio.currentTime - 5); }
    else if (event.key === "ArrowRight" && event.altKey) { event.preventDefault(); seek(audio.currentTime + 5); }
  });

  window.addEventListener("beforeunload", (event) => {
    if (state.saveTimers.size || state.savingSections.size) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  async function init() {
    document.execCommand("defaultParagraphSeparator", false, "p");
    try {
      state.project = await request("");
    } catch (error) {
      editorEl.textContent = `Could not load the document: ${error.message}`;
      return;
    }
    if (state.project.sections.length) state.selected.add(state.project.sections[0].id);
    showVoice(state.project.voice);
    renderSidebar();
    renderEditor();
    await loadAudio({ keepPosition: false });
    const running = (await request("/jobs")).jobs.find((j) => j.status === "running" || j.status === "queued");
    if (running) { state.job = running; showJob(running); pollJob(); }
  }

  init();
})();
