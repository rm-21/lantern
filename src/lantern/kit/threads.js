// threads.js: the page's threads (DESIGN.md §8.2), started by lantern.js on note pages.
//
// It reads only the page contract, `<div data-lantern-note data-lantern-page>`, and the threads API
// (§8.1). Select a passage, choose Discuss, and the question becomes a thread on it; threads show
// as highlighted passages. A card opens just under the passage, where its thread is read, answered
// and closed with Done; a press outside it, or Escape, closes the card. Threads (n) lists them all.
// At phone width the card is a sheet over the bottom of the screen. Files are attached by Attach,
// by pasting or by dropping them on the text box: each is sent first, then linked from the text.
// The text box writes Markdown as you go (writing.js); the Bold, Italics and List buttons over it do
// the same by touch. The card's buttons are symbols, each named by its label.
//
// Anchoring follows the W3C "text quote" idea. The quote, prefix and suffix are taken from the
// rendered text, NFC-normalised with whitespace collapsed; prefix and suffix stop at the edges of
// their block. Islands, charts, diagrams and maths are no part of the text, so a selection running
// into one is trimmed. A thread is found again by its quote, its prefix and suffix choosing between
// repeats; failing that, it is listed under its heading's name, or with none, "about an earlier
// version".

import { EMPHASES, emphasise, pasteLink, pressed, toggleList } from "./writing.js";

const CONTEXT_CHARS = 64; // how much of the text around a passage the prefix and suffix keep
const PASSAGE_CHARS = 500; // the longest quote the service takes (threads.PASSAGE_CHARS)
const READER = "you"; // the author of what the reader writes (forge.base.READER)
const SKIPPED = ".lt-island, .lt-chart, .mermaid, .arithmatex, .headerlink, script, style, noscript, button";
const BLOCKS = "p, li, dt, dd, h1, h2, h3, h4, h5, h6, blockquote, pre, td, th, figcaption, summary, div";
const HEADINGS = "h1, h2, h3, h4, h5, h6";
const GAP = 8; // px between the card and its passage, and the card and the window's edges
const PHONE = "(max-width: 40em)"; // where the card is a sheet (lantern.css)
const FILE_BYTES = 5 * 1024 * 1024; // the largest file the service takes (attachments.FILE_BYTES)
const FILE_TYPES = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", gif: "image/gif", pdf: "application/pdf", txt: "text/plain", log: "text/plain", md: "text/plain", csv: "text/csv", json: "application/json" }; // by extension (jpeg, log and md are other names for a kind taken), for a file the browser gives no type or one not taken
const EXTENSIONS = Object.keys(FILE_TYPES).map((extension) => `.${extension}`).join(", ").replace(/, ([^,]*)$/, " or $1"); // the names taken, for a refusal
const IMAGES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]); // shown in the message; the rest download

/** Text as anchoring compares it: NFC, each run of whitespace one space. */
const squash = (text) => text.normalize("NFC").replace(/\s+/g, " ");
const collapse = (text) => squash(text).trim();

// ── the text of the note, as anchoring sees it ───────────────────────────────

/**
 * The note's text with whitespace collapsed, and where each character of it is in the page.
 * @returns {{text: string, chars: {node: Text, offset: number, block: Element}[]}}
 */
function textIndex(root) {
  const chars = [];
  let text = "";
  let space = false;
  let lastBlock = null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) =>
      node.parentElement.closest(SKIPPED) === null ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT,
  });
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const block = node.parentElement.closest(BLOCKS) ?? root;
    if (block !== lastBlock) space = text !== "";
    lastBlock = block;
    const data = node.data; // the renderer passes the notes' text through, and notes are written in NFC
    for (let offset = 0; offset < data.length; offset += 1) {
      if (/\s/.test(data[offset])) {
        space = text !== "";
        continue;
      }
      if (space) {
        text += " ";
        chars.push({ node, offset, block });
        space = false;
      }
      text += data[offset];
      chars.push({ node, offset, block });
    }
  }
  return { text, chars };
}

/** The heading a point of the note comes under: the last one before it, or the one it is in. */
function headingBefore(root, node) {
  let found = null;
  for (const heading of root.querySelectorAll(HEADINGS)) {
    if (heading.contains(node) || heading.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) {
      found = heading;
    } else {
      break;
    }
  }
  return found;
}

/** Whether a quote is longer than the service takes, counting characters as it does (code points). */
function tooLong(quote) {
  return [...quote].length > PASSAGE_CHARS;
}

