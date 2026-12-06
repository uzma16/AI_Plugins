from __future__ import annotations

import csv
import io
import json
import re
from typing import Literal

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from pydantic import Field

from .._shared.schemas import Input, stem_of


def _read_text(ctx: ToolContext, file: FileRef, encoding: str) -> str:
    path = ctx.materialize(file)
    try:
        return path.read_text(encoding=encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"cannot decode as {encoding}: {exc}",
            hint="Try another `encoding` such as utf-8, latin-1 or cp1252.",
        ) from exc


def _sniff(text: str, delimiter: str | None) -> str:
    if delimiter:
        if len(delimiter) != 1:
            raise ToolError(ErrorCode.INVALID_INPUT, "delimiter must be a single character")
        return delimiter
    sample = text[:4096]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _parse(text: str, delimiter: str) -> list[list[str]]:
    return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _dump(rows: list[list[str]], delimiter: str) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    writer.writerows(rows)
    return buffer.getvalue()


def _rows_as_dicts(headers: list[str], rows: list[list[str]]) -> list[dict[str, str]]:
    return [
        {
            header: (row[index] if index < len(row) else "")
            for index, header in enumerate(headers)
        }
        for row in rows
    ]


class CsvReadIn(Input):
    file: FileRef
    delimiter: str | None = None
    encoding: str = "utf-8-sig"
    header: bool = True
    max_rows: int = Field(default=100_000, ge=1)
    as_json: bool = False
    output_filename: str | None = None


class CsvReadOut(Input):
    row_count: int
    column_count: int
    delimiter: str
    headers: list[str] | None
    rows: list[list[str]]
    artifact: ArtifactRef | None = None


@tool(
    name="document.csv.read",
    summary="Read CSV/TSV with delimiter sniffing and optional JSON export.",
    inputs=CsvReadIn,
    outputs=CsvReadOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("csv", "read"),
)
def read_csv(ctx: ToolContext, req: CsvReadIn) -> CsvReadOut:
    text = _read_text(ctx, req.file, req.encoding)
    delimiter = _sniff(text, req.delimiter)
    rows = _parse(text, delimiter)
    headers = None
    body = rows
    if req.header and rows:
        headers = rows[0]
        body = rows[1:]
    total = len(body)
    body = body[: req.max_rows]
    artifact = None
    if req.as_json:
        payload: object = (
            _rows_as_dicts(headers, body) if headers is not None else body
        )
        artifact = ctx.emit(
            json.dumps(payload, indent=2, ensure_ascii=False),
            filename=req.output_filename or f"{stem_of(req.file)}-rows.json",
            mime="application/json",
        )
    return CsvReadOut(
        row_count=total,
        column_count=max((len(row) for row in rows), default=0),
        delimiter=delimiter,
        headers=headers,
        rows=body,
        artifact=artifact,
    )


class CsvCreateIn(Input):
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    delimiter: str = ","
    output_filename: str | None = None


class CsvCreateOut(Input):
    row_count: int
    artifact: ArtifactRef


@tool(
    name="document.csv.create",
    summary="Create a CSV file from headers and rows.",
    inputs=CsvCreateIn,
    outputs=CsvCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("csv", "create"),
)
def create_csv(ctx: ToolContext, req: CsvCreateIn) -> CsvCreateOut:
    if not req.headers and not req.rows:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `headers` or `rows`")
    all_rows = ([req.headers] if req.headers else []) + req.rows
    payload = _dump(all_rows, req.delimiter)
    artifact = ctx.emit(
        payload,
        filename=req.output_filename or "data.csv",
        mime="text/csv",
    )
    return CsvCreateOut(row_count=len(req.rows), artifact=artifact)


class AddColumn(Input):
    name: str
    value: str = ""


class CsvEditIn(Input):
    file: FileRef
    delimiter: str | None = None
    encoding: str = "utf-8-sig"
    header: bool = True
    rename_columns: dict[str, str] = Field(default_factory=dict)
    drop_columns: list[str] = Field(default_factory=list)
    add_column: AddColumn | None = None
    replace_find: str | None = None
    replace_with: str = ""
    append_rows: list[list[str]] = Field(default_factory=list)
    output_filename: str | None = None


class CsvEditOut(Input):
    replacements_applied: int
    added_column: str | None
    dropped_columns: list[str]
    artifact: ArtifactRef


