// writing.js: the thread text box's writing helps (DESIGN.md §8.2), used by threads.js.
//
// The box holds the Markdown a message is rendered from, and these write it as you go, with no library:
// lists continue and indent, Ctrl or ⌘ B and I emphasise, and a link pasted over selected text links
// it. Each change is made as typing would make it, so Undo takes it back and the box's input event
// keeps the draft.

const LIST_ITEM = /^( *)([-*+]|(\d{1,9})([.)]))( +)(.*)$/; // indent, marker (its number and delimiter), spaces, text
const LINK = /^https?:\/\/\S+$/;

/** Bold and italics: Ctrl or ⌘ with `key` wraps the selection in `mark`. Marks are runs of `*` (see emphasise). */
export const EMPHASES = [
  { key: "b", mark: "**", icon: "bold", name: "Bold" },
  { key: "i", mark: "*", icon: "italics", name: "Italics" },
];

/** The line holding `at`: where it starts and ends in `value`. */
function lineAt(value, at) {
  const start = value.slice(0, at).lastIndexOf("\n") + 1;
  const end = value.indexOf("\n", at);
  return { start, end: end === -1 ? value.length : end };
}

/** The list item a line is, or null: its indent, marker and where its text starts. */
function listItem(line) {
  const found = LIST_ITEM.exec(line);
  if (found === null) return null;
  const [, indent, marker, number, delimiter, spaces, text] = found;
  return { indent: indent.length, marker, number: number === undefined ? null : Number(number), delimiter, width: marker.length + spaces.length, text };
}

/** The items above line `start`, nearest first, as far as the list goes (a blank line or plain text ends it). */
function itemsAbove(value, start) {
  const items = [];
  for (let end = start - 1; end >= 0; ) {
    const line = lineAt(value, end);
    const item = listItem(value.slice(line.start, line.end));
    if (item === null) break;
    items.push(item);
    end = line.start - 1;
  }
  return items;
}

/**
 * Replace `start`..`end` of the box's text with `text`, as typing would (so Undo takes it back), then put
 * the caret `caret` characters into the new text (at its end when not given).
 */
function edit(box, start, end, text, caret = text.length) {
  box.setSelectionRange(start, end);
  if (!document.execCommand("insertText", false, text)) {
    box.setRangeText(text, start, end, "end"); // a browser without insertText in a text box: no undo
    box.dispatchEvent(new Event("input", { bubbles: true }));
  }
  box.setSelectionRange(start + caret, start + caret);
}

/** Enter in a list item starts the next one; in an empty one it ends the list. False: Enter as usual. */
function continueList(box) {
  const { value, selectionStart: at, selectionEnd } = box;
  if (at !== selectionEnd) return false;
  const line = lineAt(value, at);
  const item = listItem(value.slice(line.start, line.end));
  if (item === null || at < line.start + item.indent + item.width) return false;
  if (item.text.trim() === "") {
    edit(box, line.start, line.end, "");
    return true;
  }
  const marker = item.number === null ? item.marker : `${item.number + 1}${item.delimiter}`;
  edit(box, at, at, `\n${" ".repeat(item.indent)}${marker} `);
  return true;
}

/**
 * Tab makes a list item one of the item above's, Shift+Tab one level out (a numbered one is renumbered
 * for its new list). False when it can't (not in a list item, or nowhere to go), so Tab moves focus as usual.
 */
function indentItem(box, out) {
  const { value, selectionStart, selectionEnd } = box;
  const line = lineAt(value, selectionStart);
  if (selectionEnd > line.end) return false;
  const item = listItem(value.slice(line.start, line.end));
  if (item === null) return false;
  const above = itemsAbove(value, line.start);
  let indent;
  let number;
  if (out) {
    const parent = above.find((other) => other.indent < item.indent);
    if (parent === undefined) return false; // as far out as it goes
    indent = parent.indent;
    number = (parent.number ?? 0) + 1;
  } else {
    const at = above.findIndex((other) => other.indent <= item.indent);
    if (at === -1 || above[at].indent < item.indent) return false; // no item above at its level to go under
    indent = above[at].indent + above[at].width;
    const before = above.slice(0, at).find((other) => other.indent === indent); // under the same item already
    number = (before?.number ?? 0) + 1;
  }
  const marker = item.number === null ? item.marker : `${number}${item.delimiter}`;
  const head = `${" ".repeat(indent)}${marker} `;
  const old = item.indent + item.width;
  const caret = Math.max(selectionStart - line.start - old, 0);
  edit(box, line.start, line.start + old, head, head.length + caret);
  return true;
}

