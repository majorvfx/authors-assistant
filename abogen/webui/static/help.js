// Author's Assistant: Getting Started guide and on-screen tour.
//
// The guide is a window with one topic per major task. Each topic has an
// animated illustration (templates in partials/help.html, animated by
// help.css), step-by-step instructions, and, in the editor, a "Show me on
// screen" tour that points at the real controls.
(() => {
  "use strict";

  const help = document.getElementById("aa-help");
  if (!help) return;
  const inEditor = !!document.getElementById("studio");
  const SEEN_KEY = "aa-help-seen";

  const topics = [
    {
      id: "upload",
      title: "1. Open your manuscript",
      how: [
        "Go to the Editor page (click the logo or “Editor” at the top).",
        "Drag your file onto the upload box, or click Browse… to pick it.",
        "Word (.docx and .doc), PDF, EPUB, Markdown and plain text all work. For a Google Doc, use File › Download › Microsoft Word (.docx) first.",
        "Click Open in editor. Your document is split into chapters (from its headings) and pages.",
      ],
      tip: "Leave “Use the GPU” ticked if your computer has an NVIDIA graphics card. Untick it to use the processor only.",
      tour: [
        { sel: "#studio-sections", text: "Your chapters are listed here, with the pages each one covers." },
      ],
    },
    {
      id: "choose",
      title: "2. Choose what to hear",
      how: [
        "In the left sidebar, click a chapter to work on it.",
        "Or type a page range (for example 3 to 7) and click Go.",
        "Click Whole document to see everything at once.",
        "Above the text, “Page 11 of 153” shows where you are. Type a page number and press Enter to jump there, or use ‹ and ›.",
      ],
      tip: "Working a chapter at a time keeps things quick, even in a long book.",
      tour: [
        { sel: "#studio-sections", text: "Click a chapter to show it and listen to it." },
        { sel: "#page-range-form", text: "Or choose a range of pages here." },
        { sel: ".studio-pager", text: "This shows the page you're on and the total. Type a number and press Enter to jump." },
      ],
    },
    {
      id: "read",
      title: "3. Press “Read to Me”",
      how: [
        "Click ▶ Read to Me in the toolbar.",
        "The status says “Rendering to recreate the recording…” while the voice reads your text. The first time takes a minute to warm up the voice.",
        "Playback starts by itself as soon as the first paragraph is ready, and continues while the rest renders.",
        "Click Stop if you want to cancel the rendering.",
      ],
      tip: "Read to Me only renders paragraphs that are new or changed. Everything else keeps its audio, so pressing it again is fast.",
      tour: [
        { sel: "[data-action=generate]", text: "Press Read to Me to render this chapter or range and start listening." },
        { sel: "#studio-status", text: "Progress shows here: “Rendering to recreate the recording… 3 of 41 paragraphs”." },
      ],
    },
    {
      id: "follow",
      title: "4. Listen and follow along",
      how: [
        "Press ▶ (or Ctrl+Space) to play and pause.",
        "Each word lights up in gold as it is spoken, and the text scrolls with the voice. Untick Follow along to stop the scrolling.",
        "Click anywhere on the waveform to jump there. The text jumps to the same word.",
        "Click a word in the left pane to hear it from that word.",
        "Use Speed beside the play button to listen faster or slower, from 0.25× to 3× in 0.25 steps. It changes right away.",
        "Use Voice beside it to choose who reads to you, then press Read to Me to hear the new voice.",
      ],
      tip: "⟲ 5 and 5 ⟳ step back or forward five seconds.",
      tour: [
        { sel: "#studio-play", text: "Play and pause here, or press Ctrl+Space." },
        { sel: "#player-rate", text: "Playback speed, from 0.25× to 3×. Your choice is remembered." },
        { sel: "#player-voice", text: "Choose the voice here. Press Read to Me afterwards to hear the text in the new voice." },
        { sel: "#studio-wave", text: "The waveform. Click anywhere on it to jump to that moment; the text follows." },
        { sel: "#studio-follow", text: "Untick this to stop the text scrolling with the voice." },
      ],
    },
    {
      id: "edit",
      title: "5. Make your edits",
      how: [
        "The left pane is the text as it was recorded. The right pane is yours to edit, just like a normal text editor.",
        "As you type, removed words are struck through in red on the left and new words are underlined in gold on the right.",
        "Press Enter to split a paragraph. Press Backspace at the start of a paragraph to join it to the one above.",
        "Your edits save automatically (“Saved” at the top right).",
      ],
      tip: "A gold bar beside a paragraph means it changed since it was recorded.",
      tour: [
        { sel: ".studio-columns", text: "Left: the recording. Right: your edits." },
        { sel: ".studio-edit", text: "Click here and type. Changes save on their own." },
        { sel: ".studio-legend", text: "Red marks words you removed; gold marks words you added." },
      ],
    },
    {
      id: "rerender",
      title: "6. Hear your changes",
      how: [
        "Press ▶ Read to Me again. Only the paragraphs you changed are rendered.",
        "To redo one part, use Read this chapter to me next to a chapter title, or Read this page to me on a page line.",
        "When it's done, the red and gold marks disappear: the recording matches your text again.",
        "Re-render all renders every paragraph again, for example after you change the voice.",
      ],
      tip: "Change the voice, speed, or GPU/CPU in the Voice section at the bottom of the sidebar.",
      tour: [
        { sel: ".studio-chapter button, .studio-page-break button", text: "Render just this chapter or page." },
        { sel: ".studio-voice", text: "Voice settings: engine, voice, speed, and GPU or CPU." },
      ],
    },
    {
      id: "export",
      title: "7. Export audio or text",
      how: [
        "Click Export in the toolbar.",
        "Choose what to include: what you're listening to, or the whole document.",
        "Audio: MP3, M4B (an audiobook with chapter marks), WAV, FLAC or Opus.",
        "Document: Word, Markdown or plain text, with your edits.",
      ],
      tip: "Only rendered paragraphs are in the audio. Press Read to Me first to include everything.",
      tour: [{ sel: "#studio-export", text: "Export audio or your edited text from here." }],
    },
    {
      id: "assistant",
      title: "8. Get help from AI",
      how: [
        "First, open Settings › LLM and enter a model: a free local one in Ollama or LM Studio, or a cloud service with its API key.",
        "In the editor, click ✦ Assistant. Click in or select the paragraphs you want help with.",
        "Type what you want (“tighten this”, “fix the dialogue punctuation”) and click Suggest edits.",
        "Each suggestion shows the changes. Click Accept or Reject. Accepted edits can be read to you straight away.",
      ],
      tip: "Your text only goes to the AI when you click Suggest edits.",
      tour: [{ sel: "#studio-assistant-toggle", text: "Open the AI assistant here." }],
    },
    {
      id: "agent",
      title: "9. Connect your own AI agent",
      how: [
        "Apps like Claude Desktop, Claude Code and Cursor can work on your documents directly.",
        "On the Editor home page, open “Work with an AI agent” and copy the setup into your app's MCP settings.",
        "Keep Author's Assistant open. Ask your agent things like “rename Mara to Ilse in chapter two and read it to me”.",
        "Its edits appear live in the editor, with the changes marked, so you can review them.",
      ],
      tip: "The agent can read, edit, render and export, but only while this app is running.",
      tour: [],
    },
    {
      id: "keys",
      title: "Shortcuts and tips",
      how: [
        "Drag the thin bars between panes to resize them. The app remembers your layout.",
        "The sun/moon button at the top switches between light and dark mode.",
        "Settings › Storage & Memory (and the Storage card on the Editor home page) shows how much disk space and memory the app uses, opens its folders and clears the cache.",
        "Reopen this guide any time from “? Help” at the top of the page.",
      ],
      tip: "Everything stays on your computer unless you use a cloud AI model.",
      tour: [],
    },
  ];
  const scenes = { upload: 1, choose: 1, read: 1, follow: 1, edit: 1, rerender: 1, export: 1, assistant: 1, agent: 1, keys: 1 };

  const list = document.getElementById("aa-help-list");
  const stage = document.getElementById("aa-help-stage");
  const dots = document.getElementById("aa-help-dots");
  const tourButton = document.getElementById("aa-help-tour");
  let current = 0;
  let sceneTimers = [];

  topics.forEach((topic, index) => {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = topic.title.replace(/^\d+\.\s*/, "");
    button.addEventListener("click", () => show(index));
    li.append(button);
    list.append(li);
    const dot = document.createElement("i");
    dots.append(dot);
  });

  function clearScene() {
    sceneTimers.forEach(clearTimeout);
    sceneTimers.forEach(clearInterval);
    sceneTimers = [];
  }

  // Little scripted text changes inside some scenes, on a loop.
  const scripts = {
    read(root) {
      const status = root.querySelector(".hs-read__status");
      const steps = [
        [0, ""],
        [1500, "Rendering to recreate the recording… warming up the voice"],
        [2600, "Rendering to recreate the recording… 1 of 4 paragraphs"],
        [3600, "Rendering to recreate the recording… 2 of 4 paragraphs"],
        [4600, "Rendering to recreate the recording… 3 of 4 paragraphs"],
        [5600, "Ready: 4 paragraphs rendered. Playing…"],
      ];
      return steps.map(([at, text]) => [at, () => { status.textContent = text; }]);
    },
    rerender(root) {
      const status = root.querySelector(".hs-rerender__status");
      const rec = root.querySelector(".hs-rerender__rec");
      const row = root.querySelector(".hs-rerender__row");
      return [
        [0, () => { status.textContent = ""; rec.textContent = "Every night the keeper wiped the salt from the glass."; row.classList.add("hs-row--stale"); }],
        [2400, () => { status.textContent = "Rendering to recreate the recording… 1 paragraph"; }],
        [4200, () => { status.textContent = "Ready: 1 paragraph rendered. Playing…"; rec.textContent = "Every night the keeper polished the salt from the glass."; row.classList.remove("hs-row--stale"); }],
      ];
    },
  };
  scripts.agent = (root) => {
    const names = [...root.querySelectorAll(".hs-agent__name")];
    return [[3800, () => names.forEach((n) => { n.textContent = "Ilse"; n.classList.add("is-changed"); })]];
  };
  const LOOP = 7000;

  function playScene(topic) {
    clearScene();
    stage.innerHTML = "";
    const template = document.getElementById(`aa-scene-${topic.id}`);
    if (!template) return;
    const run = () => {
      stage.innerHTML = "";
      stage.append(template.content.cloneNode(true));
      // Fill each little waveform with many thin bars.
      stage.querySelectorAll(".hs-wave").forEach((wave) => {
        const head = wave.querySelector(".hs-playhead");
        wave.querySelectorAll("i").forEach((i) => i.remove());
        for (let k = 0; k < 90; k += 1) {
          const bar = document.createElement("i");
          bar.style.height = `${18 + Math.abs(Math.sin(k * 1.7) * Math.cos(k * 0.37)) * 80}%`;
          wave.insertBefore(bar, head);
        }
      });
      const script = scripts[topic.id];
      if (script) script(stage).forEach(([at, fn]) => sceneTimers.push(setTimeout(fn, at)));
    };
    run();
    sceneTimers.push(setInterval(run, LOOP));
  }

  function show(index) {
    current = Math.max(0, Math.min(topics.length - 1, index));
    const topic = topics[current];
    document.getElementById("aa-help-step-title").textContent = topic.title;
    const how = document.getElementById("aa-help-how");
    how.innerHTML = "";
    topic.how.forEach((line) => {
      const li = document.createElement("li");
      li.textContent = line;
      how.append(li);
    });
    document.getElementById("aa-help-tip").textContent = topic.tip || "";
    [...list.querySelectorAll("button")].forEach((b, i) => b.classList.toggle("is-active", i === current));
    [...dots.children].forEach((d, i) => d.classList.toggle("is-active", i === current));
    help.querySelector("[data-help-prev]").disabled = current === 0;
    const next = help.querySelector("[data-help-next]");
    next.textContent = current === topics.length - 1 ? "Done" : "Next ›";
    const tourSteps = tourFor(topic);
    tourButton.hidden = !tourSteps.length && inEditor;
    tourButton.textContent = inEditor ? "Show me on screen" : "Open a document for a live tour";
    tourButton.disabled = !inEditor && !document.querySelector(".studio-project a");
    playScene(topic);
  }

  function tourFor(topic) {
    return (topic.tour || []).filter((step) => {
      const el = document.querySelector(step.sel);
      return el && el.getClientRects().length;
    });
  }

  function open(index = current) {
    help.hidden = false;
    document.body.classList.add("aa-help-open");
    show(index);
    try { localStorage.setItem(SEEN_KEY, "1"); } catch (_) {}
    help.querySelector("[data-help-next]").focus();
  }
  function close() {
    help.hidden = true;
    document.body.classList.remove("aa-help-open");
    clearScene();
    stage.innerHTML = "";
  }

  help.addEventListener("click", (event) => {
    if (event.target.closest("[data-help-close]")) close();
    else if (event.target.closest("[data-help-prev]")) show(current - 1);
    else if (event.target.closest("[data-help-next]")) {
      if (current === topics.length - 1) close(); else show(current + 1);
    } else if (event.target.closest("[data-help-tour]")) {
      if (inEditor) { close(); startTour(tourFor(topics[current]), current); }
      else {
        const first = document.querySelector(".studio-project a");
        if (first) window.location.href = `${first.href}#tour`;
      }
    }
  });
  document.addEventListener("keydown", (event) => {
    if (!help.hidden) {
      if (event.key === "Escape") close();
      else if (event.key === "ArrowRight") show(current + 1);
      else if (event.key === "ArrowLeft") show(current - 1);
    } else if (!tour.hidden && event.key === "Escape") endTour();
  });
  document.querySelectorAll("[data-help-open]").forEach((button) => {
    button.addEventListener("click", () => open(Number(button.dataset.helpOpen) || 0));
  });

  // ------------------------------------------------------------------ tour
  const tour = document.getElementById("aa-tour");
  const spot = document.getElementById("aa-tour-spot");
  const bubble = document.getElementById("aa-tour-bubble");
  let tourSteps = [];
  let tourIndex = 0;
  let tourTopic = 0;

  function startTour(steps, topicIndex) {
    if (!steps.length) return;
    tourSteps = steps;
    tourIndex = 0;
    tourTopic = topicIndex;
    tour.hidden = false;
    placeTour();
  }
  function endTour() {
    tour.hidden = true;
    open(tourTopic);
  }
  function placeTour() {
    const step = tourSteps[tourIndex];
    const el = document.querySelector(step.sel);
    if (!el) { endTour(); return; }
    el.scrollIntoView({ block: "nearest", inline: "nearest" });
    const r = el.getBoundingClientRect();
    const pad = 6;
    Object.assign(spot.style, {
      left: `${r.left - pad}px`, top: `${r.top - pad}px`,
      width: `${r.width + pad * 2}px`, height: `${r.height + pad * 2}px`,
    });
    document.getElementById("aa-tour-text").textContent = step.text;
    document.getElementById("aa-tour-count").textContent = `${topics[tourTopic].title} · ${tourIndex + 1} of ${tourSteps.length}`;
    tour.querySelector("[data-tour-prev]").disabled = tourIndex === 0;
    tour.querySelector("[data-tour-next]").hidden = tourIndex === tourSteps.length - 1;
    // Put the bubble below the element, or above it if there's no room.
    const bw = Math.min(340, window.innerWidth - 24);
    bubble.style.width = `${bw}px`;
    const left = Math.max(12, Math.min(window.innerWidth - bw - 12, r.left));
    const below = r.bottom + 14;
    const bh = bubble.offsetHeight || 140;
    const top = below + bh < window.innerHeight - 8 ? below : Math.max(12, r.top - bh - 14);
    bubble.style.left = `${left}px`;
    bubble.style.top = `${top}px`;
  }
  tour.addEventListener("click", (event) => {
    if (event.target.closest("[data-tour-next]")) { tourIndex += 1; placeTour(); }
    else if (event.target.closest("[data-tour-prev]")) { tourIndex -= 1; placeTour(); }
    else if (event.target.closest("[data-tour-end]")) endTour();
  });
  window.addEventListener("resize", () => { if (!tour.hidden) placeTour(); });

  // First visit to the editor: open the guide once. #help or #tour in the
  // address opens it too.
  let seen = false;
  try { seen = !!localStorage.getItem(SEEN_KEY); } catch (_) {}
  const hash = window.location.hash;
  if (hash === "#help" || (!seen && (inEditor || document.getElementById("studio-upload")))) {
    setTimeout(() => open(0), 400);
  } else if (hash === "#tour" && inEditor) {
    // Wait for the document to render, then walk through the main controls.
    setTimeout(() => {
      const steps = topics.flatMap((t) => tourFor(t).map((s) => s)).slice(0, 12);
      startTour(steps, 2);
    }, 1200);
  }
  window.aaHelp = { open, close };
})();
