// lantern.js: the kit's script, loaded as a module on every page (DESIGN.md §7, §8.2).
//
// It gives islands the `lantern` API (island, slider, draw), draws `lantern-chart` blocks with
// the vendored Chart.js and maths with the vendored KaTeX (each loaded only on pages that use
// it), shows dates in the reader's time zone, and starts the thread panel on note pages. Module
// scripts run in order once the page is parsed, so the API exists before any island's script runs.

import { startThreads } from "./threads.js";

const changeEvent = "lantern:change";
const themeWatchers = new Set();

/** The kit's colours, as the current theme sets them. */
function colors() {
  const style = getComputedStyle(document.body);
  const token = (name) => style.getPropertyValue(`--lt-${name}`).trim();
  return {
    text: token("text"),
    muted: token("muted"),
    background: token("background"),
    grid: token("grid"),
    accent: token("accent"),
    series: [1, 2, 3, 4, 5, 6].map((index) => token(`series-${index}`)),
  };
}

/** Call `redraw` whenever the reader switches between light and dark. */
function onThemeChange(redraw) {
  themeWatchers.add(redraw);
}

new MutationObserver(() => themeWatchers.forEach((redraw) => redraw())).observe(document.body, {
  attributes: true,
  attributeFilter: ["data-md-color-scheme"],
});

// ── the island API (DESIGN.md §7.2) ─────────────────────────────────────────

/** An island's element, by its id. */
function island(id) {
  const element = document.getElementById(id);
  if (element === null || !element.classList.contains("lt-island")) {
    throw new Error(`lantern.island: no island has the id "${id}"`);
  }
  return element;
}

/** The island's row of controls, made when the first control is added. */
function controls(element) {
  let row = element.querySelector(":scope > .lt-controls");
  if (row === null) {
    row = document.createElement("div");
    row.className = "lt-controls";
    element.append(row);
  }
  return row;
}

/**
 * Add a labelled slider to an island. Moving it redraws the island's drawings.
 * @returns {{readonly value: number}}
 */
function slider(element, { label, min = 0, max = 100, step = 1, value = min }) {
  const wrap = document.createElement("label");
  wrap.className = "lt-slider";
  const name = document.createElement("span");
  name.textContent = label;
  const input = document.createElement("input");
  input.type = "range";
  Object.assign(input, { min: String(min), max: String(max), step: String(step), value: String(value) });
  const output = document.createElement("output");
  output.textContent = input.value;
  input.addEventListener("input", () => {
    output.textContent = input.value;
    element.dispatchEvent(new CustomEvent(changeEvent));
  });
  wrap.append(name, input, output);
  controls(element).append(wrap);
  return {
    get value() {
      return Number(input.value);
    },
  };
}

/**
 * Draw on a canvas at the screen's resolution, now and whenever the island's controls, the
 * canvas's size or the theme change. `paint(ctx, {width, height, colors})` draws in CSS pixels.
 */
function draw(canvas, paint) {
  const element = canvas.closest(".lt-island");
  if (!canvas.hasAttribute("role")) {
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", element?.dataset.title ?? "Drawing");
  }
  const render = () => {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    paint(context, { width, height, colors: colors() });
  };
  let queued = false;
  const redraw = () => {
    if (!queued) {
      queued = true;
      requestAnimationFrame(() => {
        queued = false;
        render();
      });
    }
  };
  element?.addEventListener(changeEvent, redraw);
  new ResizeObserver(redraw).observe(canvas);
  onThemeChange(redraw);
  render();
}

globalThis.lantern = Object.freeze({ island, slider, draw });

// ── what the kit draws itself ───────────────────────────────────────────────

/** Give every island its title as its accessible name. */
function nameIslands() {
  for (const element of document.querySelectorAll(".lt-island[data-title]")) {
    element.setAttribute("role", "group");
    element.setAttribute("aria-label", element.dataset.title);
  }
}

/** Chart.js's settings for a chart the renderer wrote (see lantern/chart.py). */
function chartSettings(spec, palette) {
  const scatter = spec.type === "scatter";
  const datasets = spec.series.map((series, index) => {
    const color = palette.series[index % palette.series.length];
    return {
      label: series.name,
      data: scatter ? series.values.map((y, at) => ({ x: spec.x[at], y })) : series.values,
      borderColor: color,
      backgroundColor: spec.type === "area" ? `${color}40` : color, // the tokens are #rrggbb: 40 is 25% opaque
      fill: spec.type === "area" ? "origin" : false,
      pointRadius: scatter ? 4 : 2,
      pointHoverRadius: 6,
      tension: 0,
    };
  });
  const axis = (title, type) => ({
    type,
    title: { display: title !== "", text: title, color: palette.muted },
    ticks: { color: palette.muted },
    grid: { color: palette.grid },
    border: { color: palette.grid },
  });
  return {
    type: spec.type === "area" ? "line" : spec.type,
    data: { labels: scatter ? undefined : spec.x, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: scatter ? "nearest" : "index", intersect: false },
      plugins: {
        legend: { display: spec.series.length > 1, labels: { color: palette.text } },
      },
      scales: { x: axis(spec.x_label, scatter ? "linear" : "category"), y: axis(spec.y_label, "linear") },
    },
  };
}

/** Draw each `lantern-chart` block; hover and tap show the values. */
function drawCharts() {
  const Chart = globalThis.Chart;
  if (Chart === undefined) return;
  for (const figure of document.querySelectorAll("figure.lt-chart")) {
    const spec = JSON.parse(figure.querySelector('script[type="application/json"]').textContent);
    const box = document.createElement("div");
    box.className = "lt-chart-box";
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", spec.name);
    box.append(canvas);
    figure.append(box);
    let chart = new Chart(canvas, chartSettings(spec, colors()));
    onThemeChange(() => {
      chart.destroy();
      chart = new Chart(canvas, chartSettings(spec, colors()));
    });
  }
}

/** Typeset the maths Markdown marked up (``$...$`` and ``$$...$$``) with KaTeX. */
function renderMath() {
  const katex = globalThis.katex;
  if (katex === undefined) return;
  for (const element of document.querySelectorAll(".arithmatex")) {
    const source = element.textContent.trim().replace(/^\\[([]/, "").replace(/\\[)\]]$/, "");
    katex.render(source, element, { displayMode: element.tagName === "DIV", throwOnError: false });
  }
}

const pad = (number) => String(number).padStart(2, "0");

/** Show the site's dates, written in UTC, in the reader's time zone; the full time on hover. */
function localDates() {
  for (const element of document.querySelectorAll("time.lt-date[datetime]")) {
    const when = new Date(element.dateTime);
    if (Number.isNaN(when.getTime())) continue;
    element.textContent = `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}`;
    element.title = when.toLocaleString();
  }
}

nameIslands();
renderMath();
drawCharts();
localDates();
const note = document.querySelector("[data-lantern-note]");
if (note !== null) startThreads(note);
