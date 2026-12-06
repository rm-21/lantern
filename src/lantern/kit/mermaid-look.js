// mermaid-look.js: diagrams drawn by hand, in the kit's colours, with labels that wrap at any zoom
// (DESIGN.md §7.5).
//
// Loaded right after the vendored Mermaid, before the theme's bundle initialises it and draws the
// diagrams. Mermaid bakes colours into its SVG, so it draws in marker colours that are swapped for
// CSS values (the theme's Mermaid variables, which lantern.css sets from the kit's tokens, or the
// tokens themselves): in the SVG's own style sheet and style attributes, and, where they sit in
// its other attributes, which can't take a var(), by CSS. A diagram then follows the light and
// dark switch without being drawn again.
(() => {
  // Each marker: the colour Mermaid is given, the theme variables that take it (`xyChart.x` is x
  // inside xyChart), the CSS value it becomes, and, where it differs, what a stroke in it becomes
  // (rough.js hatches a fill with strokes). Every colour Mermaid would work out from another is
  // given, as it can't work one out from a marker. `numbered("git#", 0, 8)` is git0 to git7.
  const numbered = (name, from, to) => Array.from({ length: to - from }, (_, i) => name.replace("#", from + i));
  const SERIES = ["#191a1b", "#1c1d1e", "#1f2021", "#222324", "#252627", "#28292a"];
  const MARKERS = [
    { color: "#010203", value: "var(--md-mermaid-node-bg-color)",
      stroke: "stroke: var(--md-mermaid-node-fg-color) !important; stroke-opacity: 0.3;",
      variables: ["background", "primaryColor", "secondaryColor", "mainBkg", "nodeBkg", "stateBkg", "compositeTitleBackground",
        "taskBkgColor", "sectionBkgColor", "sectionBkgColor2", "attributeBackgroundColorOdd", "rowOdd", "edgeLabelBackground",
        "faceColor", "requirementBackground", "tagLabelBackground", "commitLabelBackground", "quadrant1Fill", "quadrant3Fill",
        ...numbered("gitInv#", 0, 8)] },
    { color: "#040506", value: "var(--md-mermaid-node-fg-color)",
      variables: ["primaryBorderColor", "secondaryBorderColor", "tertiaryBorderColor", "nodeBorder", "clusterBorder",
        "compositeBorder", "noteBorderColor", "taskBorderColor", "activeTaskBorderColor", "requirementBorderColor",
        "tagLabelBorder", "quadrantPointFill", ...numbered("cScalePeer#", 0, 12)] },
    { color: "#070809", value: "var(--md-mermaid-label-fg-color)",
      variables: ["primaryTextColor", "secondaryTextColor", "tertiaryTextColor", "textColor", "titleColor",
        "noteTextColor", "stateLabelColor", "transitionLabelColor", "classText", "taskTextColor",
        "taskTextDarkColor", "taskTextLightColor", "taskTextOutsideColor", "pieTitleTextColor",
        "pieSectionTextColor", "pieLegendTextColor", "requirementTextColor", "relationLabelColor", "commitLabelColor",
        "tagLabelColor", "branchLabelColor", "quadrantPointTextFill", "quadrantXAxisTextFill", "quadrantYAxisTextFill",
        "quadrantTitleFill", ...numbered("quadrant#TextFill", 1, 5), ...numbered("cScaleInv#", 0, 12), "xyChart.titleColor",
        "xyChart.dataLabelColor", "xyChart.legendTextColor", "xyChart.xAxisTitleColor", "xyChart.xAxisLabelColor",
        "xyChart.yAxisTitleColor", "xyChart.yAxisLabelColor"] },
    { color: "#0a0b0c", value: "var(--md-mermaid-edge-color)",
      variables: ["lineColor", "arrowheadColor", "transitionColor", "relationColor", "doneTaskBorderColor", "gridColor",
        "pieStrokeColor", "pieOuterStrokeColor", "quadrantInternalBorderStrokeFill", "quadrantExternalBorderStrokeFill",
        ...numbered("cScaleLabel#", 0, 12), // also a timeline's lines
        "xyChart.xAxisTickColor", "xyChart.xAxisLineColor", "xyChart.yAxisTickColor", "xyChart.yAxisLineColor"] },
    { color: "#0d0e0f", value: "var(--md-mermaid-label-bg-color)", // the frame a diagram sits on
      stroke: "stroke: var(--md-mermaid-node-fg-color) !important; stroke-opacity: 0.1;",
      variables: ["tertiaryColor", "clusterBkg", "compositeBackground", "altBackground", "labelBackgroundColor",
        "altSectionBkgColor", "excludeBkgColor", "doneTaskBkgColor", "attributeBackgroundColorEven", "rowEven",
        "relationLabelBackground", "quadrant2Fill", "quadrant4Fill", "xyChart.backgroundColor"] },
    { color: "#101112", value: "var(--lt-wash-strong)", variables: ["noteBkgColor", "activeTaskBkgColor"] },
    { color: "#131415", value: "var(--lt-warning)", variables: ["critBorderColor", "todayLineColor"] },
    { color: "#161718", value: "var(--lt-warning-background)", variables: ["critBkgColor"] },
    // Text on a series colour (below).
    { color: "#2b2c2d", value: "var(--lt-on-accent)", variables: numbered("gitBranchLabel#", 0, 8) },
    // What comes in turns (a pie's slices, a mindmap's or timeline's sections, git branches, a
    // journey's sections) in the charts' series colours. A journey's people and faces have colours
    // typed into Mermaid's code, so the CSS below gives them theirs.
    ...SERIES.map((color, i) => ({
      color, value: `var(--lt-series-${i + 1})`,
      variables: [`pie${i + 1}`, `pie${i + 7}`, `cScale${i}`, `cScale${i + 6}`, `git${i}`, `fillType${i}`,
        ...(i < 2 ? [`git${i + 6}`, `fillType${i + 6}`] : [])],
    })),
  ];
  const css = `
    ${MARKERS.map(({ color, value, stroke }) => `
    [fill="${color}"] { fill: ${value} !important; }
    [stroke="${color}"] { ${stroke || `stroke: ${value} !important;`} }`).join("")}
    ${numbered("#", 0, 12).map((i) => `.actor-${i} { fill: var(--lt-series-${(i % 6) + 1}) !important; }`).join(" ")}
    [class^="actor-"], .task-line, .mouth, .face, .task, .journey-section { stroke: var(--md-mermaid-edge-color) !important; }
    .face + g circle { fill: var(--md-mermaid-edge-color) !important; stroke: var(--md-mermaid-edge-color) !important; }
    .node rect, .node polygon { rx: 8px; ry: 8px; }
    .node .label-container { stroke-width: 1.3px; }
    .flowchart-link { stroke-width: 1.4px; }
    .marker, .marker path { fill: var(--md-mermaid-edge-color) !important; stroke: var(--md-mermaid-edge-color) !important; }
    .nodeLabel, .label, .edgeLabel { color: var(--md-mermaid-label-fg-color) !important; fill: var(--md-mermaid-label-fg-color) !important; font-size: 17px; }
    .timeline-node text, .mindmap-node :is(.label, .nodeLabel), .journey-section :is(.label, text), .task :is(.label, text),
    .branchLabel text { color: var(--lt-on-accent) !important; fill: var(--lt-on-accent) !important; } /* on a series colour */
  `;
  const themeVariables = { xyChart: { plotColorPalette: SERIES.join(",") } };
  for (const { color, variables } of MARKERS) {
    for (const name of variables) {
      const [outer, inner] = name.split(".");
      if (inner) themeVariables[outer][inner] = color;
      else themeVariables[name] = color;
    }
  }
  // A marker colour as a value in the SVG's style sheet or a style attribute, written as Mermaid
  // writes it there: hex, or rgb() (the CSS above swaps the ones in other attributes).
  const rgb = (color) => `rgb(${[1, 3, 5].map((at) => parseInt(color.slice(at, at + 2), 16)).join(", ")})`;
  const swaps = Object.fromEntries(MARKERS.flatMap(({ color, value }) => [[color, value], [rgb(color), value]]));
  const declared = new RegExp(`(:\\s*)(${Object.keys(swaps).map((spelt) => spelt.replace(/[()]/g, "\\$&")).join("|")})`, "gi");
  const hand = () => getComputedStyle(document.body).getPropertyValue("--lt-font-hand").trim();

  // Mermaid wraps a label only when its measured width equals the wrapping width exactly. At a zoom
  // that isn't a whole number of device pixels (110% on a Retina screen) the browser measures
  // 119.99999 for 120, so the label stays on one line and runs out of its box. While Mermaid draws,
  // what it measures is rounded to the browser's own layout unit, 1/64 px.
  let rendering = 0;
  const measure = Element.prototype.getBoundingClientRect;
  const snap = (length) => Math.round(length * 64) / 64;
  Element.prototype.getBoundingClientRect = function () {
    const box = measure.call(this);
    return rendering === 0 ? box : new DOMRect(snap(box.x), snap(box.y), snap(box.width), snap(box.height));
  };

  // Mermaid measures labels as it draws, so the hand font is loaded first (if it can't be, the
  // diagram is drawn in the next font).
  const draw = mermaid.render.bind(mermaid);
  mermaid.render = async (...args) => {
    await document.fonts.load(`16px ${hand()}`).catch(() => {});
    rendering += 1;
    let drawn;
    try {
      drawn = await draw(...args);
    } finally {
      rendering -= 1;
    }
    // A wide diagram keeps a readable size and scrolls sideways rather than shrinking.
    drawn.svg = drawn.svg
      .replace(/max-width: ([\d.]+)px;/, (all, width) => `${all} min-width: min(${width}px, 540px);`)
      .replace(/<style>[^]*?<\/style>|style="[^"]*"/g, (style) => style.replace(declared, (all, colon, marker) => colon + swaps[marker.toLowerCase()]));
    return drawn;
  };

  const initialize = mermaid.initialize.bind(mermaid);
  mermaid.initialize = (config) => {
    const font = hand();
    initialize({
      ...config,
      theme: "base",
      look: "handDrawn",
      handDrawnSeed: 7, // the same strokes on every visit
      fontFamily: font,
      flowchart: { curve: "basis", nodeSpacing: 42, rankSpacing: 48, padding: 14 },
      journey: { ...config.journey, titleFontFamily: font },
      themeVariables: { ...themeVariables, fontFamily: font, fontSize: "16px" },
      themeCSS: (config.themeCSS || "") + css,
    });
  };
})();