@tool(
    name="document.csv.edit",
    summary="Rename/drop/add columns, replace values and append rows.",
    inputs=CsvEditIn,
    outputs=CsvEditOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("csv", "edit"),
)
def edit_csv(ctx: ToolContext, req: CsvEditIn) -> CsvEditOut:
    text = _read_text(ctx, req.file, req.encoding)
    delimiter = _sniff(text, req.delimiter)
    rows = _parse(text, delimiter)
    headers = rows[0] if (req.header and rows) else None
    body = rows[1:] if headers is not None else rows

    dropped: list[str] = []
    if headers is not None and req.drop_columns:
        keep = [index for index, name in enumerate(headers) if name not in req.drop_columns]
        dropped = [name for name in headers if name in req.drop_columns]
        headers = [headers[index] for index in keep]
        body = [[row[index] for index in keep if index < len(row)] for row in body]

    if headers is not None and req.rename_columns:
        headers = [req.rename_columns.get(name, name) for name in headers]

    if req.add_column is not None:
        if headers is not None:
            headers.append(req.add_column.name)
        body = [[*row, req.add_column.value] for row in body]

    applied = 0
    find = req.replace_find
    if find:
        replaced: list[list[str]] = []
        for row in body:
            new_row: list[str] = []
            for cell in row:
                applied += cell.count(find)
                new_row.append(cell.replace(find, req.replace_with))
            replaced.append(new_row)
        body = replaced

    for row in req.append_rows:
        body.append(list(row))

    output_rows = ([headers] if headers is not None else []) + body
    artifact = ctx.emit(
        _dump(output_rows, delimiter),
        filename=req.output_filename or f"{stem_of(req.file)}-edited.csv",
        mime="text/csv",
    )
    return CsvEditOut(
        replacements_applied=applied,
        added_column=req.add_column.name if req.add_column else None,
        dropped_columns=dropped,
        artifact=artifact,
    )


class CsvCleanIn(Input):
    file: FileRef
    delimiter: str | None = None
    encoding: str = "utf-8-sig"
    header: bool = True
    trim: bool = True
    drop_empty_rows: bool = True
    drop_empty_columns: bool = False
    dedupe: bool = False
    fill_missing: str | None = None
    output_filename: str | None = None


class CsvCleanOut(Input):
    rows_in: int
    rows_out: int
    artifact: ArtifactRef


@tool(
    name="document.csv.clean",
    summary="Trim cells, drop empties, deduplicate and fill missing values.",
    inputs=CsvCleanIn,
    outputs=CsvCleanOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("csv", "clean"),
)
def clean_csv(ctx: ToolContext, req: CsvCleanIn) -> CsvCleanOut:
    text = _read_text(ctx, req.file, req.encoding)
    delimiter = _sniff(text, req.delimiter)
    rows = _parse(text, delimiter)
    headers = rows[0] if (req.header and rows) else None
    body = rows[1:] if headers is not None else rows
    rows_in = len(body)

    if req.trim:
        body = [[cell.strip() for cell in row] for row in body]
        if headers is not None:
            headers = [cell.strip() for cell in headers]
    if req.fill_missing is not None:
        width = max((len(row) for row in body), default=0)
        body = [
            [cell if cell != "" else req.fill_missing for cell in row]
            + [req.fill_missing] * (width - len(row))
            for row in body
        ]
    if req.drop_empty_rows:
        body = [row for row in body if any(cell.strip() for cell in row)]
    if req.drop_empty_columns:
        width = max((len(row) for row in body), default=0)
        keep = [
            index
            for index in range(width)
            if any(index < len(row) and row[index].strip() for row in body)
        ]
        body = [[row[index] for index in keep if index < len(row)] for row in body]
        if headers is not None:
            headers = [headers[index] for index in keep if index < len(headers)]
    if req.dedupe:
        seen: set[tuple[str, ...]] = set()
        unique: list[list[str]] = []
        for row in body:
            key = tuple(row)
            if key not in seen:
                seen.add(key)
                unique.append(row)
        body = unique

    output_rows = ([headers] if headers is not None else []) + body
    artifact = ctx.emit(
        _dump(output_rows, delimiter),
        filename=req.output_filename or f"{stem_of(req.file)}-clean.csv",
        mime="text/csv",
    )
    return CsvCleanOut(rows_in=rows_in, rows_out=len(body), artifact=artifact)


class CsvConvertIn(Input):
    file: FileRef
    to: Literal["json", "csv", "tsv"]
    delimiter: str | None = None
    encoding: str = "utf-8-sig"
    header: bool = True
    output_delimiter: str | None = None
    output_filename: str | None = None


class CsvConvertOut(Input):
    target: str
    row_count: int
    artifact: ArtifactRef


