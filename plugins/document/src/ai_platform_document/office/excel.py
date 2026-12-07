from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from pydantic import Field

from .._shared.schemas import Input, jsonable, stem_of

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CellValue = str | int | float | bool | None
Aggregation = Literal["sum", "count", "avg", "min", "max"]
_DEFAULT_AGGREGATIONS: list[Aggregation] = ["sum"]


def _open(ctx: ToolContext, file: FileRef, *, values: bool = False) -> Any:
    path = ctx.materialize(file)
    try:
        return load_workbook(str(path), data_only=values)
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open XLSX: {exc}") from exc


def _save(ctx: ToolContext, workbook: Any, filename: str) -> ArtifactRef:
    output = ctx.temp_path(filename)
    if output.suffix.lower() != ".xlsx":
        output = output.with_suffix(".xlsx")
    try:
        workbook.save(str(output))
    except Exception as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"cannot save XLSX: {exc}") from exc
    return ctx.emit(output, filename=output.name, mime=XLSX_MIME)


def _sheet(workbook: Any, name: str | None) -> Any:
    if name is None:
        return workbook.active
    if name not in workbook.sheetnames:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unknown sheet '{name}'",
            hint=f"Available sheets: {', '.join(workbook.sheetnames)}",
        )
    return workbook[name]


class SheetInput(Input):
    name: str = "Sheet1"
    headers: list[str] = Field(default_factory=list)
    rows: list[list[CellValue]] = Field(default_factory=list)


class ExcelCreateIn(Input):
    sheets: list[SheetInput] = Field(min_length=1)
    output_filename: str | None = None


class ExcelCreateOut(Input):
    sheet_count: int
    artifact: ArtifactRef


@tool(
    name="document.excel.create",
    summary="Create an XLSX workbook from one or more sheet definitions.",
    inputs=ExcelCreateIn,
    outputs=ExcelCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "create"),
)
def create_excel(ctx: ToolContext, req: ExcelCreateIn) -> ExcelCreateOut:
    workbook = Workbook()
    first = workbook.active
    for index, spec in enumerate(req.sheets):
        name = spec.name or f"Sheet{index + 1}"
        worksheet = first if index == 0 else workbook.create_sheet(name)
        if index == 0:
            worksheet.title = name
        if spec.headers:
            worksheet.append(spec.headers)
        for row in spec.rows:
            worksheet.append(row)
    filename = req.output_filename or "workbook.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelCreateOut(sheet_count=len(req.sheets), artifact=artifact)


class SheetData(Input):
    name: str
    row_count: int
    column_count: int
    headers: list[str] | None
    rows: list[list[Any]]


class ExcelReadIn(Input):
    file: FileRef
    sheet: str | None = None
    header_row: int | None = Field(default=1, ge=1)
    max_rows: int = Field(default=5000, ge=1, le=100_000)
    formulas: bool = False
    as_json: bool = False
    output_filename: str | None = None


class ExcelReadOut(Input):
    sheet_count: int
    sheets: list[SheetData]
    artifact: ArtifactRef | None = None


def _rows_of(worksheet: Any, max_rows: int) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for row in worksheet.iter_rows(values_only=True):
        rows.append([jsonable(value) for value in row])
        if len(rows) >= max_rows:
            break
    return rows


