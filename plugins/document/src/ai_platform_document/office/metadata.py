from __future__ import annotations

from pathlib import Path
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
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pydantic import Field

from .._shared.schemas import Input, jsonable, stem_of

WRITE_FIELDS = (
    "title",
    "author",
    "subject",
    "keywords",
    "comments",
    "category",
    "last_modified_by",
)
_READ_FIELDS = (*WRITE_FIELDS, "created", "modified")
_MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_EXCEL_ATTRS = {
    "title": "title",
    "author": "creator",
    "subject": "subject",
    "keywords": "keywords",
    "comments": "description",
    "category": "category",
    "last_modified_by": "lastModifiedBy",
    "created": "created",
    "modified": "modified",
}


def _format_of(ref: FileRef) -> str:
    suffix = Path(ref.filename or "").suffix.lower().lstrip(".")
    if suffix in _MIME:
        return suffix
    mime = (ref.mime or "").lower()
    if "wordprocessingml" in mime:
        return "docx"
    if "spreadsheetml" in mime:
        return "xlsx"
    if "presentationml" in mime:
        return "pptx"
    raise ToolError(ErrorCode.UNSUPPORTED_FORMAT, "metadata supports docx, xlsx and pptx")


def _load(ctx: ToolContext, file: FileRef, fmt: str) -> Any:
    path = ctx.materialize(file)
    try:
        if fmt == "docx":
            return Document(str(path)), path
        if fmt == "xlsx":
            return load_workbook(str(path)), path
        return Presentation(str(path)), path
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open {fmt.upper()}: {exc}") from exc


def _core(document: Any, fmt: str) -> Any:
    return document.properties if fmt == "xlsx" else document.core_properties


def _read(core: Any, fmt: str) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for name in _READ_FIELDS:
        attr = _EXCEL_ATTRS[name] if fmt == "xlsx" else name
        value = getattr(core, attr, None)
        result[name] = None if value is None else str(jsonable(value))
    return result


class OfficeMetadataIn(Input):
    file: FileRef
    action: Literal["read", "set", "clear"] = "read"
    fields: dict[str, str] = Field(default_factory=dict)
    output_filename: str | None = None


class OfficeMetadataOut(Input):
    format: str
    action: str
    metadata: dict[str, str | None]
    artifact: ArtifactRef | None = None


@tool(
    name="document.office.metadata",
    summary="Read, set or clear DOCX/XLSX/PPTX core properties.",
    inputs=OfficeMetadataIn,
    outputs=OfficeMetadataOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("docx", "openpyxl", "pptx"),
    tags=("office", "metadata"),
)
def office_metadata(ctx: ToolContext, req: OfficeMetadataIn) -> OfficeMetadataOut:
    fmt = _format_of(req.file)
    document, _path = _load(ctx, req.file, fmt)
    core = _core(document, fmt)

    if req.action == "read":
        return OfficeMetadataOut(format=fmt, action="read", metadata=_read(core, fmt))

    unknown = sorted(set(req.fields) - set(WRITE_FIELDS))
    if unknown:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unknown metadata fields: {', '.join(unknown)}",
            hint=f"Writable fields: {', '.join(WRITE_FIELDS)}",
        )
    if req.action == "clear":
        names = WRITE_FIELDS
        values: dict[str, str | None] = {
            name: (None if fmt == "xlsx" else "") for name in names
        }
    else:
        if not req.fields:
            raise ToolError(ErrorCode.INVALID_INPUT, "provide `fields` to set")
        values = dict(req.fields)
    for name, value in values.items():
        attr = _EXCEL_ATTRS[name] if fmt == "xlsx" else name
        setattr(core, attr, value)

    output = ctx.temp_path(req.output_filename or f"{stem_of(req.file)}-metadata.{fmt}")
    if output.suffix.lower() != f".{fmt}":
        output = output.with_suffix(f".{fmt}")
    try:
        document.save(str(output))
    except Exception as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"cannot save {fmt.upper()}: {exc}") from exc
    artifact = ctx.emit(output, filename=output.name, mime=_MIME[fmt])
    return OfficeMetadataOut(
        format=fmt,
        action=req.action,
        metadata=_read(core, fmt),
        artifact=artifact,
    )


__all__ = ["OfficeMetadataIn", "OfficeMetadataOut", "office_metadata"]
