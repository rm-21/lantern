"""``lantern-chart`` blocks: the rows a block gives, read into the chart a page draws (DESIGN.md §7.2).

The kit manifest checks a block's fields and their types. This module reads its data, from the
block's ``data`` or its data file, into one shape: the x values, and one series of numbers per
other column. The checker reads every block through here to report bad data, and the renderer to
put the chart, its data inlined, into the page; so a block that passes ``lantern check`` renders.

The rows are either lists, ``[x, y1, y2, ...]``, whose series take their names from ``y.label``
or are numbered; or mappings, ``{day: Mon, GET: 120, POST: 80}``, whose first key is x and whose
other keys name the series. A CSV file has a header row naming its columns the same way; a JSON
file holds a list of rows, as ``data`` does.
"""

import csv
import io
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

import yaml

from lantern import space

BLOCK = "lantern-chart"
"""The fence's language."""
AXIS_FIELDS = ("label",)
"""What ``x`` and ``y`` may say."""

type XValue = str | float
type YValue = float | None


class ChartError(ValueError):
    """A block's data or axes are wrong.

    Attributes:
        problem: What is wrong.
        fix: What fixes it.
    """

    def __init__(self, problem: str, fix: str) -> None:
        """Say what is wrong, and what fixes it."""
        super().__init__(f"{problem}: {fix}")
        self.problem = problem
        self.fix = fix


@dataclass(frozen=True)
class Series:
    """One line, set of bars, area or set of points.

    Attributes:
        name: Its name, for the legend.
        values: One per x value; None leaves a gap.
    """

    name: str
    values: tuple[YValue, ...]


@dataclass(frozen=True)
class Chart:
    """A chart, as a page draws it.

    Attributes:
        type: ``line``, ``bar``, ``area`` or ``scatter``.
        title: The chart's title; empty when the block gives none.
        x_label: The x axis's label, or empty.
        y_label: The y axis's label, or empty.
        x: The x values: numbers for a scatter chart, otherwise labels.
        series: The series, each with one value per x value.
    """

    type: str
    title: str
    x_label: str
    y_label: str
    x: tuple[XValue, ...]
    series: tuple[Series, ...]

    def table(self) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
        """The chart's data as a table's text: the header (the x axis, then each series), and a row per x value.

        A gap in a series is an empty cell; whole numbers are written without a decimal point.
        """
        head = (self.x_label or "x", *(series.name for series in self.series))
        rows = tuple(
            (
                _value_text(x),
                *("" if (value := series.values[index]) is None else _value_text(value) for series in self.series),
            )
            for index, x in enumerate(self.x)
        )
        return head, rows

    @property
    def name(self) -> str:
        """What a screen reader announces: the title, or else what the axes measure."""
        if self.title:
            return self.title
        if self.x_label and self.y_label:
            return f"{self.y_label} by {self.x_label}"
        return self.y_label or "Chart"

    def document(self) -> dict[str, object]:
        """The chart as ``lantern.js`` reads it, ready to write as JSON."""
        return {
            "type": self.type,
            "name": self.name,
            "x_label": self.x_label,
            "y_label": self.y_label,
            "x": list(self.x),
            "series": [{"name": series.name, "values": list(series.values)} for series in self.series],
        }


def read_block(text: str, note: PurePosixPath, read: Callable[[PurePosixPath], str | None]) -> Chart:
    """Read a block as written in a note: its YAML, then its data file, if it names one.

    The checker and the renderer both read blocks through here, so they agree on what a block says.

    Args:
        text: The fence's content.
        note: The note's path in the space; the data file's path is relative to it.
        read: Gives a file's text by its path in the space; None when it can't be read as text.

    Returns:
        The chart.

    Raises:
        ChartError: When the block, its data file, its data or its axes are wrong.
    """
    try:
        block = space.load_yaml(text)
    except yaml.YAMLError as problem:
        raise ChartError(f"the block isn't valid YAML: {space.yaml_problem(problem)}", "fix the YAML") from None
    if not isinstance(block, dict):
        raise ChartError("the block must be a mapping of fields", "write 'field: value'")
    file = block.get("file")
    if not isinstance(file, str):
        return read_chart(block, None)
    target = space.resolve_link(note, file)
    if target is None:
        raise ChartError(f"{file} is outside the space", "point 'file' at a file in the project's assets/ folder")
    data = read(target)
    if data is None:
        raise ChartError(f"{file} can't be read as text", "make it a UTF-8 CSV or JSON file in the project")
    return read_chart(block, (target, data))


def read_chart(block: Mapping[str, object], file: tuple[PurePosixPath, str] | None) -> Chart:
    """Read a block whose fields already match the kit manifest's schema.

    Args:
        block: The block's YAML, as a mapping.
        file: The data file the block's ``file`` names, with its text; None when it gives ``data``.

    Returns:
        The chart.

    Raises:
        ChartError: When the data or the axes are wrong.
    """
    kind = block.get("type")
    if not isinstance(kind, str):
        raise ChartError("the block has no type", "give type: line, bar, area or scatter")
    x_label = _axis_label(block, "x")
    y_label = _axis_label(block, "y")
    if file is None:
        where, header, rows = "data", None, block.get("data")
    else:
        path, text = file
        where = path.name
        header, rows = _file_rows(path, text)
    if not isinstance(rows, list) or not rows:
        raise ChartError(f"{where} has no rows", "give at least one row")
    names, table = _table(header, rows, where, y_label)
    x: list[XValue] = []
    columns: list[list[YValue]] = [[] for _ in names]
    for number, row in enumerate(table, start=1):
        x.append(_x_value(row[0], kind, where, number))
        for column, value in zip(columns, row[1:], strict=True):
            column.append(_y_value(value, where, number))
    series = tuple(Series(name, tuple(values)) for name, values in zip(names, columns, strict=True))
    return Chart(kind, str(block.get("title", "")), x_label, y_label, tuple(x), series)