@tool(
    name="document.excel.read",
    summary="Read sheet values (or formulas) and optionally export JSON.",
    inputs=ExcelReadIn,
    outputs=ExcelReadOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "read"),
)
def read_excel(ctx: ToolContext, req: ExcelReadIn) -> ExcelReadOut:
    workbook = _open(ctx, req.file, values=not req.formulas)
    try:
        names = workbook.sheetnames
        selected = [req.sheet] if req.sheet else names
        sheets: list[SheetData] = []
        for name in selected:
            if name not in names:
                raise ToolError(
                    ErrorCode.INVALID_INPUT,
                    f"unknown sheet '{name}'",
                    hint=f"Available sheets: {', '.join(names)}",
                )
            worksheet = workbook[name]
            rows = _rows_of(worksheet, req.max_rows)
            headers: list[str] | None = None
            body = rows
            if req.header_row is not None and len(rows) >= req.header_row:
                header_values = rows[req.header_row - 1]
                headers = ["" if value is None else str(value) for value in header_values]
                body = rows[req.header_row :]
            sheets.append(
                SheetData(
                    name=name,
                    row_count=len(rows),
                    column_count=max((len(row) for row in rows), default=0),
                    headers=headers,
                    rows=body,
                )
            )
    finally:
        workbook.close()

    artifact = None
    if req.as_json:
        payload = json.dumps(
            [sheet.model_dump() for sheet in sheets], indent=2, ensure_ascii=False
        )
        artifact = ctx.emit(
            payload,
            filename=req.output_filename or f"{stem_of(req.file)}-sheets.json",
            mime="application/json",
        )
    return ExcelReadOut(sheet_count=len(names), sheets=sheets, artifact=artifact)


class CellUpdate(Input):
    sheet: str | None = None
    cell: str
    value: CellValue


class RowAppend(Input):
    sheet: str | None = None
    rows: list[list[CellValue]] = Field(min_length=1)


class SheetRename(Input):
    source: str
    target: str


class ExcelEditIn(Input):
    file: FileRef
    set_cells: list[CellUpdate] = Field(default_factory=list)
    append_rows: list[RowAppend] = Field(default_factory=list)
    rename_sheet: SheetRename | None = None
    add_sheet: str | None = None
    delete_sheet: str | None = None
    output_filename: str | None = None


class ExcelEditOut(Input):
    cells_set: int
    rows_appended: int
    artifact: ArtifactRef


@tool(
    name="document.excel.edit",
    summary="Set cells, append rows, and add/rename/delete sheets.",
    inputs=ExcelEditIn,
    outputs=ExcelEditOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "edit"),
)
def edit_excel(ctx: ToolContext, req: ExcelEditIn) -> ExcelEditOut:
    if not any([req.set_cells, req.append_rows, req.rename_sheet, req.add_sheet, req.delete_sheet]):
        raise ToolError(ErrorCode.INVALID_INPUT, "no edit operations requested")
    workbook = _open(ctx, req.file)
    for update in req.set_cells:
        _sheet(workbook, update.sheet)[update.cell] = update.value
    for append in req.append_rows:
        worksheet = _sheet(workbook, append.sheet)
        for row in append.rows:
            worksheet.append(row)
    if req.rename_sheet is not None:
        worksheet = _sheet(workbook, req.rename_sheet.source)
        worksheet.title = req.rename_sheet.target
    if req.add_sheet:
        workbook.create_sheet(req.add_sheet)
    if req.delete_sheet:
        if req.delete_sheet not in workbook.sheetnames:
            raise ToolError(ErrorCode.INVALID_INPUT, f"unknown sheet '{req.delete_sheet}'")
        if len(workbook.sheetnames) == 1:
            raise ToolError(ErrorCode.INVALID_INPUT, "cannot delete the only sheet")
        workbook.remove(workbook[req.delete_sheet])
    filename = req.output_filename or f"{stem_of(req.file)}-edited.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelEditOut(
        cells_set=len(req.set_cells),
        rows_appended=sum(len(item.rows) for item in req.append_rows),
        artifact=artifact,
    )


class ExcelFormatIn(Input):
    file: FileRef
    sheet: str | None = None
    header_bold: bool = True
    freeze_header: bool = True
    auto_width: bool = True
    column_widths: dict[str, float] = Field(default_factory=dict)
    output_filename: str | None = None


class ExcelFormatOut(Input):
    artifact: ArtifactRef


