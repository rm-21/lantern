"""HTML, island, script and data block rules, including the bypass tricks the lint is meant to catch."""

import json
from importlib import resources

import pytest
from helpers import Run, note, rules

from lantern.check.manifest import parse_manifest
from lantern.check.script import code_only

GOOD_ISLAND = """\
<div class="lt-island" id="merge-sim" data-title="How a merge combines parts">
  <canvas class="lt-canvas" width="300"></canvas>
  <noscript>Parts merge pairwise until one remains.</noscript>
  <script type="module">
    // fetch would be refused, but this is a comment
    const el = lantern.island("merge-sim");
    const s = lantern.slider(el, {label: "fetch parts", min: 2, max: 20, value: 6});

    lantern.draw(el.querySelector("canvas"), ctx => { if (s.value < 3 && ctx) {} });
    document.createElement("p");
  </script>
</div>
"""


def island(script: str, *, attrs: str = 'id="sim" data-title="Sim"', inner: str = "") -> str:
    return f'<div class="lt-island" {attrs}>\n{inner}<script type="module">\n{script}\n</script>\n</div>\n'


def test_good_island_and_details_pass(run: Run) -> None:
    body = f"Intro.\n\n{GOOD_ISLAND}\n<details open>\n<summary>More</summary>\n\nHidden text.\n\n</details>\n"
    assert run({"orbit/a.md": note(body)}) == []


def test_html_outside_islands(run: Run) -> None:
    body = 'A <span>x</span> and <details class="x">\n\n<script>alert(1)</script>\n\n<div>block</div>\n'
    assert rules(run({"orbit/a.md": note(body)})) == [
        ("orbit/a.md", 6, "html"),
        ("orbit/a.md", 6, "html"),
        ("orbit/a.md", 8, "html"),
        ("orbit/a.md", 10, "html"),
    ]


def test_island_div_needs_id_and_title_and_unique_ids(run: Run) -> None:
    body = island("", attrs='data-title="No id"') + "\n" + island("", attrs='id="Bad Id"') + "\n"
    body += island("", attrs='id="sim" data-title="A"') + "\n"
    body += island("", attrs='id="sim" data-title="B"')
    found = rules(run({"orbit/a.md": note(body)}))
    assert found == [
        ("orbit/a.md", 6, "island"),
        ("orbit/a.md", 12, "island"),
        ("orbit/a.md", 12, "island"),
        ("orbit/a.md", 24, "island"),
    ]


def test_island_tags_attributes_classes_and_urls(run: Run) -> None:
    inner = (
        '<iframe src="https://example.com"></iframe>\n'
        '<p onclick="x()" style="color:red" class="lt-canvas big">t</p>\n'
        '<a href="javascript:alert(1)">a</a> <a href="//evil.example">b</a> <a href="https://ok.example">c</a>\n'
        '<img src="data:image/png;base64,AAAA" alt="x"> <a href="../other.md">d</a>\n'
        '<a href="java&#9;script:alert(1)">e</a> <a href=" \\\\evil.example">f</a>\n'
    )
    found = rules(run({"orbit/a.md": note(island("", inner=inner))}))
    assert found == [("orbit/a.md", line, "island") for line in (7, 8, 8, 8, 9, 9, 10, 11, 11)]


def test_island_attributes_follow_the_manifest(run: Run) -> None:
    inner = '<p data-x="1" aria-label="l">ok</p>\n<p foo="1">t</p>\n<a target="_blank" href="a.md">a</a>\n'
    found = run({"orbit/a.md": note(island("", inner=inner))})
    assert [(finding.line, finding.message) for finding in found] == [
        (8, "attribute 'foo' isn't allowed on <p>"),
        (9, "attribute 'target' isn't allowed on <a>"),
    ]


def test_prose_details_attributes_follow_the_manifest(run: Run) -> None:
    body = '<details open>\n<summary id="s">More</summary>\n\nText.\n\n</details>\n'
    found = run({"orbit/a.md": note(body)})
    assert [(finding.line, finding.message) for finding in found] == [(7, "attribute 'id' isn't allowed on <summary>")]


def test_script_must_be_a_module(run: Run) -> None:
    body = '<div class="lt-island" id="s" data-title="S">\n<script>\nlet a = 1;\n</script>\n</div>\n'
    assert rules(run({"orbit/a.md": note(body)})) == [("orbit/a.md", 7, "island-script")]


