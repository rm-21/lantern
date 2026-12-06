"""Reading ``lantern-chart`` blocks into charts (DESIGN.md §7.2)."""

from datetime import date
from pathlib import PurePosixPath

import pytest

from lantern import chart
from lantern.chart import ChartError, Series, read_chart

CSV = PurePosixPath("orbit/assets/calls.csv")
JSON = PurePosixPath("orbit/assets/calls.json")


def test_list_rows_take_their_one_series_name_from_the_y_label() -> None:
    drawn = read_chart({"type": "line", "data": [["Mon", 1], ["Tue", 2.5]], "y": {"label": "Calls"}}, None)
    assert drawn.x == ("Mon", "Tue")
    assert drawn.series == (Series("Calls", (1.0, 2.5)),)
    assert drawn.name == "Calls"


def test_list_rows_with_several_series_are_numbered() -> None:
    drawn = read_chart({"type": "bar", "data": [[1, 2, 3]]}, None)
    assert [series.name for series in drawn.series] == ["Series 1", "Series 2"]
    assert drawn.x == ("1",)
    assert drawn.name == "Chart"


def test_mapping_rows_name_x_then_their_series() -> None:
    rows = [{"day": date(2026, 12, 1), "GET": 1, "POST": None}, {"day": date(2026, 12, 2), "GET": 2, "POST": 3}]
    drawn = read_chart({"type": "area", "data": rows, "x": {"label": "Day"}, "y": {"label": "Calls"}}, None)
    assert drawn.x == ("2026-12-01", "2026-12-02")
    assert drawn.series == (Series("GET", (1.0, 2.0)), Series("POST", (None, 3.0)))
    assert drawn.name == "Calls by Day"


def test_a_csv_file_names_its_columns_in_a_header_and_an_empty_or_blank_cell_is_a_gap() -> None:
    drawn = read_chart({"type": "line", "file": "x", "title": "Calls"}, (CSV, "hour,GET\n09:00,1\n10:00,\n11:00, \n\n"))
    assert drawn.x == ("09:00", "10:00", "11:00")
    assert drawn.series == (Series("GET", (1.0, None, None)),)
    assert drawn.name == "Calls"


def test_a_json_file_holds_rows_as_data_does() -> None:
    drawn = read_chart({"type": "scatter", "file": "x"}, (JSON, "[[1, 2], [3.5, 4]]"))
    assert drawn.x == (1.0, 3.5)
    assert drawn.series == (Series("Values", (2.0, 4.0)),)


@pytest.mark.parametrize(
    ("cell", "value"), [("12", 12.0), ("-0.5", -0.5), ("1e3", 1000.0), ("+1", 1.0), (".5", 0.5), ("5.", 5.0)]
)
def test_a_csv_number_is_any_plain_decimal(cell: str, value: float) -> None:
    drawn = read_chart({"type": "line", "file": "x"}, (CSV, f"hour,GET\n1,{cell}\n"))
    assert drawn.series == (Series("GET", (value,)),)


@pytest.mark.parametrize("cell", ["inf", "nan", "1e", "0x10", "1 2", "1e400"])
def test_a_csv_cell_that_isnt_a_finite_plain_decimal_is_refused(cell: str) -> None:
    with pytest.raises(ChartError, match=f"has '{cell}' where a number belongs"):
        read_chart({"type": "line", "file": "x"}, (CSV, f"hour,GET\n1,{cell}\n"))


@pytest.mark.parametrize(
    ("spec", "head", "rows"),
    [
        ({"type": "bar", "data": [["a", 1.0], ["b", 2.5]]}, ("x", "Values"), (("a", "1"), ("b", "2.5"))),
        (
            {
                "type": "line",
                "data": [{"t": 1.0, "up": 3, "down": None}, {"t": 2.5, "up": 4, "down": 1}],
                "x": {"label": "T"},
            },
            ("T", "up", "down"),
            (("1.0", "3", ""), ("2.5", "4", "1")),  # a line's x is a category, kept as written
        ),
        ({"type": "scatter", "data": [[1.0, 2], [2.5, 3]]}, ("x", "Values"), (("1", "2"), ("2.5", "3"))),
    ],
    ids=["named x, numbers whole and not", "labelled x, several series, a gap", "numbers on x"],
)
def test_a_chart_is_a_table_of_its_data(
    spec: dict[str, object], head: tuple[str, ...], rows: tuple[tuple[str, ...], ...]
) -> None:
    assert read_chart(spec, None).table() == (head, rows)