@tool(
    name="document.excel.format",
    summary="Style headers, freeze the header row and size columns.",
    inputs=ExcelFormatIn,
    outputs=ExcelFormatOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "format"),
)
def format_excel(ctx: ToolContext, req: ExcelFormatIn) -> ExcelFormatOut:
    workbook = _open(ctx, req.file)
    worksheet = _sheet(workbook, req.sheet)
    if req.header_bold:
        for cell in worksheet[1]:
            cell.font = Font(bold=True)
    if req.freeze_header:
        worksheet.freeze_panes = "A2"
    if req.auto_width:
        widths: dict[int, int] = {}
        for row in worksheet.iter_rows(values_only=True):
            for index, value in enumerate(row, start=1):
                length = len(str(value)) if value is not None else 0
                widths[index] = max(widths.get(index, 0), length)
        for index, width in widths.items():
            worksheet.column_dimensions[get_column_letter(index)].width = min(60, width + 2)
    for letter, custom_width in req.column_widths.items():
        worksheet.column_dimensions[letter].width = custom_width
    filename = req.output_filename or f"{stem_of(req.file)}-formatted.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelFormatOut(artifact=artifact)


class FormulaCell(Input):
    sheet: str | None = None
    cell: str
    formula: str = Field(min_length=1)


class ExcelFormulaIn(Input):
    file: FileRef
    cells: list[FormulaCell] = Field(min_length=1)
    output_filename: str | None = None


class ExcelFormulaOut(Input):
    formulas_set: int
    artifact: ArtifactRef


@tool(
    name="document.excel.formulas",
    summary="Write formula cells. Values are computed when opened in a spreadsheet app.",
    inputs=ExcelFormulaIn,
    outputs=ExcelFormulaOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "formulas"),
)
def set_formulas(ctx: ToolContext, req: ExcelFormulaIn) -> ExcelFormulaOut:
    workbook = _open(ctx, req.file)
    for item in req.cells:
        formula = item.formula if item.formula.startswith("=") else f"={item.formula}"
        _sheet(workbook, item.sheet)[item.cell] = formula
    ctx.warn(
        "FORMULAS_NOT_EVALUATED",
        "formulas are stored as text; open the file in Excel or LibreOffice to calculate.",
    )
    filename = req.output_filename or f"{stem_of(req.file)}-formulas.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelFormulaOut(formulas_set=len(req.cells), artifact=artifact)


class GroupResult(Input):
    key: str
    values: dict[str, float | int | None]


class ExcelSummaryIn(Input):
    file: FileRef
    sheet: str | None = None
    group_by: str
    value_column: str
    aggregations: list[Aggregation] = Field(
        default_factory=lambda: list(_DEFAULT_AGGREGATIONS)
    )
    header_row: int = Field(default=1, ge=1)
    output_filename: str | None = None


class ExcelSummaryOut(Input):
    groups: list[GroupResult]
    summary_sheet: str
    artifact: ArtifactRef


