from __future__ import annotations

from typing import Literal

from ai_platform.core import ArtifactRef, ErrorCode, SideEffect, ToolContext, ToolError, tool
from pydantic import Field
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.pdfgen import canvas

from .._shared.pdfio import open_reader
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_PAGE_SIZES = {"a4": A4, "letter": LETTER}


class FormField(Input):
    name: str = Field(min_length=1)
    type: Literal["text", "checkbox"] = "text"
    page: int = Field(default=1, ge=1)
    x: float = 72.0
    y: float = 72.0
    width: float = Field(default=200, gt=0)
    height: float = Field(default=20, gt=0)
    default: str | None = None
    checked: bool = False
    font_size: int = Field(default=10, ge=6, le=32)


class CreateFormIn(Input):
    fields: list[FormField] = Field(min_length=1)
    page_size: Literal["a4", "letter"] = "a4"
    title: str = ""
    output_filename: str | None = None


class CreateFormOut(Input):
    field_count: int
    page_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.forms.create",
    summary="Create a fillable PDF form with text fields and checkboxes.",
    inputs=CreateFormIn,
    outputs=CreateFormOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("reportlab", "pypdf"),
    tags=("pdf", "forms"),
)
def create_form(ctx: ToolContext, req: CreateFormIn) -> CreateFormOut:
    names = [field.name for field in req.fields]
    duplicates = {name for name in names if names.count(name) > 1}
    if duplicates:
        raise ToolError(
            ErrorCode.INVALID_INPUT, f"duplicate field names: {', '.join(sorted(duplicates))}"
        )
    page_count = max(field.page for field in req.fields)
    output = ctx.temp_path(req.output_filename or "form.pdf")
    writer = canvas.Canvas(str(output), pagesize=_PAGE_SIZES[req.page_size], pageCompression=1)
    if req.title:
        writer.setTitle(req.title)
    by_page: dict[int, list[FormField]] = {}
    for field in req.fields:
        by_page.setdefault(field.page, []).append(field)
    for page_number in range(1, page_count + 1):
        for field in by_page.get(page_number, []):
            if field.type == "text":
                writer.acroForm.textfield(
                    name=field.name,
                    value=field.default or "",
                    x=field.x,
                    y=field.y,
                    width=field.width,
                    height=field.height,
                    fontSize=field.font_size,
                    borderStyle="inset",
                    forceBorder=True,
                )
            else:
                writer.acroForm.checkbox(
                    name=field.name,
                    checked=field.checked,
                    x=field.x,
                    y=field.y,
                    size=min(field.width, field.height),
                    buttonStyle="check",
                    borderStyle="solid",
                    forceBorder=True,
                )
        writer.showPage()
    writer.save()
    reader = PdfReader(str(output))
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return CreateFormOut(
        field_count=len(reader.get_fields() or {}),
        page_count=len(reader.pages),
        artifact=artifact,
    )


class FillFormIn(PdfInput):
    fields: dict[str, str | bool]
    flatten: bool = True
    output_filename: str | None = None


class FillFormOut(Input):
    filled_fields: list[str]
    flattened: bool
    artifact: ArtifactRef


@tool(
    name="document.pdf.forms.fill",
    summary="Fill AcroForm fields and optionally flatten the result.",
    inputs=FillFormIn,
    outputs=FillFormOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdf",),
    tags=("pdf", "forms"),
)
def fill_form(ctx: ToolContext, req: FillFormIn) -> FillFormOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    available = reader.get_fields() or {}
    if not available:
        raise ToolError(ErrorCode.INVALID_INPUT, "PDF has no fillable form fields")
    unknown = set(req.fields) - set(available)
    if unknown:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unknown form fields: {', '.join(sorted(unknown))}",
            hint=f"Available fields: {', '.join(sorted(available))}",
        )
    normalized = {
        name: ("/Yes" if value is True else "/Off" if value is False else value)
        for name, value in req.fields.items()
    }
    writer = PdfWriter()
    writer.append(reader)
    writer.set_need_appearances_writer(False)
    writer.update_page_form_field_values(
        list(writer.pages), normalized, auto_regenerate=False
    )
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "filled"))
    if req.flatten:
        flat = PdfWriter()
        for page in writer.flattened_pages or []:
            flat.add_page(page)
        with output.open("wb") as fh:
            flat.write(fh)
    else:
        with output.open("wb") as fh:
            writer.write(fh)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return FillFormOut(
        filled_fields=sorted(req.fields), flattened=req.flatten, artifact=artifact
    )


class FlattenFormIn(PdfInput):
    output_filename: str | None = None


class FlattenFormOut(Input):
    flattened: bool
    artifact: ArtifactRef


@tool(
    name="document.pdf.forms.flatten",
    summary="Flatten form fields into the page content.",
    inputs=FlattenFormIn,
    outputs=FlattenFormOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdf",),
    tags=("pdf", "forms"),
)
def flatten_form(ctx: ToolContext, req: FlattenFormIn) -> FlattenFormOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    writer = PdfWriter()
    writer.append(reader)
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "flattened"))
    if reader.get_fields():
        flat = PdfWriter()
        for page in writer.flattened_pages or []:
            flat.add_page(page)
        with output.open("wb") as fh:
            flat.write(fh)
        flattened = True
    else:
        ctx.warn("NO_FORM_FIELDS", "PDF has no form fields; copied unchanged.")
        with output.open("wb") as fh:
            writer.write(fh)
        flattened = False
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return FlattenFormOut(flattened=flattened, artifact=artifact)


class FieldInfo(Input):
    name: str
    field_type: str | None = None
    value: str | None = None
    tooltip: str | None = None
    options: list[str] = Field(default_factory=list)


class ExtractFormIn(PdfInput):
    pass


class ExtractFormOut(Input):
    field_count: int
    fields: list[FieldInfo]


@tool(
    name="document.pdf.forms.extract",
    summary="List form fields and their current values.",
    inputs=ExtractFormIn,
    outputs=ExtractFormOut,
    engines=("pypdf",),
    tags=("pdf", "forms"),
)
def extract_form(ctx: ToolContext, req: ExtractFormIn) -> ExtractFormOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    raw = reader.get_fields() or {}
    fields: list[FieldInfo] = []
    for name, field in raw.items():
        value = field.get("/V")
        tooltip = field.get("/TU")
        options = field.get("/Opt") or []
        fields.append(
            FieldInfo(
                name=str(name),
                field_type=str(field.get("/FT")) if field.get("/FT") is not None else None,
                value=str(value) if value is not None else None,
                tooltip=str(tooltip) if tooltip is not None else None,
                options=[str(item) for item in options],
            )
        )
    if not fields:
        ctx.warn("NO_FORM_FIELDS", "PDF has no form fields.")
    return ExtractFormOut(field_count=len(fields), fields=fields)
