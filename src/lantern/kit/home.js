// home.js: the home page's lists, kept in hand however many projects there are (DESIGN.md §3.4).
//
// Each section folds away under its heading. A list of more than SHOWN projects gets a filter (by
// name and description), a sort (recently updated, name, most pages) and, while unfiltered, shows
// its first SHOWN with a button for the rest. Recently updated pages are grouped by day, in the
// reader's time zone. The sort and the folded sections are remembered on the device. Without
// scripts the page lists everything, as the renderer wrote it.

const SHOWN = 8;
const STORE = "lantern.home";
const SORTS = {
  updated: { label: "Recently updated", order: (a, b) => (b.dataset.updated || "").localeCompare(a.dataset.updated || "") },
  name: { label: "Name", order: () => 0 }, // the renderer writes the rows by title, the order ties fall back to
  pages: { label: "Most pages", order: (a, b) => Number(b.dataset.pages) - Number(a.dataset.pages) },
};
const DAY = 24 * 60 * 60 * 1000;
const SPANS = [
  [0, "Today"],
  [1, "Yesterday"],
  [6, "This week"],
  [30, "This month"],
]; // the most days back each takes; older is "Earlier"

/** What the reader chose before, on this device: `{sort, folded: [section ids]}`. */
function remembered() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORE));
    return { sort: Object.hasOwn(SORTS, stored?.sort ?? "") ? stored.sort : "updated", folded: Array.isArray(stored?.folded) ? stored.folded : [] };
  } catch {
    return { sort: "updated", folded: [] };
  }
}

function remember(settings) {
  try {
    localStorage.setItem(STORE, JSON.stringify(settings));
  } catch {
    // storage refused (private browsing): the choice lasts for this visit
  }
}

function make(tag, attributes = {}, text = "") {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.textContent = text;
  return element;
}

/** Start the home page's controls, for the projects list `projects`. */
export function startHome(projects) {
  const settings = remembered();
  for (const heading of document.querySelectorAll(".md-typeset h2.lt-label")) foldable(heading, settings);
  const recent = document.querySelector(".md-typeset ul.lt-recent");
  if (recent !== null) groupByDay(recent);
  if (projects.children.length > SHOWN) projectTools(projects, settings);
}

/** Make the heading a button that folds away everything under it, up to the next heading. */
function foldable(heading, settings) {
  const body = make("div", { id: `lt-section-${heading.id}`, class: "lt-section" });
  while (heading.nextElementSibling !== null && heading.nextElementSibling.tagName !== "H2") {
    body.append(heading.nextElementSibling);
  }
  heading.after(body);
  const button = make("button", { type: "button", class: "lt-fold", "aria-controls": body.id }, heading.textContent);
  heading.replaceChildren(button);
  const show = (open) => {
    button.setAttribute("aria-expanded", String(open));
    body.hidden = !open;
  };
  show(!settings.folded.includes(heading.id));
  button.addEventListener("click", () => {
    const open = button.getAttribute("aria-expanded") !== "true";
    show(open);
    settings.folded = settings.folded.filter((id) => id !== heading.id).concat(open ? [] : [heading.id]);
    remember(settings);
  });
}

/** Split the list into one per span of days, each under its own heading: today, yesterday and so on. */
function groupByDay(list) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const span = (item) => {
    const when = new Date(item.querySelector("time")?.dateTime ?? "");
    // Rounded, not floored: across a change to or from summer time a day is 23 or 25 hours.
    const days = Math.round((today - when.setHours(0, 0, 0, 0)) / DAY);
    return SPANS.find(([most]) => days <= most)?.[1] ?? "Earlier"; // a date that can't be read is NaN days back
  };
  const groups = new Map();
  for (const item of [...list.children]) {
    const name = span(item);
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(item);
  }
  const parts = [...groups].flatMap(([name, items]) => {
    const part = make("ul", { class: "lt-recent" });
    part.append(...items);
    return [make("h3", { class: "lt-group" }, name), part];
  });
  list.replaceWith(...parts);
}

/** A filter, a sort and a button for the rest of a long projects list. */
function projectTools(list, settings) {
  const rows = [...list.children];
  // A row matches on its name and description, not its page count or date.
  const described = (row) =>
    [row.querySelector("a"), row.querySelector(".lt-about")].map((part) => part?.textContent ?? "").join(" ").toLocaleLowerCase();
  const byName = new Map(rows.map((row, index) => [row, index])); // the renderer writes them by name
  const tools = make("div", { class: "lt-list-tools" });
  const filter = make("input", { type: "search", class: "lt-filter", placeholder: "Filter projects", "aria-label": "Filter projects" });
  const sort = make("select", { class: "lt-sort", "aria-label": "Sort projects" });
  for (const [value, { label }] of Object.entries(SORTS)) sort.append(make("option", { value }, label));
  sort.value = settings.sort;
  tools.append(filter, sort);
  const said = make("p", { class: "lt-list-note", role: "status" });
  const more = make("button", { type: "button", class: "lt-button lt-more" });
  list.before(tools);
  list.after(said, more);
  let all = false;

  const show = () => {
    const order = SORTS[sort.value].order;
    const sorted = [...rows].sort((a, b) => order(a, b) || byName.get(a) - byName.get(b));
    list.append(...sorted);
    const words = filter.value.trim().toLocaleLowerCase();
    const matching = sorted.filter((row) => described(row).includes(words));
    const shown = words || all ? matching : matching.slice(0, SHOWN);
    for (const row of rows) row.hidden = !shown.includes(row);
    if (!words) said.textContent = "";
    else if (matching.length === 0) said.textContent = `No project matches “${filter.value.trim()}”.`;
    else said.textContent = `${matching.length} of ${rows.length} projects match.`;
    more.hidden = Boolean(words);
    more.textContent = all ? "Show fewer" : `Show all ${rows.length} projects`;
    more.setAttribute("aria-expanded", String(all));
  };
  filter.addEventListener("input", show);
  filter.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !filter.value) return;
    filter.value = "";
    show();
  });
  sort.addEventListener("change", () => {
    settings.sort = sort.value;
    remember(settings);
    show();
  });
  more.addEventListener("click", () => {
    all = !all;
    show();
  });
  show();
}
