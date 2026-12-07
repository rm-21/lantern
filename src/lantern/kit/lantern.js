// lantern.js: the kit's script, loaded as a module on every page (DESIGN.md §7, §8.2).
//
// It gives islands the `lantern` API (island, slider, draw), draws `lantern-chart` blocks with
// the vendored Chart.js and maths with the vendored KaTeX (each loaded only on pages that use
// it), shows dates in the reader's time zone, and starts the threads on note pages. Module
// scripts run in order once the page is parsed, so the API exists before any island's script runs.
//
// Charts and islands look drawn by hand (DESIGN.md §7.5): with the vendored rough.js, loaded on
// pages that have either, a chart's marks and an island's shapes are redrawn as pencil sketches.
// Without it they are drawn plain. The logo's flame burns while the reader is active (watchIdle) and
// flickers in bursts (flicker).
//
// On the home page it starts the lists' controls (home.js); on a note page, the Share link
// (share.js). On every page it has the site saved on the device, for reading offline
// (keepOfflineCopy, DESIGN.md §3.4), and a page read from that copy loads from the site once the
// site answers again (reloadWhenReachable).

import { startHome } from "./home.js";
import { startShare } from "./share.js";
import { startThreads } from "./threads.js";

const changeEvent = "lantern:change";
const themeWatchers = new Set();

/** The kit's colours, as the current theme sets them, its hand font and its hover time in ms. */
function colors() {
  const style = getComputedStyle(document.body);
  const token = (name) => style.getPropertyValue(`--lt-${name}`).trim();
  return {
    text: token("text"),
    muted: token("muted"),
    background: token("background"),
    surface: token("surface"),
    border: token("border"),
    grid: token("grid"),
    accent: token("accent"),
    series: [1, 2, 3, 4, 5, 6].map((index) => token(`series-${index}`)),
    hand: token("font-hand") || "cursive",
    quick: parseFloat(token("quick")) * (token("quick").endsWith("ms") ? 1 : 1000),
  };
}

/** Call `redraw` whenever the reader switches between light and dark. */
function onThemeChange(redraw) {
  themeWatchers.add(redraw);
}