def _axis_label(block: Mapping[str, object], axis: str) -> str:
    settings = block.get(axis, {})
    if not isinstance(settings, Mapping):
        raise ChartError(f"'{axis}' must be a mapping", f"write it as {axis}: {{label: Days}}")
    for key in settings:
        if key not in AXIS_FIELDS:
            raise ChartError(f"'{axis}' has an unknown field '{key}'", f"give only {', '.join(AXIS_FIELDS)}")
    label = settings.get("label", "")
    if not isinstance(label, str):
        raise ChartError(f"'{axis}.label' must be text", "put it in quotes")
    return label


def _file_rows(path: PurePosixPath, text: str) -> tuple[list[str] | None, list[object]]:
    """A data file's header, when it has one (a CSV file), and its rows."""
    if path.suffix == ".json":
        try:
            rows = json.loads(text)
        except (ValueError, RecursionError) as problem:  # RecursionError: nested past Python's stack
            raise ChartError(f"{path.name} isn't valid JSON ({problem})", "fix the file") from None
        if not isinstance(rows, list):
            raise ChartError(f"{path.name} must hold a list of rows", "write it as e.g. [[1, 2], [2, 4]]")
        return None, rows
    try:
        lines = [row for row in csv.reader(io.StringIO(text)) if row]
    except csv.Error as problem:
        raise ChartError(f"{path.name} isn't valid CSV ({problem})", "fix the file") from None
    if len(lines) < 2:
        raise ChartError(f"{path.name} has no data", "start it with a header row naming its columns, then the rows")
    return lines[0], list(lines[1:])


def _table(
    header: list[str] | None, rows: list[object], where: str, y_label: str
) -> tuple[list[str], list[Sequence[object]]]:
    """The series names, and each row as its values, x first."""
    first = rows[0]
    if header is not None:
        names = _named(header, where)
        for number, row in enumerate(rows, start=1):
            if not isinstance(row, list) or len(row) != len(header):
                raise ChartError(
                    f"{where}: row {number} after the header doesn't have one value per column", "make them match"
                )
        return names, [row for row in rows if isinstance(row, list)]
    if isinstance(first, Mapping):
        keys = [str(key) for key in first]
        table: list[Sequence[object]] = []
        for number, row in enumerate(rows, start=1):
            if not isinstance(row, Mapping) or [str(key) for key in row] != keys:
                raise ChartError(
                    f"{where}: row {number} doesn't have the first row's fields in order",
                    f"give each row {', '.join(keys)}",
                )
            table.append(list(row.values()))
        return _named(keys, where), table
    if not isinstance(first, list):
        raise ChartError(
            f"{where}: a row isn't a list or a mapping", "write each row as [x, y] or {day: Mon, count: 2}"
        )
    width = len(first)
    if width < 2:
        raise ChartError(f"{where}: a row has fewer than two values", "give each row an x value, then the y values")
    for number, row in enumerate(rows, start=1):
        if not isinstance(row, list) or len(row) != width:
            raise ChartError(f"{where}: row {number} doesn't have {width} values like the first", "make them match")
    count = width - 1
    names = [y_label or "Values"] if count == 1 else [f"Series {index}" for index in range(1, count + 1)]
    return names, [row for row in rows if isinstance(row, list)]


def _named(columns: list[str], where: str) -> list[str]:
    """The series names: every column but the first."""
    if len(columns) < 2:
        raise ChartError(f"{where} has fewer than two columns", "give an x column, then a column per series")
    return columns[1:]


def _x_value(value: object, kind: str, where: str, number: int) -> XValue:
    if kind == "scatter":
        number_value = _number(value)
        if number_value is None:
            raise ChartError(
                f"{where}: row {number}'s x, {value!r}, isn't a number", "a scatter chart's x values are numbers"
            )
        return number_value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str | int | float) and not isinstance(value, bool):
        return str(value)
    raise ChartError(f"{where}: row {number}'s x, {value!r}, isn't text, a number or a date", "write it as one")


def _y_value(value: object, where: str, number: int) -> YValue:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    result = _number(value)
    if result is None:
        raise ChartError(
            f"{where}: row {number} has {value!r} where a number belongs", "write a number, or leave it empty for a gap"
        )
    return result


_DECIMAL = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", re.ASCII)


def _number(value: object) -> float | None:
    """A finite number, or text written as a plain decimal, as a float; None when it isn't one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if _DECIMAL.fullmatch(value) is None:  # float() also takes 1_000, other scripts' digits, inf and nan
            return None
    elif not isinstance(value, int | float):
        return None
    try:
        result = float(value)
    except OverflowError:  # an integer too big for a float
        return None
    return result if math.isfinite(result) else None


def _value_text(value: str | float) -> str:
    """A value as a table shows it: whole numbers without a decimal point."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