/** A heading cut to the longest the service takes, in characters as it counts them (code points). */
function cut(text) {
  return [...text].slice(0, PASSAGE_CHARS).join("").trimEnd();
}

/** A heading's text without its permalink, spaces collapsed; "" for none. */
function headingText(heading) {
  if (heading === null) return "";
  const copy = heading.cloneNode(true);
  copy.querySelectorAll(".headerlink").forEach((link) => link.remove());
  return collapse(copy.textContent);
}

/** The text of the block around index[start, end): the prefix before and the suffix after. */
function context(index, start, end) {
  const { text, chars } = index;
  let from = start;
  while (from > 0 && start - from < CONTEXT_CHARS && chars[from - 1].block === chars[start].block) from -= 1;
  let to = end;
  while (to < text.length && to - end < CONTEXT_CHARS && chars[to].block === chars[end - 1].block) to += 1;
  if (/[\uDC00-\uDFFF]/.test(text[from] ?? "")) from += 1; // never keep half of a character
  if (/[\uD800-\uDBFF]/.test(text[to - 1] ?? "")) to -= 1;
  return { prefix: text.slice(from, start).trimStart(), suffix: text.slice(end, to).trimEnd() };
}

/**
 * The passage a selection covers, ready to send; null when it covers no text of the note.
 * @returns {{quote: string, prefix: string, suffix: string, heading: string} | null}
 */
function passageOf(root, range) {
  if (range.collapsed || !range.intersectsNode(root)) return null; // may end past the note: a triple-click does
  const index = textIndex(root);
  let start = -1;
  let end = -1;
  index.chars.forEach((char, at) => {
    if (range.comparePoint(char.node, char.offset) >= 0 && range.comparePoint(char.node, char.offset + 1) <= 0) {
      if (start < 0) start = at;
      end = at + 1;
    }
  });
  if (start < 0) return null;
  while (end > start && index.chars[end - 1].block !== index.chars[start].block) end -= 1; // one block only
  while (start < end && index.text[start] === " ") start += 1;
  while (end > start && index.text[end - 1] === " ") end -= 1;
  if (start >= end) return null;
  return {
    quote: index.text.slice(start, end),
    ...context(index, start, end),
    heading: cut(headingText(headingBefore(root, index.chars[start].node))),
  };
}

/** The length of the common end of two strings, or of their common start with `fromStart`. */
function overlap(a, b, fromStart) {
  let length = 0;
  while (length < a.length && length < b.length) {
    const x = fromStart ? a[length] : a[a.length - 1 - length];
    const y = fromStart ? b[length] : b[b.length - 1 - length];
    if (x !== y) break;
    length += 1;
  }
  return length;
}

/** Where a thread's passage is now: a range of the page, or null when its quote isn't there. */
function findPassage(index, thread) {
  const quote = collapse(thread.quote);
  if (quote === "") return null;
  let best = null;
  for (let at = index.text.indexOf(quote); at >= 0; at = index.text.indexOf(quote, at + 1)) {
    const around = context(index, at, at + quote.length);
    const score = overlap(around.prefix.trimEnd(), squash(thread.prefix).trimEnd(), false) +
      overlap(around.suffix.trimStart(), squash(thread.suffix).trimStart(), true);
    if (best === null || score > best.score) best = { at, score };
  }
  if (best === null) return null;
  const first = index.chars[best.at];
  const last = index.chars[best.at + quote.length - 1];
  const range = document.createRange();
  range.setStart(first.node, first.offset);
  range.setEnd(last.node, last.offset + 1);
  return range;
}

/** Wrap a range's text in highlight marks, one per text node it touches. */
function highlight(range, number) {
  const nodes = [];
  const walker = document.createTreeWalker(range.commonAncestorContainer, NodeFilter.SHOW_TEXT);
  for (let node = walker.currentNode; node !== null; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE && range.intersectsNode(node) && node.parentElement.closest(SKIPPED) === null) {
      nodes.push(node);
    }
  }
  const marks = [];
  for (let node of nodes) {
    const start = node === range.startContainer ? range.startOffset : 0;
    const end = node === range.endContainer ? range.endOffset : node.data.length;
    if (start >= end || node.data.slice(start, end).trim() === "") continue;
    if (end < node.data.length) node.splitText(end);
    if (start > 0) node = node.splitText(start);
    const mark = document.createElement("mark");
    mark.className = "lt-mark";
    mark.dataset.thread = String(number);
    node.replaceWith(mark);
    mark.append(node);
    marks.push(mark);
  }
  return marks;
}

// ── talking to the service ───────────────────────────────────────────────────