def test_unclosed_island(run: Run) -> None:
    body = '<div class="lt-island" id="s" data-title="S">\n<p>t</p>\n'
    assert rules(run({"orbit/a.md": note(body)})) == [("orbit/a.md", 6, "island")]


@pytest.mark.parametrize(
    "code",
    [
        'fetch("https://example.com/x?" + data)',
        "new XMLHttpRequest()",
        "navigator.sendBeacon(u, d)",
        "localStorage.setItem(k, v)",
        "document.cookie",
        "location.href = u",
        "top.location = u",
        'window.open("https://example.com")',
        "open(u)",
        "history.pushState({}, '', u)",
        'eval("x")',
        'new Function("return 1")',
        'import("https://example.com/m.js")',
        'import x from "https://example.com/m.js"',
        '[].constructor.constructor("return this")()',
        'setTimeout("doIt()", 10)',
        'window["fe" + "tch"](u)',
        "globalThis[name](u)",
        'self["loc" + "ation"]',
        "f\\u0065tch(u)",
        "const t = `${fetch(u)}`",
        "navigation.navigate(u)",
        "new Worker(u)",
        "navigator.serviceWorker.register(u)",
        "caches.open(k)",
        "parent.postMessage(m, '*')",
        "const r = /'/; fetch(u)",
        "const r = /\\/\\//; fetch(u)",
        "if (/[/'']/.test(s)) fetch(u)",
        "x = i++ / 2; fetch(u)",
        "x = i-- / 2; fetch(u)",
    ],
)
def test_refused_script_code(run: Run, code: str) -> None:
    found = run({"orbit/a.md": note(island(code))})
    assert {finding.rule for finding in found} == {"island-script"}
    assert {finding.line for finding in found} == {8}


@pytest.mark.parametrize(
    "code",
    [
        'el.querySelector("canvas").getContext("2d")',
        "const parent = el.parentElement; const history = [1, 2];",
        "details.open = true; el.open()",
        "setTimeout(() => draw(), 10); requestAnimationFrame(step)",
        'const label = "fetch the data"; /* window.open */',
        "document.createElement('p')",
    ],
)
def test_allowed_script_code(run: Run, code: str) -> None:
    assert run({"orbit/a.md": note(island(code))}) == []


@pytest.mark.parametrize("code", ["window\n  .open(u)", "history\n  .pushState({}, '', u)"])
def test_refused_code_split_across_lines_is_found_on_its_first_line(run: Run, code: str) -> None:
    assert rules(run({"orbit/a.md": note(island(code))})) == [("orbit/a.md", 8, "island-script")]


def test_line_numbers_survive_an_unterminated_string(run: Run) -> None:
    found = run({"orbit/a.md": note(island("var s = 'abc\nfetch(u)"))})
    assert rules(found) == [("orbit/a.md", 9, "island-script")]


def test_line_numbers_survive_a_string_continued_over_a_newline(run: Run) -> None:
    found = run({"orbit/a.md": note(island("const a = 'one \\\ntwo';\nfetch(u)"))})
    assert rules(found) == [("orbit/a.md", 10, "island-script")]


def test_code_only_keeps_divisions_and_skips_regex_literals() -> None:
    assert code_only("a = b / c / d; e = /x'y\\/z/g.test(s); f(1)") == 'a = b / c / d; e = "".test(s); f(1)'


def test_long_scripts_check_in_linear_time(run: Run) -> None:
    script = "a = b / c;\n" * 20_000 + "fetch(u); " * 20_000 + "x/" * 50_000
    assert {finding.rule for finding in run({"orbit/a.md": note(island(script))})} == {"island-script"}


def test_code_only_keeps_lines_and_template_expressions() -> None:
    source = 'a(\'x\'); // c\nb("y\\"z") /* m\nm */ `t ${c(`u ${d}`)} v`\n'
    assert code_only(source) == 'a(""); \nb("") \n "" c("" d ) \n'