@tool(
    name="document.excel.summary",
    summary="Group rows and aggregate a numeric column, written to a summary sheet.",
    inputs=ExcelSummaryIn,
    outputs=ExcelSummaryOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "pivot", "summary"),
)
def summarize_excel(ctx: ToolContext, req: ExcelSummaryIn) -> ExcelSummaryOut:
    values_workbook = _open(ctx, req.file, values=True)
    try:
        worksheet = _sheet(values_workbook, req.sheet)
        rows = _rows_of(worksheet, 100_000)
    finally:
        values_workbook.close()
    if len(rows) < req.header_row:
        raise ToolError(ErrorCode.INVALID_INPUT, "sheet has no header row to group by")
    headers = ["" if value is None else str(value) for value in rows[req.header_row - 1]]
    if req.group_by not in headers or req.value_column not in headers:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            "group_by and value_column must be column headers",
            hint=f"Headers: {', '.join(headers)}",
        )
    group_index = headers.index(req.group_by)
    value_index = headers.index(req.value_column)
    buckets: dict[str, list[float]] = {}
    for row in rows[req.header_row :]:
        if group_index >= len(row):
            continue
        key = "" if row[group_index] is None else str(row[group_index])
        value = row[value_index] if value_index < len(row) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        buckets.setdefault(key, []).append(float(value))

    groups: list[GroupResult] = []
    for key in sorted(buckets):
        numbers = buckets[key]
        results: dict[str, float | int | None] = {}
        for aggregation in req.aggregations:
            if aggregation == "sum":
                results["sum"] = round(sum(numbers), 6)
            elif aggregation == "count":
                results["count"] = len(numbers)
            elif aggregation == "avg":
                results["avg"] = round(sum(numbers) / len(numbers), 6) if numbers else None
            elif aggregation == "min":
                results["min"] = min(numbers) if numbers else None
            else:
                results["max"] = max(numbers) if numbers else None
        groups.append(GroupResult(key=key, values=results))

    workbook = _open(ctx, req.file)
    if "summary" in workbook.sheetnames:
        workbook.remove(workbook["summary"])
    summary = workbook.create_sheet("summary")
    summary.append(["group", *req.aggregations])
    for group in groups:
        summary.append([group.key, *(group.values.get(name) for name in req.aggregations)])
    ctx.warn(
        "SUMMARY_NOT_PIVOT",
        "this is a grouped aggregate sheet, not a native Excel PivotTable.",
    )
    filename = req.output_filename or f"{stem_of(req.file)}-summary.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelSummaryOut(groups=groups, summary_sheet="summary", artifact=artifact)


class ExcelChartIn(Input):
    file: FileRef
    sheet: str | None = None
    chart_type: Literal["bar", "line", "pie"] = "bar"
    title: str = "Chart"
    category_column: int = Field(default=1, ge=1)
    value_columns: list[int] = Field(min_length=1)
    header_row: int = Field(default=1, ge=1)
    anchor: str = "H2"
    output_filename: str | None = None


class ExcelChartOut(Input):
    chart_type: str
    artifact: ArtifactRef


@tool(
    name="document.excel.chart",
    summary="Insert a native bar, line or pie chart from sheet columns.",
    inputs=ExcelChartIn,
    outputs=ExcelChartOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "chart"),
)
def chart_excel(ctx: ToolContext, req: ExcelChartIn) -> ExcelChartOut:
    workbook = _open(ctx, req.file)
    worksheet = _sheet(workbook, req.sheet)
    if worksheet.max_row <= req.header_row:
        raise ToolError(ErrorCode.INVALID_INPUT, "not enough rows to chart")
    chart: Any
    if req.chart_type == "line":
        chart = LineChart()
    elif req.chart_type == "pie":
        chart = PieChart()
    else:
        chart = BarChart()
    chart.title = req.title
    for column in req.value_columns:
        data = Reference(
            worksheet,
            min_col=column,
            min_row=req.header_row,
            max_row=worksheet.max_row,
        )
        chart.add_data(data, titles_from_data=True)
    categories = Reference(
        worksheet,
        min_col=req.category_column,
        min_row=req.header_row + 1,
        max_row=worksheet.max_row,
    )
    chart.set_categories(categories)
    worksheet.add_chart(chart, req.anchor)
    filename = req.output_filename or f"{stem_of(req.file)}-chart.xlsx"
    artifact = _save(ctx, workbook, filename)
    return ExcelChartOut(chart_type=req.chart_type, artifact=artifact)


class CellDiff(Input):
    sheet: str
    cell: str
    a: Any
    b: Any


class ExcelCompareIn(Input):
    a: FileRef
    b: FileRef
    max_diffs: int = Field(default=200, ge=1, le=5000)


class ExcelCompareOut(Input):
    sheets_a: list[str]
    sheets_b: list[str]
    sheets_missing_in_a: list[str]
    sheets_missing_in_b: list[str]
    compared_cells: int
    differing_cells: int
    identical: bool
    diffs: list[CellDiff]