/**
 * What can go wrong talking to the service, by kind: the status that means it, how a failed write
 * says it, and whether it turns threads off for the page. Any other failed answer is "failed".
 */
const FAILURES = {
  offline: { status: null, says: (message) => `${message}.`, turnsOff: false },
  unavailable: { status: 503, says: (message) => `Threads are unavailable: ${message}.`, turnsOff: true },
  limited: { status: 429, says: (message) => `Too many writes: ${message}.`, turnsOff: false },
  failed: { status: null, says: (message) => `Not sent: ${message}.`, turnsOff: false },
};

class ApiError extends Error {
  /** @param {keyof FAILURES} kind */
  constructor(kind, message) {
    super(message);
    this.kind = kind;
  }
}

/** Ask the service; `body` is sent as JSON, or a file (a Blob) as itself, with its `type`. */
async function request(method, path, body, type) {
  const file = body instanceof Blob;
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": file ? type : "application/json", "X-Lantern": "1" },
      body: body === undefined || file ? body : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError("offline", "You're offline, or the site can't be reached");
  }
  let answer = null;
  try {
    answer = await response.json();
  } catch {
    // an answer that isn't JSON: the status says enough
  }
  if (response.ok && answer !== null) return answer;
  const message = answer?.error ?? `the service answered ${response.status}`;
  const kind = Object.keys(FAILURES).find((name) => FAILURES[name].status === response.status) ?? "failed";
  throw new ApiError(kind, message);
}

// ── times ────────────────────────────────────────────────────────────────────

const UNITS = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** A `<time>` saying how long ago, "3 days ago", with the date and time on hover. */
function ago(iso) {
  const when = new Date(iso);
  const element = document.createElement("time");
  element.dateTime = iso;
  element.title = when.toLocaleString();
  const seconds = (when.getTime() - Date.now()) / 1000;
  const format = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  const [unit, size] = UNITS.find(([, size]) => Math.abs(seconds) >= size) ?? ["second", 1];
  element.textContent = unit === "second" ? "just now" : format.format(Math.trunc(seconds / size), unit); // 59.9 minutes is 59, not "60 minutes"
  return element;
}

// ── the card ─────────────────────────────────────────────────────────────────

/** Make an element, with attributes and children. */
function make(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "text") element.textContent = value;
    else if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, "");
    else if (value !== false && value !== undefined) element.setAttribute(name, value);
  }
  element.append(...children.filter((child) => child !== null));
  return element;
}

const ICONS = {
  send: "M12 19V5M5 12l7-7 7 7",
  attach: "m21.4 11.1-9.2 9.2a6 6 0 0 1-8.5-8.5l8.6-8.6a4 4 0 1 1 5.7 5.7l-8.6 8.5a2 2 0 0 1-2.8-2.8l8.5-8.5",
  done: "M20 6 9 17l-5-5",
  retry: "M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5",
  close: "M18 6 6 18M6 6l12 12",
  back: "M19 12H5M12 19l-7-7 7-7",
  bold: "M6 12h8a4 4 0 0 0 0-8H6zm0 0h9a4 4 0 0 1 0 8H6z",
  italics: "M19 4h-9M14 20H5M15 4 9 20",
  list: "M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01",
};

/** A button drawn as a symbol from ICONS (the card's tests look at each); `label` names it for screen readers and shows on hover. */
function iconButton(icon, label, attributes = {}) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[icon]);
  svg.append(path);
  const { class: kind = "", ...rest } = attributes;
  return make("button", { type: "button", ...rest, class: `lt-button lt-icon ${kind}`.trim(), "aria-label": label, title: rest.title ?? label }, svg);
}

/** Where a thread stands (DESIGN.md §3.5): open, or your turn when someone else spoke last; or how it was closed. */
function standing(thread) {
  const { closure } = thread;
  if (closure === null) return thread.messages.at(-1).author === READER ? "open" : "your turn";
  if (closure.how === "done") return "done";
  if (closure.commit) return `updated in ${closure.commit.slice(0, 7)}`;
  return closure.note ? `resolved: ${closure.note}` : "resolved";
}