@tool(
    name="document.csv.convert",
    summary="Convert CSV to JSON, TSV, or re-delimited CSV.",
    inputs=CsvConvertIn,
    outputs=CsvConvertOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("csv", "convert"),
)
def convert_csv(ctx: ToolContext, req: CsvConvertIn) -> CsvConvertOut:
    text = _read_text(ctx, req.file, req.encoding)
    delimiter = _sniff(text, req.delimiter)
    rows = _parse(text, delimiter)
    headers = rows[0] if (req.header and rows) else None
    body = rows[1:] if headers is not None else rows
    stem = stem_of(req.file)

    if req.to == "json":
        payload: object = (
            _rows_as_dicts(headers, body) if headers is not None else body
        )
        artifact = ctx.emit(
            json.dumps(payload, indent=2, ensure_ascii=False),
            filename=req.output_filename or f"{stem}.json",
            mime="application/json",
        )
    else:
        target_delimiter = "\t" if req.to == "tsv" else (req.output_delimiter or ",")
        payload_text = _dump(rows, target_delimiter)
        extension = "tsv" if req.to == "tsv" else "csv"
        artifact = ctx.emit(
            payload_text,
            filename=req.output_filename or f"{stem}.{extension}",
            mime="text/tab-separated-values" if req.to == "tsv" else "text/csv",
        )
    return CsvConvertOut(target=req.to, row_count=len(body), artifact=artifact)


TextOpName = Literal[
    "upper",
    "lower",
    "title",
    "trim_lines",
    "strip_empty_lines",
    "dedupe_lines",
    "sort_lines",
    "reverse_lines",
    "replace",
    "regex_replace",
]


class TextOp(Input):
    op: TextOpName
    find: str | None = None
    replace: str = ""
    pattern: str | None = None


class TextTransformIn(Input):
    file: FileRef | None = None
    text: str | None = None
    encoding: str = "utf-8-sig"
    operations: list[TextOp] = Field(min_length=1)
    output_filename: str | None = None


class TextTransformOut(Input):
    char_count: int
    text: str
    artifact: ArtifactRef


@tool(
    name="document.text.transform",
    summary="Apply case, line and replacement transforms to plain text.",
    inputs=TextTransformIn,
    outputs=TextTransformOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("text", "transform"),
)
def transform_text(ctx: ToolContext, req: TextTransformIn) -> TextTransformOut:
    if req.file is not None:
        content = _read_text(ctx, req.file, req.encoding)
    elif req.text is not None:
        content = req.text
    else:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `file` or `text`")

    for operation in req.operations:
        content = _apply_text_op(operation, content)

    artifact = ctx.emit_text(
        content,
        filename=req.output_filename or "transformed.txt",
    )
    return TextTransformOut(char_count=len(content), text=content, artifact=artifact)


def _apply_text_op(operation: TextOp, content: str) -> str:
    if operation.op == "upper":
        return content.upper()
    if operation.op == "lower":
        return content.lower()
    if operation.op == "title":
        return content.title()
    lines = content.splitlines()
    if operation.op == "trim_lines":
        return "\n".join(line.strip() for line in lines)
    if operation.op == "strip_empty_lines":
        return "\n".join(line for line in lines if line.strip())
    if operation.op == "dedupe_lines":
        seen: set[str] = set()
        unique: list[str] = []
        for line in lines:
            if line not in seen:
                seen.add(line)
                unique.append(line)
        return "\n".join(unique)
    if operation.op == "sort_lines":
        return "\n".join(sorted(lines))
    if operation.op == "reverse_lines":
        return "\n".join(reversed(lines))
    if operation.op == "replace":
        if not operation.find:
            raise ToolError(ErrorCode.INVALID_INPUT, "replace requires `find`")
        return content.replace(operation.find, operation.replace)
    if not operation.pattern:
        raise ToolError(ErrorCode.INVALID_INPUT, "regex_replace requires `pattern`")
    try:
        return re.sub(operation.pattern, operation.replace, content)
    except re.error as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid regex: {exc}") from exc


__all__ = [
    "CsvCleanIn",
    "CsvCleanOut",
    "CsvConvertIn",
    "CsvConvertOut",
    "CsvCreateIn",
    "CsvCreateOut",
    "CsvEditIn",
    "CsvEditOut",
    "CsvReadIn",
    "CsvReadOut",
    "TextOp",
    "TextTransformIn",
    "TextTransformOut",
    "clean_csv",
    "convert_csv",
    "create_csv",
    "edit_csv",
    "read_csv",
    "transform_text",
]