def _cell_map(worksheet: Any) -> dict[str, Any]:
    cells: dict[str, Any] = {}
    for row in worksheet.iter_rows():
        for cell in row:
            if cell.value is not None:
                cells[cell.coordinate] = jsonable(cell.value)
    return cells


@tool(
    name="document.excel.compare",
    summary="Compare two workbooks cell by cell across shared sheets.",
    inputs=ExcelCompareIn,
    outputs=ExcelCompareOut,
    engines=("openpyxl",),
    tags=("excel", "compare"),
)
def compare_excel(ctx: ToolContext, req: ExcelCompareIn) -> ExcelCompareOut:
    workbook_a = _open(ctx, req.a, values=True)
    workbook_b = _open(ctx, req.b, values=True)
    diffs: list[CellDiff] = []
    compared = 0
    differing = 0
    try:
        sheets_a = list(workbook_a.sheetnames)
        sheets_b = list(workbook_b.sheetnames)
        for name in sheets_a:
            if name not in sheets_b:
                continue
            cells_a = _cell_map(workbook_a[name])
            cells_b = _cell_map(workbook_b[name])
            for coordinate in sorted(set(cells_a) | set(cells_b)):
                compared += 1
                left = cells_a.get(coordinate)
                right = cells_b.get(coordinate)
                if left != right:
                    differing += 1
                    if len(diffs) < req.max_diffs:
                        diffs.append(
                            CellDiff(sheet=name, cell=coordinate, a=left, b=right)
                        )
    finally:
        workbook_a.close()
        workbook_b.close()
    return ExcelCompareOut(
        sheets_a=sheets_a,
        sheets_b=sheets_b,
        sheets_missing_in_a=[name for name in sheets_b if name not in sheets_a],
        sheets_missing_in_b=[name for name in sheets_a if name not in sheets_b],
        compared_cells=compared,
        differing_cells=differing,
        identical=sheets_a == sheets_b and differing == 0,
        diffs=diffs,
    )


class PivotValue(Input):
    column: str
    aggregation: Aggregation = "sum"


class ExcelPivotIn(Input):
    file: FileRef
    sheet: str | None = None
    rows: list[str] = Field(min_length=1)
    columns: list[str] = Field(default_factory=list)
    values: list[PivotValue] = Field(min_length=1)
    header_row: int = Field(default=1, ge=1)
    include_totals: bool = True
    output_sheet: str = "pivot"
    max_groups: int = Field(default=1000, ge=1, le=10_000)
    output_filename: str | None = None


class PivotGroup(Input):
    key: str
    values: dict[str, float | int | None]


class ExcelPivotOut(Input):
    row_fields: list[str]
    column_fields: list[str]
    value_fields: list[str]
    headers: list[str]
    groups: list[PivotGroup]
    group_count: int
    truncated: bool
    totals: dict[str, float | int | None] | None
    pivot_sheet: str
    artifact: ArtifactRef


@dataclass
class _Cell:
    numbers: list[float]
    count: int = 0


def _aggregate(cell: _Cell | None, aggregation: Aggregation) -> float | int | None:
    if aggregation == "count":
        return cell.count if cell is not None else 0
    if cell is None or not cell.numbers:
        return None
    if aggregation == "sum":
        return round(sum(cell.numbers), 6)
    if aggregation == "avg":
        return round(sum(cell.numbers) / len(cell.numbers), 6)
    if aggregation == "min":
        return round(min(cell.numbers), 6)
    return round(max(cell.numbers), 6)


def _merge(cells: list[_Cell]) -> _Cell:
    merged = _Cell([])
    for cell in cells:
        merged.numbers.extend(cell.numbers)
        merged.count += cell.count
    return merged