/** Start the threads for the note `root` wraps. */
export function startThreads(root) {
  const note = root.dataset.lanternNote;
  const page = root.dataset.lanternPage;
  const state = {
    threads: [],
    loaded: false,
    unavailable: null, // why threads can't be used, once the service says so
    problem: null, // why the threads couldn't be loaded, other than that
    view: { name: "list" },
    passage: null, // the passage selected now, offered to Discuss
    drafts: new Map(), // text being written, by form: a new thread's passage, or a thread's number
    sending: false,
    attaching: new Map(), // the files being sent, by form: how many
    offline: false, // the browser said it went offline, and hasn't said it is back
    failure: null, // the last send's failure, shown under its form
    places: new Map(), // each thread's number: its marks, or its heading, or nothing
  };

  const status = make("p", { class: "lt-visually-hidden", role: "status", "aria-live": "polite" });
  const heading = make("h2", { id: "lt-card-title", class: "lt-visually-hidden", tabindex: "-1", text: "Threads" });
  const back = iconButton("back", "All threads", { hidden: true, onclick: () => show({ name: "list" }) });
  const number = make("h3", { hidden: true }); // the thread shown's number
  const body = make("div", { class: "lt-card-body" });
  const card = make(
    "aside",
    { class: "lt-card", "aria-labelledby": "lt-card-title", hidden: true },
    make("div", { class: "lt-card-head" }, heading, back, number, iconButton("close", "Close", { class: "lt-close", onclick: () => close() })),
    status,
    body,
  );
  const discuss = make("button", { class: "lt-button lt-primary", type: "button", text: "Discuss", hidden: true, onclick: () => compose() });
  const toggle = make("button", { class: "lt-button", type: "button", "aria-expanded": "false", text: "Threads", onclick: () => (card.hidden ? openList() : close()) });
  const toolbar = make("div", { class: "lt-toolbar", role: "region", "aria-label": "Discuss this page" }, discuss, toggle);
  // Pressing Discuss mustn't move focus or clear the selection it is about.
  discuss.addEventListener("pointerdown", (event) => event.preventDefault());
  discuss.addEventListener("mousedown", (event) => event.preventDefault());
  document.body.append(toolbar, card);

  const announce = (text) => {
    status.textContent = "";
    setTimeout(() => (status.textContent = text), 50); // a change, so it is read even when repeated
  };

  // ── where the card sits: under its passage, or over the toolbar ──

  /** The passage the card is about, as a box on the screen; null when it has none on the page. */
  function anchor() {
    const view = state.view;
    if (view.name === "new") return view.range?.getBoundingClientRect() ?? null;
    const marks = view.name === "thread" ? state.places.get(view.number)?.marks ?? [] : [];
    if (!marks.length) return null;
    const first = marks[0].getBoundingClientRect();
    const bottom = Math.max(...marks.map((mark) => mark.getBoundingClientRect().bottom));
    return { top: first.top, left: first.left, bottom, width: first.width, height: bottom - first.top };
  }

  /** Put the card just under its passage, kept within the window's width; with `reveal`, scroll both into view. */
  function placeCard(reveal) {
    if (card.hidden) return;
    const box = anchor();
    const anchored = box !== null && box.width + box.height > 0 && !matchMedia(PHONE).matches;
    card.classList.toggle("lt-anchored", anchored);
    if (anchored) {
      const widest = window.scrollX + document.documentElement.clientWidth - card.offsetWidth - GAP;
      card.style.setProperty("--lt-card-top", `${Math.round(box.bottom + window.scrollY + GAP)}px`);
      card.style.setProperty("--lt-card-left", `${Math.round(Math.max(window.scrollX + GAP, Math.min(box.left + window.scrollX, widest)))}px`);
    }
    if (!reveal) return;
    if (!anchored) {
      state.places.get(state.view.number)?.marks?.[0]?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    const drawn = card.getBoundingClientRect();
    let by = Math.max(0, drawn.bottom - window.innerHeight + GAP); // the card's foot into view,
    by = Math.min(by, box.top - GAP); // but not the passage out of it
    if (box.top < GAP) by = box.top - GAP; // the passage above the screen comes down
    if (by !== 0) window.scrollBy({ top: by, behavior: "smooth" });
  }

  window.addEventListener("resize", () => placeCard(false));

  // A press outside the card, its toolbar and the passages closes it; so does Escape.
  document.addEventListener("pointerdown", (event) => {
    const inside = card.contains(event.target) || toolbar.contains(event.target) || event.target.closest?.(".lt-mark");
    if (!card.hidden && !inside) close(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !card.hidden) close(true);
  });

  function open() {
    card.hidden = false;
    toolbar.classList.remove("lt-sheet-closed");
    toggle.setAttribute("aria-expanded", "true");
    activate(state.view.name === "thread" ? state.view.number : null);
    render();
    placeCard(true);
    heading.focus({ preventScroll: true });
  }

  /** Threads (n): the list, whatever the card showed when it was last closed (drafts are kept by form). */
  function openList() {
    state.view = { name: "list" };
    open();
  }

  /** Close the card; with `refocus`, focus goes back to the Threads button (a press elsewhere keeps its own). */
  function close(refocus = true) {
    card.hidden = true;
    toolbar.classList.add("lt-sheet-closed"); // on a phone it fades back in at the bottom (lantern.css)
    toggle.setAttribute("aria-expanded", "false");
    activate(null);
    if (refocus) toggle.focus();
  }

  function show(view) {
    state.view = view;
    state.failure = null;
    activate(view.name === "thread" ? view.number : null);
    render();
    placeCard(true);
    heading.focus({ preventScroll: true });
  }

  function activate(number) {
    root.querySelectorAll(".lt-mark.lt-active").forEach((mark) => mark.classList.remove("lt-active"));
    (state.places.get(number)?.marks ?? []).forEach((mark) => mark.classList.add("lt-active"));
  }

  function compose() {
    if (state.passage === null || tooLong(state.passage.quote) || state.unavailable !== null) return;
    const selection = window.getSelection();
    const range = selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null;
    state.view = { name: "new", passage: state.passage, range };
    state.failure = null;
    open();
  }

  // ── what the card shows ──

  function render() {
    renderToolbar();
    renderMarks();
    if (card.hidden) return;
    const typing = document.activeElement?.tagName === "TEXTAREA" && card.contains(document.activeElement) ? document.activeElement : null;
    back.hidden = state.view.name === "list";
    number.hidden = state.view.name !== "thread";
    number.textContent = state.view.name === "thread" ? `#${state.view.number}` : "";
    card.dataset.view = state.view.name;
    body.replaceChildren(...[...notices(), ...view()].filter((part) => part !== null));
    const again = typing === null ? null : document.getElementById(typing.id);
    if (again !== null && !again.disabled) {
      again.focus({ preventScroll: true });
      again.setSelectionRange(typing.selectionStart, typing.selectionEnd);
    }
    placeCard(false);
  }

  function renderToolbar() {
    toggle.textContent = `Threads (${state.threads.filter((thread) => thread.open).length})`;
    const overLimit = state.passage !== null && tooLong(state.passage.quote);
    discuss.hidden = state.passage === null || state.unavailable !== null;
    discuss.disabled = overLimit;
    discuss.textContent = overLimit ? `Select at most ${PASSAGE_CHARS} characters to discuss` : "Discuss";
  }

  /** Mark a closed thread's passage as closed, and keep it so as threads close and reopen. */
  function renderMarks() {
    for (const thread of state.threads) {
      for (const mark of state.places.get(thread.number)?.marks ?? []) mark.classList.toggle("lt-closed", !thread.open);
    }
  }

  function notices() {
    const shown = [];
    if (state.unavailable !== null) {
      shown.push(make("p", { class: "lt-notice", role: "alert", text: `Threads are unavailable: ${state.unavailable}. Reading the page works as usual.` }));
    }
    if (state.offline) shown.push(make("p", { class: "lt-notice", text: "You're offline: threads can't be loaded or sent." }));
    return shown;
  }

  function view() {
    const name = state.view.name;
    if (name === "new") return newThreadView(state.view.passage);
    if (name === "thread") {
      const thread = state.threads.find((item) => item.number === state.view.number);
      if (thread !== undefined) return threadView(thread);
    }
    return listView();
  }

  function listView() {
    if (!state.loaded && state.problem === null && state.unavailable === null) {
      return [make("p", { class: "lt-muted", text: "Loading threads…" })];
    }
    if (state.problem !== null) {
      return [make("p", { class: "lt-error", text: `Threads couldn't be loaded: ${state.problem}.` }), make("button", { class: "lt-button", type: "button", text: "Try again", onclick: load })];
    }
    if (state.threads.length === 0) {
      return state.unavailable === null ? [make("p", { class: "lt-muted", text: "No threads on this page yet. Select a passage, then choose Discuss." })] : [];
    }
    const open = state.threads.filter((thread) => thread.open);
    const closed = state.threads.filter((thread) => !thread.open);
    const here = open.filter((thread) => state.places.get(thread.number)?.marks?.length);
    const earlier = open.filter((thread) => !state.places.get(thread.number)?.marks?.length);
    const items = (threads) => make("ul", { class: "lt-threads" }, ...threads.map(threadItem));
    const shown = [];
    if (here.length) shown.push(items(here));
    if (earlier.length) shown.push(make("h3", { text: "About an earlier version" }), items(earlier));
    if (closed.length) shown.push(make("details", {}, make("summary", { text: `Closed (${closed.length})` }), items(closed)));
    return shown;
  }

  function threadItem(thread) {
    const spot = state.places.get(thread.number);
    const where = spot?.heading ? `under “${headingText(spot.heading)}” · ` : "";
    const replies = thread.messages.length - 1;
    const summary = `${where}#${thread.number} · ${standing(thread)} · ${replies === 1 ? "1 reply" : `${replies} replies`}`;
    return make(
      "li",
      {},
      make(
        "button",
        { class: "lt-thread-link", type: "button", onclick: () => show({ name: "thread", number: thread.number }) },
        make("span", { class: "lt-quote", text: `“${thread.quote}”` }),
        make("span", { class: "lt-muted", text: summary }),
      ),
    );
  }

  /** A form to write in under Bold, Italics and List, sending with `button`; `others`, more buttons, sit beside it and Attach. */
  function form(key, label, button, send, ...others) {
    const id = "lt-text"; // the card shows one form at a time
    const text = make("textarea", {
      id,
      name: "text",
      required: true,
      readonly: state.sending,
      placeholder: "**bold**, *italics*, - a list, `code`, [a link](https://…)",
      oninput: (event) => state.drafts.set(key, event.target.value),
    });
    text.addEventListener("keydown", (event) => {
      if (pressed(text, event)) event.preventDefault();
    });
    text.value = state.drafts.get(key) ?? "";
    const format = (icon, name, title, apply) =>
      iconButton(icon, name, {
        title,
        disabled: state.sending,
        onmousedown: (event) => event.preventDefault(), // the box keeps its focus and selection
        onclick: () => {
          text.focus();
          apply(text);
        },
      });
    const formats = [
      ...EMPHASES.map(({ key, mark, icon, name }) => format(icon, name, `${name} (Ctrl or ⌘ ${key.toUpperCase()})`, (box) => emphasise(box, mark))),
      format("list", "List", "List (Tab and Shift+Tab nest it)", toggleList),
    ];
    const failed = state.failure?.key === key ? state.failure : null;
    const refused = state.failure?.key === `attach ${key}` ? state.failure : null;
    const attaching = state.attaching.get(key) ?? 0;
    const submit = iconButton(failed ? "retry" : "send", failed ? "Retry" : button, { class: "lt-primary", type: "submit", disabled: state.sending || attaching > 0 || state.unavailable !== null });
    const files = make("input", {
      class: "lt-file-input",
      type: "file",
      multiple: true,
      accept: [...new Set(Object.values(FILE_TYPES))].join(",") + "," + Object.keys(FILE_TYPES).map((extension) => `.${extension}`).join(","),
      tabindex: "-1",
      "aria-hidden": "true",
      onchange: (event) => [...event.target.files].forEach((file) => attach(key, file)),
    });
    const attachButton = iconButton("attach", "Attach", { title: "Attach images, PDFs or text files (or paste or drop them on the box)", disabled: state.sending || state.unavailable !== null, onclick: () => files.click() });
    const dropped = (list) => [...(list ?? [])]; // a FileList, of what was pasted or dropped
    text.addEventListener("paste", (event) => {
      const pasted = dropped(event.clipboardData?.files);
      if (!pasted.length) {
        if (pasteLink(text, event.clipboardData?.getData("text/plain") ?? "")) event.preventDefault();
        return; // other text pastes as text
      }
      event.preventDefault();
      pasted.forEach((file) => attach(key, file));
    });
    text.addEventListener("dragover", (event) => {
      if (event.dataTransfer?.types?.includes("Files")) event.preventDefault();
    });
    text.addEventListener("drop", (event) => {
      const given = dropped(event.dataTransfer?.files);
      if (!given.length) return;
      event.preventDefault();
      given.forEach((file) => attach(key, file));
    });
    return make(
      "form",
      {
        onsubmit: (event) => {
          event.preventDefault();
          if (text.value.trim() !== "") send(text.value);
        },
      },
      make("label", { for: id, text: label }),
      make("div", { class: "lt-format", role: "toolbar", "aria-label": "Formatting" }, ...formats),
      text,
      attaching > 0 ? make("p", { class: "lt-muted", text: attaching === 1 ? "Attaching a file…" : `Attaching ${attaching} files…` }) : null,
      (failed ?? refused) ? make("p", { class: "lt-error", role: "alert", text: (failed ?? refused).message }) : null,
      make("div", { class: "lt-actions" }, submit, attachButton, ...others),
      files,
    );
  }

  /** Send a file, then link it from the text where the caret is: an image to be shown, anything else to download. */
  async function attach(key, file) {
    const taken = Object.values(FILE_TYPES);
    const type = taken.includes(file.type) ? file.type : FILE_TYPES[file.name.split(".").pop()?.toLowerCase()] ?? ""; // a type the browser guessed (a .csv as Excel's) yields to the extension
    const fail = (message) => {
      state.failure = { key: `attach ${key}`, message: `Not attached: ${message}.` }; // not a failed send: no Retry
      announce(state.failure.message);
      render();
    };
    if (!taken.includes(type)) return fail(`${file.name} isn't a kind taken: send ${EXTENSIONS}`);
    if (file.size > FILE_BYTES) return fail(`${file.name} is over ${FILE_BYTES / 1024 / 1024} MB`);
    state.attaching.set(key, (state.attaching.get(key) ?? 0) + 1);
    state.failure = null;
    render();
    try {
      const { url } = await request("POST", "/api/files", file, type);
      const words = (file.name && file.name !== "image.png" ? file.name : "screenshot").replace(/[[\]\\]/g, "") || "file";
      const link = `${IMAGES.has(type) ? "!" : ""}[${words}](${url})`;
      const box = document.getElementById("lt-text");
      const draft = state.drafts.get(key) ?? "";
      if (box !== null && box.value === draft) {
        const before = draft.slice(0, box.selectionStart);
        const spaced = `${before && !/\s$/.test(before) ? " " : ""}${link} `;
        box.setRangeText(spaced, box.selectionStart, box.selectionEnd, "end");
        state.drafts.set(key, box.value);
      } else {
        state.drafts.set(key, `${draft}${draft && !/\s$/.test(draft) ? " " : ""}${link} `);
      }
      announce(`${words} attached.`);
    } catch (problem) {
      if (!(problem instanceof ApiError)) throw problem;
      fail(problem.message); // a file refused doesn't turn threads off: the text can still be sent
    } finally {
      state.attaching.set(key, state.attaching.get(key) - 1);
      render();
    }
  }

  function newThreadView(passage) {
    const key = `new ${JSON.stringify([passage.prefix, passage.quote, passage.suffix])}`; // a draft per passage
    return [
      make("blockquote", { text: passage.quote }),
      form(key, "Your question", "Send", (text) =>
        send(key, "Thread started.", async () => {
          const thread = await request("POST", "/api/threads", { note, page, ...passage, body: text });
          state.threads.push(thread);
          place([thread]);
          clearSelection();
          return { name: "thread", number: thread.number };
        }),
      ),
    ];
  }

  function threadView(thread) {
    const spot = state.places.get(thread.number);
    const messages = thread.messages.map((message) => {
      const text = make("div", { class: "lt-message-body" });
      text.innerHTML = message.html; // cleaned by the service to a small subset of HTML (DESIGN.md §10.3)
      for (const image of text.querySelectorAll("img")) {
        image.replaceWith(make("a", { href: image.getAttribute("src"), target: "_blank", rel: "noopener", title: "Open the image" }, image.cloneNode()));
      }
      return make("article", { class: "lt-message" }, make("div", { class: "lt-message-head" }, make("strong", { text: message.author }), ago(message.created_at)), text);
    });
    const earlier = spot?.marks?.length ? null : make("p", { class: "lt-muted", text: "About an earlier version of the page: this passage isn't in it any more." });
    const closed = thread.open ? null : make("p", { class: "lt-muted", text: `Closed (${standing(thread)}). Writing again reopens it.` });
    return [
      earlier,
      make("blockquote", { text: thread.quote }),
      ...messages,
      closed,
      form(thread.number, "Reply", "Send", (text) =>
        send(thread.number, "Reply sent.", async () => {
          const message = await request("POST", `/api/threads/${thread.number}/messages`, { body: text });
          thread.messages.push(message);
          thread.open = true;
          thread.closure = null;
          return state.view;
        }),
        thread.open
          ? iconButton("done", "Done", {
              title: "Done: close the thread",
              disabled: state.sending || state.unavailable !== null,
              onclick: () =>
                send(`done-${thread.number}`, "Thread closed.", async () => {
                  Object.assign(thread, await request("POST", `/api/threads/${thread.number}/close`, {}));
                  return state.view;
                }),
            })
          : null,
      ),
      state.failure?.key === `done-${thread.number}` ? make("p", { class: "lt-error", role: "alert", text: state.failure.message }) : null,
    ];
  }

  /** Send a write; on success clear its draft and show `next`, on failure keep the text and say why. */
  async function send(key, done, write) {
    state.sending = true;
    state.failure = null;
    render();
    try {
      const next = await write();
      state.drafts.delete(key);
      const moved = next !== state.view;
      state.view = next;
      activate(next.name === "thread" ? next.number : null);
      if (moved) requestAnimationFrame(() => placeCard(true)); // a new thread's card moves to its passage, marked now
      announce(done);
    } catch (problem) {
      if (!(problem instanceof ApiError)) throw problem;
      turnOffIfUnavailable(problem);
      state.failure = { key, message: failureText(problem, state.drafts.has(key)) };
      announce(state.failure.message);
    } finally {
      state.sending = false;
      render();
      // the button pressed was replaced: keep the reader in the card, at the text kept or at the top
      if (!card.contains(document.activeElement)) (state.failure === null ? heading : document.getElementById("lt-text") ?? heading).focus();
    }
  }

  /** Why a write failed; `kept` when the reader wrote text for it, which stays in its box. */
  function failureText(problem, kept) {
    const failure = FAILURES[problem.kind];
    if (failure.turnsOff) return `${failure.says(problem.message)}${kept ? " Your text is kept." : ""}`;
    return `${failure.says(problem.message)} ${kept ? "Your text is kept: send it again when you can." : "Try again when you can."}`;
  }

  /** Turn threads off for the page when the service says they are unavailable; whether it did. */
  function turnOffIfUnavailable(problem) {
    if (!FAILURES[problem.kind].turnsOff) return false;
    state.unavailable = problem.message;
    return true;
  }

  // ── anchoring the threads in the page ──

  function place(threads) {
    for (const thread of threads) {
      // Marking splits text nodes, which leaves a range found earlier pointing at the wrong text,
      // so each thread is found in the page as it stands; marks leave the text itself unchanged.
      const range = findPassage(textIndex(root), thread);
      const wanted = collapse(thread.heading);
      const under = range !== null || wanted === "" ? null : [...root.querySelectorAll(HEADINGS)].find((element) => cut(headingText(element)) === wanted);
      const marks = range === null ? [] : highlight(range, thread.number);
      state.places.set(thread.number, { marks, heading: under ?? null });
      for (const mark of marks) {
        mark.tabIndex = 0;
        mark.setAttribute("role", "button");
        mark.setAttribute("aria-label", `Thread #${thread.number} on this passage`);
      }
    }
  }

  /** Take every highlight out of the page, leaving its text as it was. */
  function unmark() {
    for (const mark of root.querySelectorAll(".lt-mark")) mark.replaceWith(...mark.childNodes);
    root.normalize();
    state.places.clear();
  }

  function openThread(mark) {
    show({ name: "thread", number: Number(mark.dataset.thread) });
    if (card.hidden) open();
  }

  root.addEventListener("click", (event) => {
    const mark = event.target.closest?.(".lt-mark");
    // A click on a link follows it; the thread is still a keypress on the mark, or in the list, away.
    if (mark && event.target.closest("a") === null && window.getSelection().isCollapsed) openThread(mark);
  });
  root.addEventListener("keydown", (event) => {
    const mark = event.target.closest?.(".lt-mark");
    if (mark === event.target && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      openThread(mark);
    }
  });

  // ── the selection, offered to Discuss ──

  function clearSelection() {
    window.getSelection().removeAllRanges();
    state.passage = null;
  }

  let pending = 0;
  document.addEventListener("selectionchange", () => {
    clearTimeout(pending);
    pending = setTimeout(() => {
      const selection = window.getSelection();
      state.passage = selection.rangeCount ? passageOf(root, selection.getRangeAt(0)) : null;
      renderToolbar(); // not the card: the selection moves while the reader types in it
    }, 150);
  });

  // Only the events are trusted: navigator.onLine is false wherever the browser sees no network
  // interface, though the site, on this machine or the tailnet, may still answer.
  window.addEventListener("online", () => {
    state.offline = false;
    render();
  });
  window.addEventListener("offline", () => {
    state.offline = true;
    render();
  });

  // ── loading ──

  async function load() {
    state.problem = null;
    state.loaded = false;
    render();
    try {
      const answer = await request("GET", `/api/threads?note=${encodeURIComponent(note)}`);
      unmark(); // a retried load places every thread again, those started meanwhile too
      state.threads = answer.threads;
      place(state.threads);
      state.loaded = true;
    } catch (problem) {
      if (!(problem instanceof ApiError)) throw problem;
      if (!turnOffIfUnavailable(problem)) state.problem = problem.message;
    }
    render();
  }

  render();
  load();
}