def test_data_blocks(run: Run) -> None:
    body = (
        "```lantern-chart\ntype: line\ndata: [[1, 2], [2, 3]]\nx: {label: Day}\n```\n\n"
        "```lantern-chart\ntype: pie\ncolour: red\n```\n\n"
        "```lantern-chart\ntype: bar\nfile: assets/d.csv\ndata: []\ntitle: <b>x</b>\n```\n\n"
        "```lantern-chart\ntype: area\nfile: assets/gone.csv\n```\n\n"
        "```lantern-chart\ntype: [\n```\n\n"
        "```lantern-chart\ntype: scatter\nfile: assets/d.csv\n```\n"
    )
    found = run({"orbit/a.md": note(body), "orbit/assets/d.csv": "a,b\n1,2\n"})
    assert [
        (finding.line, finding.message.removeprefix("lantern-chart: ")) for finding in found
    ] == [  # sorted by message
        (12, "'type' must be one of line, bar, area, scatter"),
        (12, "give exactly one of 'data' or 'file'"),
        (12, "unknown field 'colour'"),
        (17, "data blocks can't contain HTML"),
        (17, "give exactly one of 'data' or 'file'"),
        (24, "file assets/gone.csv doesn't exist"),
        (29, "this lantern-chart block isn't valid YAML: expected the node content, but found '<stream end>' (line 1)"),
    ]


def test_a_missing_chart_file_hints_at_include_and_a_misplaced_one_says_where_it_belongs(run: Run) -> None:
    body = "```lantern-chart\ntype: bar\nfile: assets/d.csv\n```\n\n```lantern-chart\ntype: bar\nfile: d.csv\n```\n"
    found = run({"orbit/a.md": note(body), "orbit/d.csv": "a,b\n1,2\n"})
    assert [(finding.message, finding.fix) for finding in found if finding.rule == "data-block"] == [
        (
            "lantern-chart: file assets/d.csv doesn't exist",
            "fix the path, which is relative to this note; if the file is there, lantern.yaml's include must "
            "cover it ('assets/**' for the assets folder)",
        ),
        (
            "lantern-chart: file d.csv must be a .csv or .json file in this project's assets/ folder",
            "fix the path; it is relative to this note",
        ),
    ]


def test_chart_data_is_read_and_its_problems_reported(run: Run) -> None:
    body = (
        "```lantern-chart\ntype: line\ndata: [[1, 2], [2]]\n```\n\n"
        "```lantern-chart\ntype: bar\nfile: assets/d.csv\n```\n\n"
        "```lantern-chart\ntype: line\nfile: assets/ok.json\nx: {label: Day, unit: s}\n```\n"
    )
    found = run({"orbit/a.md": note(body), "orbit/assets/d.csv": "a,b\n1,x\n", "orbit/assets/ok.json": "[[1, 2]]"})
    assert [(finding.line, finding.rule, finding.message, finding.fix) for finding in found] == [
        (6, "data-block", "lantern-chart: data: row 2 doesn't have 2 values like the first", "make them match"),
        (
            11,
            "data-block",
            "lantern-chart: d.csv: row 1 has 'x' where a number belongs",
            "write a number, or leave it empty for a gap",
        ),
        (16, "data-block", "lantern-chart: 'x' has an unknown field 'unit'", "give only label"),
    ]


def test_manifest_refuses_an_unknown_field_type() -> None:
    text = (resources.files("lantern") / "kit/manifest.json").read_text(encoding="utf-8")
    data = json.loads(text)
    data["data_blocks"]["lantern-chart"]["fields"]["title"]["type"] = "number"
    with pytest.raises(ValueError, match=r"lantern-chart\.title has type 'number'"):
        parse_manifest(json.dumps(data))


def test_manifest_refuses_names_it_doesnt_define() -> None:
    text = (resources.files("lantern") / "kit/manifest.json").read_text(encoding="utf-8")
    data = json.loads(text)
    data["classes"].remove("lt-island")
    with pytest.raises(ValueError, match="island class 'lt-island' must be one of 'classes'"):
        parse_manifest(json.dumps(data))
    data = json.loads(text)
    data["data_blocks"]["lantern-chart"]["required"].append("colour")
    with pytest.raises(ValueError, match="lantern-chart names 'colour', which isn't one of its fields"):
        parse_manifest(json.dumps(data))


def test_island_id_cant_be_a_heading_anchor(run: Run) -> None:
    body = "## Merge sim\n\n" + island("", attrs='id="merge-sim" data-title="Sim"')
    assert rules(run({"orbit/a.md": note(body)})) == [("orbit/a.md", 8, "island")]