@tool(
    name="document.excel.pivot",
    summary="Build a cross-tab pivot sheet with row/column groups and aggregations.",
    inputs=ExcelPivotIn,
    outputs=ExcelPivotOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("openpyxl",),
    tags=("excel", "pivot", "summary"),
)
def pivot_excel(ctx: ToolContext, req: ExcelPivotIn) -> ExcelPivotOut:
    if len(set(req.rows)) != len(req.rows):
        raise ToolError(ErrorCode.INVALID_INPUT, "row fields must not repeat")
    labels = [f"{spec.aggregation}({spec.column})" for spec in req.values]
    if len(set(labels)) != len(labels):
        raise ToolError(
            ErrorCode.INVALID_INPUT, "value fields must not repeat the same column/aggregation"
        )
    if len(req.output_sheet) > 31:
        raise ToolError(ErrorCode.INVALID_INPUT, "sheet names are limited to 31 characters")

    values_workbook = _open(ctx, req.file, values=True)
    try:
        worksheet = _sheet(values_workbook, req.sheet)
        rows = _rows_of(worksheet, 100_000)
    finally:
        values_workbook.close()
    if len(rows) < req.header_row:
        raise ToolError(ErrorCode.INVALID_INPUT, "sheet has no header row")
    headers = ["" if value is None else str(value) for value in rows[req.header_row - 1]]
    fields = [*req.rows, *req.columns, *(spec.column for spec in req.values)]
    missing = [field for field in fields if field not in headers]
    if missing:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unknown column(s): {', '.join(missing)}",
            hint=f"Headers: {', '.join(headers)}",
        )
    row_index = [headers.index(field) for field in req.rows]
    column_index = [headers.index(field) for field in req.columns]
    value_specs = [
        (label, headers.index(spec.column), spec.aggregation)
        for label, spec in zip(labels, req.values, strict=True)
    ]

    cells: dict[tuple[tuple[str, ...], tuple[str, ...]], dict[str, _Cell]] = {}
    row_keys: set[tuple[str, ...]] = set()
    column_keys: set[tuple[str, ...]] = set()
    for row in rows[req.header_row :]:
        row_key = tuple(_text(row, index) for index in row_index)
        column_key = tuple(_text(row, index) for index in column_index)
        row_keys.add(row_key)
        column_keys.add(column_key)
        bucket = cells.setdefault((row_key, column_key), {})
        for label, index, _aggregation_name in value_specs:
            cell = bucket.setdefault(label, _Cell([]))
            value = row[index] if index < len(row) else None
            if value is None or value == "":
                continue
            cell.count += 1
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cell.numbers.append(float(value))

    ordered_rows = sorted(row_keys)
    ordered_columns = sorted(column_keys)
    header_specs = _header_specs(ordered_columns, labels, bool(req.columns))
    total_labels = [f"Total · {label}" for label in labels] if req.include_totals else []
    group_count = len(ordered_rows)
    output_columns = max(1, len(header_specs) + len(total_labels))
    if group_count * output_columns > 200_000:
        raise ToolError(
            ErrorCode.LIMIT_EXCEEDED, "pivot would produce more than 200,000 output cells"
        )

    aggregations = {label: name for label, _index, name in value_specs}
    groups: list[PivotGroup] = []
    for row_key in ordered_rows:
        values: dict[str, float | int | None] = {}
        for header, column_key, label in header_specs:
            lookup = cells.get((row_key, column_key), {}).get(label)
            values[header] = _aggregate(lookup, aggregations[label])
        for label, total_label in zip(labels, total_labels, strict=True):
            merged = _merge(
                [
                    cells.get((row_key, column_key), {}).get(label, _Cell([]))
                    for column_key in ordered_columns
                ]
            )
            values[total_label] = _aggregate(merged, aggregations[label])
        groups.append(PivotGroup(key=" / ".join(row_key), values=values))

    totals: dict[str, float | int | None] | None = None
    if req.include_totals:
        totals = {}
        for header, column_key, label in header_specs:
            merged = _merge(
                [
                    cells.get((row_key, column_key), {}).get(label, _Cell([]))
                    for row_key in ordered_rows
                ]
            )
            totals[header] = _aggregate(merged, aggregations[label])
        for label, total_label in zip(labels, total_labels, strict=True):
            merged = _merge(
                [
                    cells.get((row_key, column_key), {}).get(label, _Cell([]))
                    for row_key in ordered_rows
                    for column_key in ordered_columns
                ]
            )
            totals[total_label] = _aggregate(merged, aggregations[label])

    workbook = _open(ctx, req.file)
    if req.output_sheet in workbook.sheetnames:
        workbook.remove(workbook[req.output_sheet])
    pivot = workbook.create_sheet(req.output_sheet)
    header_cells = [*req.rows, *(header for header, _column, _label in header_specs)]
    pivot.append([*header_cells, *total_labels])
    for cell in pivot[1]:
        cell.font = Font(bold=True)
    for row_key, group in zip(ordered_rows, groups, strict=True):
        line: list[CellValue] = [
            *row_key,
            *(group.values[header] for header, _column, _label in header_specs),
            *(group.values[label] for label in total_labels),
        ]
        pivot.append(line)
    if totals is not None:
        summary: list[CellValue] = ["Total", *(None for _ in req.rows[1:])]
        summary.extend(totals[header] for header, _column, _label in header_specs)
        summary.extend(totals[label] for label in total_labels)
        pivot.append(summary)
        for cell in pivot[pivot.max_row]:
            cell.font = Font(bold=True)
    pivot.freeze_panes = "A2"
    for index in range(1, len(header_cells) + len(total_labels) + 1):
        pivot.column_dimensions[get_column_letter(index)].width = 18

    ctx.warn(
        "COMPUTED_PIVOT",
        "this is a computed cross-tab sheet, not a native Excel PivotTable.",
    )
    filename = req.output_filename or f"{stem_of(req.file)}-pivot.xlsx"
    artifact = _save(ctx, workbook, filename)
    truncated = group_count > req.max_groups
    return ExcelPivotOut(
        row_fields=list(req.rows),
        column_fields=list(req.columns),
        value_fields=labels,
        headers=[header for header, _column, _label in header_specs],
        groups=groups[: req.max_groups],
        group_count=group_count,
        truncated=truncated,
        totals=totals,
        pivot_sheet=req.output_sheet,
        artifact=artifact,
    )