new MutationObserver(() => {
  // The whole page changes colour at once: hover fades would otherwise trail behind the rest.
  document.documentElement.classList.add("lt-switching");
  requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove("lt-switching")));
  themeWatchers.forEach((redraw) => redraw());
}).observe(document.body, {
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

// ── islands drawn by hand (DESIGN.md §7.5) ──────────────────────────────────

/** Past this many shapes an island is drawn plain: hatching would be noise, and slow to redraw. */
const SKETCH_LIMIT = 150;

/**
 * The context an island's paint function gets: rough.js redraws its shapes as sketches.
 * Rectangles and filled paths are hatched, and stroked paths and arcs are pencil lines (text is in
 * the hand font either way: draw sets it). Everything else, and every path op, also reaches the
 * real context, so a path with a curve rough.js isn't given is drawn plain, as are gradient fills
 * and a fill of the whole canvas (a background). The real context is returned when rough.js isn't
 * loaded, when the island has `data-sketch="off"`, or once it has gone past the limit: from then
 * on, for the rest of the visit, so a slider doesn't flip the island between sketched and plain.
 */
function sketchy(context) {
  const island = context.canvas.closest(".lt-island");
  if (globalThis.rough === undefined || island === null || island.dataset.sketch === "off" || island.ltPlain) {
    return context;
  }
  const pen = rough.canvas(context.canvas);
  let shapes = 0;
  let paths = [];
  let curved = false; // the current path has a segment only the real context holds
  const seed = () => {
    if (++shapes === SKETCH_LIMIT) {
      island.ltPlain = true;
      island.dispatchEvent(new CustomEvent(changeEvent)); // drawn again, plain
    }
    return 7 + (shapes % 97); // fixed seeds keep the strokes still between redraws
  };
  const whole = (x, y, w, h) => x <= 0 && y <= 0 && w >= context.canvas.clientWidth && h >= context.canvas.clientHeight;
  const plain = (style) => typeof style === "string";
  const hatch = (color, points) =>
    pen.polygon(points, { stroke: color, strokeWidth: 1.1, fill: color, fillStyle: "hachure", hachureGap: 4.5, fillWeight: 1.1, roughness: 1.1, seed: seed() });
  const corners = (x, y, w, h) => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
  const last = () => paths.at(-1) ?? (paths.push({ points: [], closed: false }), paths.at(-1));
  const sketch = {
    fillRect: (x, y, w, h) =>
      plain(context.fillStyle) && !whole(x, y, w, h) ? hatch(context.fillStyle, corners(x, y, w, h)) : context.fillRect(x, y, w, h),
    strokeRect: (x, y, w, h) =>
      pen.rectangle(x, y, w, h, { stroke: context.strokeStyle, strokeWidth: context.lineWidth, roughness: 1, seed: seed() }),
    beginPath: () => {
      paths = [];
      curved = false;
      context.beginPath();
    },
    moveTo: (x, y) => {
      paths.push({ points: [[x, y]], closed: false });
      context.moveTo(x, y);
    },
    lineTo: (x, y) => {
      last().points.push([x, y]);
      context.lineTo(x, y);
    },
    rect: (x, y, w, h) => {
      paths.push({ points: corners(x, y, w, h), closed: true });
      context.rect(x, y, w, h);
    },
    arc: (x, y, r, start, end, anticlockwise = false) => {
      let sweep = end - start;
      if (anticlockwise && sweep > 0) sweep -= 2 * Math.PI;
      if (!anticlockwise && sweep < 0) sweep += 2 * Math.PI;
      const steps = Math.max(8, Math.ceil((Math.abs(sweep) / (2 * Math.PI)) * 28));
      const run = last();
      for (let i = 0; i <= steps; i++) {
        const angle = start + (sweep * i) / steps;
        run.points.push([x + r * Math.cos(angle), y + r * Math.sin(angle)]);
      }
      if (Math.abs(sweep) >= 2 * Math.PI - 1e-6) run.closed = true;
      context.arc(x, y, r, start, end, anticlockwise);
    },
    closePath: () => {
      last().closed = true;
      context.closePath();
    },
    stroke: (...args) => {
      if (curved || args.length > 0) return context.stroke(...args);
      for (const { points, closed } of paths) {
        if (points.length < 2) continue;
        const options = { stroke: context.strokeStyle, strokeWidth: context.lineWidth * 1.2, roughness: 1, bowing: 0.8, seed: seed() };
        if (closed) pen.polygon(points, options);
        else pen.linearPath(points, options);
      }
    },
    fill: (...args) => {
      if (curved || args.length > 0 || !plain(context.fillStyle)) return context.fill(...args);
      for (const { points } of paths) if (points.length > 2) hatch(context.fillStyle, points);
    },
  };
  for (const name of ["arcTo", "bezierCurveTo", "ellipse", "quadraticCurveTo", "roundRect"]) {
    sketch[name] = (...args) => {
      curved = true;
      context[name](...args);
    };
  }
  return new Proxy(context, {
    get: (target, name) => sketch[name] ?? (typeof target[name] === "function" ? target[name].bind(target) : target[name]),
    set: (target, name, value) => ((target[name] = value), true),
  });
}

/**
 * Draw on a canvas at the screen's resolution, now and whenever the island's controls, the
 * canvas's size or the theme change, and again once the hand font has loaded.
 * `paint(ctx, {width, height, colors})` draws in CSS pixels.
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
    context.font = `15px ${colors().hand}`; // sketched or plain, an island's text is in the hand font
    paint(sketchy(context), { width, height, colors: colors() });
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
  // Text drawn before the hand font arrives is drawn again in it (if it can't load, it stays as is).
  document.fonts.load(`15px ${colors().hand}`).then(redraw, () => {});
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

/** Name each checklist box by its item's own words (not those of a list nested in it): the theme
 *  puts the box in an empty label, so a screen reader would read "checkbox" and nothing else. */
function nameChecklists() {
  for (const box of document.querySelectorAll(".task-list-item input[type=checkbox]")) {
    const item = box.closest(".task-list-item").cloneNode(true);
    for (const nested of item.querySelectorAll("ul, ol")) nested.remove();
    box.setAttribute("aria-label", item.textContent.trim().replace(/\s+/g, " "));
  }
}

/** Mark each code block that draws with box drawing or blocks (the range lantern.css gives the code
 *  font's own cells), so its lines sit close enough for the vertical strokes to join (site.css). */
function markDrawings() {
  for (const code of document.querySelectorAll("pre > code")) {
    if (/[\u2500-\u259f]/.test(code.textContent)) code.classList.add("lt-drawing");
  }
}

/** Chart.js keeps the scales, hover, tooltips, gaps and animation; this plugin only draws the marks
 *  and the grid with rough.js, so they look sketched. A fixed seed keeps the strokes still between
 *  redraws, and the shapes are cached by their geometry, so hovering doesn't recompute them. */
const roughMarks = {
  id: "ltRough",
  beforeInit(chart) {
    chart.$rough = { canvas: rough.canvas(chart.canvas), cache: new Map() };
  },
  shape(chart, key, make) {
    const { cache } = chart.$rough;
    if (!cache.has(key)) {
      if (cache.size > 400) cache.clear();
      cache.set(key, make(chart.$rough.canvas.generator));
    }
    return cache.get(key);
  },
  beforeDatasetsDraw(chart) {
    const y = chart.scales.y;
    const area = chart.chartArea;
    const color = chart.options.ltGrid;
    for (const tick of y.ticks) {
      const at = Math.round(y.getPixelForValue(tick.value));
      const drawable = roughMarks.shape(chart, `g${at}|${area.left}|${area.right}|${color}`, (g) =>
        g.line(area.left, at, area.right, at, { stroke: color, strokeWidth: 0.8, roughness: 0.7, seed: 3 }));
      chart.$rough.canvas.draw(drawable);
    }
  },
  beforeDatasetDraw(chart, args) {
    const { meta, index } = args;
    const dataset = chart.data.datasets[index];
    const color = dataset.ltColor;
    const rc = chart.$rough.canvas;
    const draw = (key, make) => rc.draw(roughMarks.shape(chart, key, make));
    const r = (v) => Math.round(v);
    const ctx = chart.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.rect(chart.chartArea.left - 6, chart.chartArea.top - 6, chart.chartArea.width + 12, chart.chartArea.height + 12);
    ctx.clip();
    if (meta.type === "bar") {
      for (const bar of meta.data) {
        if (bar.skip || bar.y === undefined) continue;
        const top = Math.min(bar.y, bar.base);
        const height = Math.abs(bar.base - bar.y);
        draw(`b${index}|${r(bar.x)}|${r(top)}|${r(bar.width)}|${r(height)}|${color}`, (g) =>
          g.rectangle(bar.x - bar.width / 2, top, bar.width, height, {
            stroke: color, strokeWidth: 1.4, fill: color, fillStyle: "hachure", hachureGap: 5, hachureAngle: -41 + index * 60, roughness: 1.3, seed: 5 + index,
          }));
      }
    } else if (meta.type === "scatter") {
      for (const point of meta.data) {
        if (point.skip) continue;
        draw(`s${index}|${r(point.x)}|${r(point.y)}|${color}`, (g) =>
          g.circle(point.x, point.y, 10, { stroke: color, fill: color, fillStyle: "solid", roughness: 0.9, seed: 5 }));
      }
    } else {
      const runs = [];
      let run = [];
      for (const point of meta.data) {
        if (point.skip) {
          if (run.length) runs.push(run);
          run = [];
        } else run.push([point.x, point.y]);
      }
      if (run.length) runs.push(run);
      const yScale = chart.scales.y;
      const base = yScale.getPixelForValue(Math.max(yScale.min, Math.min(0, yScale.max)));
      const key = (points) => points.map(([x, y]) => `${r(x)},${r(y)}`).join(" ");
      runs.forEach((points, at) => {
        if (dataset.ltShade && points.length > 1) {
          ctx.globalAlpha = dataset.ltShade;
          draw(`a${index}|${key(points)}|${r(base)}|${color}`, (g) =>
            g.polygon([...points, [points.at(-1)[0], base], [points[0][0], base]], {
              stroke: "none", fill: color, fillStyle: "hachure", hachureGap: 7, fillWeight: 1, roughness: 1.1, seed: 7,
            }));
          ctx.globalAlpha = 1;
        }
        draw(`l${index}|${key(points)}|${color}`, (g) =>
          points.length > 1
            ? g.curve(points, { stroke: color, strokeWidth: 2.3, roughness: 1.5, bowing: 1.5, disableMultiStroke: true, seed: 9 + at })
            : g.circle(points[0][0], points[0][1], 7, { stroke: color, fill: color, fillStyle: "solid", seed: 9 }));
        const next = runs[at + 1];
        if (next) {
          const [x0, y0] = points.at(-1);
          const [x1, y1] = next[0];
          ctx.globalAlpha = 0.45;
          draw(`d${index}|${r(x0)},${r(y0)},${r(x1)},${r(y1)}|${color}`, (g) =>
            g.line(x0, y0, x1, y1, { stroke: color, strokeWidth: 1.2, strokeLineDash: [3, 6], roughness: 0.5, seed: 4 }));
          ctx.globalAlpha = 1;
        }
      });
    }
    // the point under the pointer
    for (const active of chart.getActiveElements()) {
      if (active.datasetIndex !== index || meta.type === "bar") continue;
      const { x, y } = active.element;
      ctx.beginPath();
      ctx.arc(x, y, 5, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.strokeStyle = chart.options.ltBackground;
      ctx.lineWidth = 2;
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
    return false; // Chart.js's own drawing of these marks is skipped
  },
};

/** How a chart's marks grow in when it is first drawn. */
const GROW = { duration: 900, easing: "easeOutQuart" };

/**
 * Chart.js's settings for a chart the renderer wrote (see lantern/chart.py). The marks grow in when
 * the chart is first drawn; a theme change recolours it without animating (drawCharts).
 */
function chartSettings(spec, palette) {
  const hand = palette.hand;
  const scatter = spec.type === "scatter";
  const bar = spec.type === "bar";
  const area = spec.type === "area";
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  // A gap in the data is drawn as a faint dashed bridge, so the line reads on but the gap shows.
  const gap = (ctx, value) => (ctx.p0.skip || ctx.p1.skip ? value : undefined);
  const datasets = spec.series.map((series, index) => {
    const color = palette.series[index % palette.series.length]; // #rrggbb, so an alpha can be appended
    const fade = (context) => {
      const { chart } = context;
      const { ctx, chartArea } = chart;
      if (!chartArea) return `${color}00`;
      const g = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
      g.addColorStop(0, `${color}${area ? "55" : "26"}`);
      g.addColorStop(1, `${color}00`);
      return g;
    };
    return {
      ltColor: color,
      ltShade: scatter || bar ? 0 : area ? 0.6 : spec.series.length === 1 ? 0.3 : 0,
      label: series.name,
      data: scatter ? series.values.map((y, at) => ({ x: spec.x[at], y })) : series.values,
      borderColor: color,
      backgroundColor: bar ? `${color}cc` : scatter ? `${color}b3` : fade,
      hoverBackgroundColor: color,
      fill: false, // the plugin shades the area itself
      borderWidth: bar ? 0 : 2.25,
      borderRadius: bar ? 4 : 0,
      maxBarThickness: 40,
      pointRadius: scatter ? 4 : 0,
      pointHoverRadius: 5,
      pointHoverBorderWidth: 2,
      pointHoverBorderColor: palette.background,
      pointBackgroundColor: color,
      tension: 0.35,
      cubicInterpolationMode: "monotone",
      spanGaps: true,
      segment: { borderDash: (ctx) => gap(ctx, [3, 5]), borderColor: (ctx) => gap(ctx, `${color}66`) },
    };
  });
  const axis = (title, type, isX) => ({
    type,
    beginAtZero: !isX && (bar || area),
    title: { display: title !== "", text: title, color: palette.muted, font: { family: hand, size: 14 }, padding: 8 },
    ticks: { color: palette.muted, font: { family: hand, size: 13 }, padding: 8, maxTicksLimit: isX ? 8 : 6 },
    grid: { display: false },
    border: { display: isX, color: palette.grid, dash: isX ? [] : [2, 4] },
  });
  return {
    type: area ? "line" : spec.type,
    data: { labels: scatter ? undefined : spec.x, datasets },
    plugins: globalThis.rough === undefined ? [] : [roughMarks],
    options: {
      ltGrid: palette.grid,
      ltBackground: palette.background,
      responsive: true,
      maintainAspectRatio: false,
      animation: still ? false : GROW,
      animations: still || bar || scatter ? {} : {
        y: { ...GROW, from: (ctx) => ctx.chart.scales.y?.getPixelForValue(ctx.chart.scales.y.min) },
      },
      layout: { padding: { top: 4, right: 8 } },
      interaction: { mode: scatter ? "nearest" : "index", intersect: false },
      font: { family: hand },
      plugins: {
        legend: {
          display: spec.series.length > 1,
          align: "start",
          labels: { color: palette.text, usePointStyle: true, pointStyle: "circle", boxWidth: 7, boxHeight: 7, padding: 16, font: { family: hand, size: 15 } },
        },
        tooltip: {
          animation: { duration: palette.quick }, // follows the pointer at the kit's hover pace
          backgroundColor: palette.surface,
          borderColor: palette.border,
          borderWidth: 1,
          titleColor: palette.text,
          bodyColor: palette.text,
          titleFont: { family: hand, size: 13, weight: "400" },
          bodyFont: { family: hand, size: 15 },
          padding: 10,
          cornerRadius: 6,
          boxPadding: 4,
          usePointStyle: true,
          caretSize: 0,
          displayColors: spec.series.length > 1,
        },
      },
      scales: { x: axis(spec.x_label, scatter ? "linear" : "category", true), y: axis(spec.y_label, "linear", false) },
    },
  };
}

/** Draw each `lantern-chart` block when it first scrolls into view; hover and tap show the values. */
function drawCharts() {
  const Chart = globalThis.Chart;
  if (Chart === undefined) return;
  const seen = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      seen.unobserve(entry.target);
      entry.target.lanternDraw();
    }
  }, { threshold: 0.25 });
  for (const figure of document.querySelectorAll("figure.lt-chart")) {
    const spec = JSON.parse(figure.querySelector('script[type="application/json"]').textContent);
    const box = document.createElement("div");
    box.className = "lt-chart-box";
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", spec.name);
    box.append(canvas);
    figure.append(box);
    let chart;
    figure.lanternDraw = async () => {
      // The labels are measured as they are drawn; without the font they fall back to the next one.
      await document.fonts.load(`14px ${colors().hand}`).catch(() => {});
      chart = new Chart(canvas, chartSettings(spec, colors())); // the theme may have changed meanwhile
    };
    seen.observe(figure);
    onThemeChange(() => {
      if (chart === undefined) return;
      // Recoloured in place, in one step: not grown in again, and the tooltip still glides.
      const { data, options } = chartSettings(spec, colors());
      chart.data = data;
      chart.options = options;
      chart.update("none");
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

/** After this long without the reader touching the page, the logo's flame goes out. */
const IDLE_AFTER = 2 * 60 * 1000;

/**
 * Mark <html> with `data-lt-idle` while the reader is away: after IDLE_AFTER without input, or
 * while the tab is in the background. Any input, or the tab coming back, clears it (site.css lights
 * the flame again). Input only records the time; one timer checks it, so moving the mouse is free.
 */
function watchIdle() {
  const root = document.documentElement;
  let last = Date.now();
  let timer = 0;
  const check = () => {
    const left = last + IDLE_AFTER - Date.now();
    if (left > 0) timer = setTimeout(check, left);
    else root.dataset.ltIdle = "";
  };
  const active = () => {
    last = Date.now();
    if (root.hasAttribute("data-lt-idle")) {
      delete root.dataset.ltIdle;
      flicker(); // lit again, it flickers
      clearTimeout(timer);
      timer = setTimeout(check, IDLE_AFTER);
    }
  };
  for (const event of ["pointermove", "pointerdown", "keydown", "wheel", "scroll", "touchstart"]) {
    addEventListener(event, active, { passive: true, capture: true });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(timer);
      root.dataset.ltIdle = "";
    } else active();
  });
  if (document.hidden) root.dataset.ltIdle = "";
  else timer = setTimeout(check, IDLE_AFTER);
}

/** How long one burst of the flame's flicker lasts: site.css's lt-flicker on the outer flame. */
const FLICKER_FOR = 2400;
/** The still spell between bursts: at least this long, and up to FLICKER_SPREAD more. */
const FLICKER_EVERY = 15000;
const FLICKER_SPREAD = 5000;
let flickerTimer = 0;

/**
 * Make the lit flame flicker for one burst (site.css animates it while `data-lt-flicker` is on
 * <html>), then wait a still spell before the next. A flame that is out, or one mid-burst, is left
 * alone. Bursts rather than a flicker without end, because Chrome draws every frame while an
 * animation runs; between bursts it draws none.
 */
function flicker() {
  const root = document.documentElement;
  clearTimeout(flickerTimer);
  if (!root.hasAttribute("data-lt-idle") && !root.hasAttribute("data-lt-flicker")) {
    root.dataset.ltFlicker = "";
    setTimeout(() => delete root.dataset.ltFlicker, FLICKER_FOR);
  }
  flickerTimer = setTimeout(flicker, FLICKER_FOR + FLICKER_EVERY + Math.random() * FLICKER_SPREAD);
}

/**
 * Have the service worker (offline.js, at the top of the site) keep a copy of the site, asked on
 * each visit while the site can be reached; it saves only a version it doesn't have. Where the browser has no service workers, or won't
 * register one (a plain-HTTP address other than this machine's), pages are read as before.
 */
function keepOfflineCopy() {
  if (!("serviceWorker" in navigator)) return;
  const fromCopy = document.querySelector(".lt-offline") !== null; // this page is the copy: the site can't be reached
  if (fromCopy) reloadWhenReachable();
  navigator.serviceWorker
    .register(new URL("../../offline.js", import.meta.url))
    .then(() => navigator.serviceWorker.ready)
    .then((registration) => {
      if (!fromCopy) registration.active.postMessage("save");
    })
    .catch(() => {});
}

const ASK_WAIT_MS = 4000;

/**
 * On a page the saved copy answered, ask the site again whenever the page comes back into view or
 * the connection returns, and load the page from the site once it answers. A page opened from the
 * home screen has no reload, and a phone resumes the page it last showed, so without this the copy
 * stays up after the site is back. The worker never answers its list (offline.json) from the copy,
 * so fetching it asks the site itself. A request the site doesn't answer within ASK_WAIT_MS is given
 * up, so it doesn't hold a connection, and the next event asks again.
 */
function reloadWhenReachable() {
  const list = new URL("../../offline.json", import.meta.url);
  const ask = async () => {
    try {
      const answer = await fetch(list, { cache: "no-store", signal: AbortSignal.timeout(ASK_WAIT_MS) });
      if (answer.ok) location.reload();
    } catch {
      // still out of reach: the copy stays
    }
  };
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") ask();
  });
  window.addEventListener("online", ask);
}

keepOfflineCopy();
startShare();
watchIdle();
flicker();
document.addEventListener("pointerover", (event) => {
  if (event.target instanceof Element && event.target.closest(".md-logo")) flicker();
});
nameIslands();
nameChecklists();
markDrawings();
renderMath();
drawCharts();
localDates();
const projects = document.querySelector(".md-typeset ul.lt-projects");
if (projects !== null) startHome(projects);
const note = document.querySelector("[data-lantern-note]");
if (note !== null) startThreads(note);