/** The selection without whitespace at its ends, as a double-click takes the space after a word. */
function chosenWords(box) {
  const { value } = box;
  let { selectionStart: start, selectionEnd: end } = box;
  while (end > start && /\s/.test(value[end - 1])) end -= 1;
  while (start < end && /\s/.test(value[start])) start += 1;
  return { start, end };
}

/**
 * Wrap the selection in `mark`, or take it off when the selection is wrapped already. With nothing
 * chosen, the caret goes between new marks (or a pair of them around it is taken off).
 */
export function emphasise(box, mark) {
  const { value } = box;
  const { start, end } = chosenWords(box);
  const chosen = value.slice(start, end);
  const n = mark.length;
  const before = value.slice(0, start).match(/\**$/)[0].length; // the stars each side: 1 italics, 2 bold, 3 both
  const after = value.slice(end).match(/^\**/)[0].length;
  const wrapped = before === after && (before === n || before === 3);
  if (wrapped) {
    edit(box, start - n, end + n, chosen);
    box.setSelectionRange(start - n, end - n);
  } else {
    edit(box, start, end, `${mark}${chosen}${mark}`);
    box.setSelectionRange(start + n, start + n + chosen.length);
  }
}

/** Make the chosen lines list items, or plain lines again when they all are; the caret's line when none are chosen. */
export function toggleList(box) {
  const { value, selectionStart, selectionEnd } = box;
  const start = lineAt(value, selectionStart).start;
  const end = lineAt(value, Math.max(selectionEnd - 1, selectionStart)).end;
  const lines = value.slice(start, end).split("\n");
  const items = lines.map(listItem);
  const blank = (at) => lines.length > 1 && lines[at].trim() === ""; // a blank line between items stays blank
  const listed = items.every((item, at) => item !== null || blank(at))
    ? lines.map((line, at) => (items[at] === null ? line : line.slice(items[at].indent + items[at].width)))
    : lines.map((line, at) => (items[at] === null && !blank(at) ? `- ${line}` : line));
  const text = listed.join("\n");
  if (selectionEnd > selectionStart) {
    edit(box, start, end, text);
    box.setSelectionRange(start, start + text.length); // chosen still, to undo by List again
  } else {
    const grew = text.length - (end - start); // a marker added, or taken off
    edit(box, start, end, text, Math.max(selectionStart - start + grew, 0)); // the caret stays by its word
  }
}

/** A link pasted over selected text makes it a Markdown link. False when it isn't one (or the box is read-only): the browser pastes. */
export function pasteLink(box, pasted) {
  if (box.readOnly) return false;
  const url = pasted.trim();
  const { start, end } = chosenWords(box);
  const chosen = box.value.slice(start, end);
  if (!LINK.test(url) || chosen === "" || chosen.includes("\n")) return false;
  edit(box, start, end, `[${chosen.replace(/[[\]\\]/g, "\\$&")}](${url.replace(/[()]/g, (bracket) => (bracket === "(" ? "%28" : "%29"))})`);
  return true;
}

/**
 * The writing helps' keys, pressed in `box`: Enter goes on with a list, Tab and Shift+Tab nest an item,
 * Ctrl or ⌘ with an EMPHASES key emphasises. True when one acted, so the key does nothing more.
 */
export function pressed(box, event) {
  if (event.isComposing || box.readOnly) return false;
  const command = event.ctrlKey || event.metaKey;
  if (event.key === "Enter" && !command && !event.shiftKey && !event.altKey) return continueList(box);
  if (event.key === "Tab" && !command && !event.altKey) return indentItem(box, event.shiftKey);
  const emphasis = EMPHASES.find(({ key }) => key === event.key?.toLowerCase());
  if (!command || event.altKey || event.shiftKey || emphasis === undefined) return false;
  emphasise(box, emphasis.mark);
  return true;
}