def _text(row: list[Any], index: int) -> str:
    if index >= len(row) or row[index] is None:
        return ""
    return str(row[index])


def _header_specs(
    column_keys: list[tuple[str, ...]], labels: list[str], has_columns: bool
) -> list[tuple[str, tuple[str, ...], str]]:
    if not has_columns:
        return [(label, (), label) for label in labels]
    specs: list[tuple[str, tuple[str, ...], str]] = []
    for column_key in column_keys:
        prefix = " / ".join(column_key)
        for label in labels:
            specs.append((f"{prefix} · {label}", column_key, label))
    return specs


__all__ = [
    "ExcelCompareIn",
    "ExcelCompareOut",
    "ExcelCreateIn",
    "ExcelCreateOut",
    "ExcelEditIn",
    "ExcelEditOut",
    "ExcelFormatIn",
    "ExcelFormatOut",
    "ExcelFormulaIn",
    "ExcelFormulaOut",
    "ExcelPivotIn",
    "ExcelPivotOut",
    "ExcelReadIn",
    "ExcelReadOut",
    "ExcelSummaryIn",
    "ExcelSummaryOut",
    "PivotValue",
    "chart_excel",
    "compare_excel",
    "create_excel",
    "edit_excel",
    "format_excel",
    "pivot_excel",
    "read_excel",
    "set_formulas",
    "summarize_excel",
]