def test_a_chart_is_written_as_the_json_document_lantern_js_reads() -> None:
    drawn = read_chart({"type": "bar", "data": [["a", 1]], "x": {"label": "X"}}, None)
    assert drawn.document() == {
        "type": "bar",
        "name": "Chart",
        "x_label": "X",
        "y_label": "",
        "x": ["a"],
        "series": [{"name": "Values", "values": [1.0]}],
    }


@pytest.mark.parametrize(
    ("block", "file", "problem"),
    [
        ({"type": None, "data": [[1, 2]]}, None, "the block has no type"),
        ({"data": []}, None, "data has no rows"),
        ({"data": [[1]]}, None, "data: a row has fewer than two values"),
        ({"data": [[1, 2], [1, 2, 3]]}, None, "data: row 2 doesn't have 2 values like the first"),
        ({"data": [{"a": 1, "b": 2}, {"b": 2, "a": 1}]}, None, "data: row 2 doesn't have the first row's fields"),
        ({"data": [{"a": 1}]}, None, "data has fewer than two columns"),
        ({"data": ["a"]}, None, "data: a row isn't a list or a mapping"),
        ({"data": [[1, "x"]]}, None, "data: row 1 has 'x' where a number belongs"),
        ({"data": [[1, True]]}, None, "data: row 1 has True where a number belongs"),
        ({"data": [[1, ".nan"]]}, None, "data: row 1 has '.nan' where a number belongs"),
        ({"data": [[1, 10**400]]}, None, "data: row 1 has 1000"),  # too big for a float
        ({"file": "x"}, (CSV, "hour,GET\n1,1_000\n"), "calls.csv: row 1 has '1_000' where a number belongs"),
        ({"file": "x"}, (CSV, "hour,GET\n1,\u0661\n"), "calls.csv: row 1 has '\u0661' where a number belongs"),
        ({"data": [[[1], 2]]}, None, "data: row 1's x, [1], isn't text, a number or a date"),
        ({"type": "scatter", "data": [["a", 2]]}, None, "data: row 1's x, 'a', isn't a number"),
        ({"x": "Day", "data": [[1, 2]]}, None, "'x' must be a mapping"),
        ({"y": {"label": 3}, "data": [[1, 2]]}, None, "'y.label' must be text"),
        ({"y": {"min": 0}, "data": [[1, 2]]}, None, "'y' has an unknown field 'min'"),
        ({"file": "x"}, (CSV, "hour,GET\n"), "calls.csv has no data"),
        (
            {"file": "x"},
            (CSV, "hour,GET\n1,2,3\n"),
            "calls.csv: row 1 after the header doesn't have one value per column",
        ),
        ({"file": "x"}, (CSV, "hour,GET\n" + "9" * 200_000 + ",1\n"), "calls.csv isn't valid CSV"),
        ({"file": "x"}, (JSON, "{"), "calls.json isn't valid JSON"),
        ({"file": "x"}, (JSON, "[" * 100_000), "calls.json isn't valid JSON"),
        ({"file": "x"}, (JSON, '{"a": 1}'), "calls.json must hold a list of rows"),
    ],
)
def test_bad_data_says_what_is_wrong_and_what_fixes_it(
    block: dict[str, object], file: tuple[PurePosixPath, str] | None, problem: str
) -> None:
    with pytest.raises(ChartError) as raised:
        read_chart({"type": "line", **block}, file)
    assert raised.value.problem.startswith(problem)
    assert raised.value.fix
    assert str(raised.value) == f"{raised.value.problem}: {raised.value.fix}"


def test_a_block_is_read_from_its_yaml_and_its_data_file_relative_to_the_note() -> None:
    files = {CSV: "hour,GET\n09:00,1\n"}
    drawn = chart.read_block("type: bar\nfile: assets/calls.csv", PurePosixPath("orbit/n.md"), files.get)
    assert drawn.series == (Series("GET", (1.0,)),)


def test_a_block_that_isnt_valid_yaml_says_where() -> None:
    with pytest.raises(ChartError, match=r"the block isn't valid YAML: .*\(line 1\)"):
        chart.read_block("type: [bar", PurePosixPath("orbit/n.md"), {}.get)
