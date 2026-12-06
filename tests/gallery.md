One example of everything the kit gives a note. The gallery is the kit's test: the browser tests
publish it as a note and draw it (DESIGN.md §7.1). Its source is `tests/gallery.md`, which passes
`lantern check` like any note.

## Text

Paragraphs with *emphasis*, **strong text**, `inline code` and a [link](https://example.com/).
A footnote, too.[^1]

- A list
- with items
    1. and a numbered one inside

- [x] A checklist item done
- [ ] and one still to do
    - [ ] with a step inside it

| Term | Meaning |
|------|---------|
| Island | A small interactive block inside a note |
| Thread | A conversation on one passage |

[^1]: Footnotes gather at the end of the page.

## Callouts

> [!note]
> A note callout, written as a GitHub-style quote.

> [!warning]
> A warning callout.

## A foldable section

<details>
<summary>Why some sections fold</summary>

Long digressions stay out of the way until they are wanted, and their **Markdown** still renders.

</details>

## Code

```python
def merge(left: list[int], right: list[int]) -> list[int]:
    """Merge two sorted lists into one."""
    return sorted(left + right)
```

```text
┌──────┐  ┌────┐
│ left │──┤ ok │
└──────┘  └────┘
+------+  +----+
```

## Maths

Inline, $e^{i\pi} + 1 = 0$, and on its own line:

$$
\sum_{k=1}^{n} k = \frac{n(n+1)}{2}
$$

## Diagrams

```mermaid
graph LR
  Write[Write a note] --> Publish[lantern publish]
  Publish --> Read[Read on the site]
  Read --> Ask[Discuss a passage]
  Ask --> Write
```

## Charts

A line chart, its rows as mappings: the first field is x, each other field a series.

```lantern-chart
type: line
title: Requests per day
data:
  - {day: Mon, GET: 120, POST: 40}
  - {day: Tue, GET: 150, POST: 52}
  - {day: Wed, GET: 135, POST: 47}
  - {day: Thu, GET: 170, POST: 61}
  - {day: Fri, GET: 160, POST: 58}
x: {label: Day}
y: {label: Requests}
```

A bar chart, its rows as lists: x, then the value.

```lantern-chart
type: bar
title: Notes per project
data:
  - [orbit, 12]
  - [lantern, 8]
  - [kiln, 5]
y: {label: Notes}
```

An area chart, with a gap where a value is missing.

```lantern-chart
type: area
title: Cache hits
data:
  - [1, 40]
  - [2, 55]
  - [3, null]
  - [4, 70]
  - [5, 76]
x: {label: Minute}
y: {label: Hits}
```

A scatter chart: x values are numbers.

```lantern-chart
type: scatter
title: Size against build time
data:
  - [100, 0.4]
  - [250, 0.9]
  - [400, 1.3]
  - [600, 2.4]
x: {label: Pages}
y: {label: Seconds}
```

A chart can read its rows from a CSV or JSON file in its project's `assets/` folder instead:
`file: assets/requests.csv`, with a header row naming the columns.

## Islands

An island is a block of HTML built from the kit's classes and the `lantern` API.

<div class="lt-island" id="gallery-merge" data-title="Parts merging pairwise">
  <canvas class="lt-canvas"></canvas>
  <noscript>Parts merge pairwise until one remains.</noscript>
  <script type="module">
    const el = lantern.island("gallery-merge");
    const parts = lantern.slider(el, {label: "Parts", min: 2, max: 32, value: 8});
    lantern.draw(el.querySelector("canvas"), (ctx, {width, height, colors}) => {
      let count = parts.value;
      const rows = [];
      while (count > 1) {
        rows.push(count);
        count = Math.ceil(count / 2);
      }
      rows.push(1);
      const rowHeight = height / rows.length;
      rows.forEach((n, row) => {
        const gap = 4;
        const w = (width - gap * (n + 1)) / n;
        ctx.fillStyle = colors.series[row % colors.series.length];
        for (let i = 0; i < n; i += 1) {
          ctx.fillRect(gap + i * (w + gap), row * rowHeight + gap, w, rowHeight - 2 * gap);
        }
      });
    });
  </script>
</div>
