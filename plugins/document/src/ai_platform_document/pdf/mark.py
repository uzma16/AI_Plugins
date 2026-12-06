from __future__ import annotations

import re
from typing import Any, Literal

import pikepdf
from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from PIL import Image as PILImage
from pydantic import Field
from pypdf import PdfWriter
from pypdf.annotations import FreeText, Highlight, Rectangle, Text
from pypdf.generic import ArrayObject, FloatObject
from reportlab.lib.colors import HexColor
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from .._shared.page_ops import pages as resolve_pages
from .._shared.pdfio import open_pikepdf, open_reader
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


class WatermarkIn(PdfInput):
    text: str | None = None
    image: FileRef | None = None
    opacity: float = Field(default=0.15, ge=0, le=1)
    font_size: float = Field(default=64, gt=0, le=300)
    color: str = "#808080"
    rotation: float = Field(default=45, ge=-180, le=180)
    position: Literal["center", "tile", "diagonal"] = "diagonal"
    pages: str = "all"
    output_filename: str | None = None


class WatermarkOut(Input):
    page_count: int
    pages_marked: list[int]
    artifact: ArtifactRef


@tool(
    name="document.pdf.watermark",
    summary="Add a text or image watermark to selected pages.",
    inputs=WatermarkIn,
    outputs=WatermarkOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("reportlab", "pillow", "pikepdf"),
    tags=("pdf", "mark"),
)
def watermark(ctx: ToolContext, req: WatermarkIn) -> WatermarkOut:
    if bool(req.text) == bool(req.image):
        raise ToolError(ErrorCode.INVALID_INPUT, "provide exactly one of `text` or `image`")
    if req.text is not None and not req.text.strip():
        raise ToolError(ErrorCode.INVALID_INPUT, "watermark text must not be empty")
    password = password_of(req.password)

    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        sizes = [(float(page.mediabox[2]), float(page.mediabox[3])) for page in pdf.pages]
    indices = resolve_pages(req.pages, total)
    selected = set(indices)

    prepared_image: PILImage.Image | None = None
    if req.image is not None:
        image_path = ctx.materialize(req.image)
        try:
            prepared_image = PILImage.open(image_path).convert("RGBA")
        except Exception as exc:
            raise ToolError(ErrorCode.INVALID_INPUT, f"cannot read watermark image: {exc}") from exc

    overlay_path = ctx.temp_path("watermark.pdf")
    writer = canvas.Canvas(str(overlay_path), pageCompression=1)
    color = _color(req.color)
    for index in range(total):
        width, height = sizes[index]
        writer.setPageSize((width, height))
        if index in selected:
            if req.text:
                _text_watermark(writer, req, width, height, color)
            elif prepared_image is not None:
                _image_watermark(ctx, writer, req, prepared_image, width, height)
        writer.showPage()
    writer.save()

    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "watermarked"))
    with open_pikepdf(ctx, req.file, password) as pdf, pikepdf.open(overlay_path) as overlay:
        for index, page in enumerate(pdf.pages):
            page.add_overlay(overlay.pages[index], None)
        pdf.save(output)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return WatermarkOut(
        page_count=total, pages_marked=[i + 1 for i in indices], artifact=artifact
    )


def _text_watermark(
    writer: canvas.Canvas, req: WatermarkIn, width: float, height: float, color: object
) -> None:
    text = req.text or ""
    writer.saveState()
    writer.setFillColor(color)
    writer.setFillAlpha(req.opacity)
    writer.setFont("Helvetica-Bold", req.font_size)
    if req.position == "tile":
        step_x = max(stringWidth(text, "Helvetica-Bold", req.font_size) * 1.8, 120)
        step_y = max(req.font_size * 2.2, 80)
        x = -width * 0.2
        y = -height * 0.2
        while y < height * 1.2:
            while x < width * 1.2:
                writer.drawString(x, y, text)
                x += step_x
            x = -width * 0.2
            y += step_y
    else:
        writer.translate(width / 2, height / 2)
        if req.position == "diagonal":
            writer.rotate(req.rotation)
        writer.drawCentredString(0, 0, text)
    writer.restoreState()


def _image_watermark(
    ctx: ToolContext,
    writer: canvas.Canvas,
    req: WatermarkIn,
    image: PILImage.Image,
    width: float,
    height: float,
) -> None:
    if req.opacity < 1.0:
        alpha = image.getchannel("A").point(lambda value: int(value * req.opacity))
        image = image.copy()
        image.putalpha(alpha)
    path = ctx.temp_path("watermark-image.png")
    image.save(path, format="PNG")
    draw_width = width * 0.4
    draw_height = draw_width * image.height / image.width
    writer.saveState()
    if req.position == "tile":
        step_x, step_y = draw_width * 1.6, draw_height * 2.0
        y = -draw_height
        while y < height:
            x = -draw_width
            while x < width:
                writer.drawImage(
                    str(path), x, y, width=draw_width, height=draw_height, mask="auto"
                )
                x += step_x
            y += step_y
    else:
        writer.translate(width / 2, height / 2)
        if req.position == "diagonal":
            writer.rotate(req.rotation)
        writer.drawImage(
            str(path),
            -draw_width / 2,
            -draw_height / 2,
            width=draw_width,
            height=draw_height,
            mask="auto",
        )
    writer.restoreState()


class PdfAnnotation(Input):
    page: int = Field(ge=1)
    type: Literal["highlight", "underline", "note", "text", "rectangle"]
    rect: tuple[float, float, float, float]
    text: str | None = None
    color: str = "#ffff00"


class AnnotateIn(PdfInput):
    annotations: list[PdfAnnotation] = Field(min_length=1)
    output_filename: str | None = None


class AnnotateOut(Input):
    annotation_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.annotate",
    summary="Add highlights, underlines, notes, text boxes, or rectangles.",
    inputs=AnnotateIn,
    outputs=AnnotateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdf",),
    tags=("pdf", "annotate"),
)
def annotate(ctx: ToolContext, req: AnnotateIn) -> AnnotateOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    total = len(reader.pages)
    writer = PdfWriter()
    writer.append(reader)
    for item in req.annotations:
        if item.page > total:
            raise ToolError(ErrorCode.INVALID_INPUT, f"page {item.page} is outside 1-{total}")
        x1, y1, x2, y2 = _rect(item.rect)
        color = _hex(item.color)
        annotation: Any
        if item.type == "highlight":
            annotation = Highlight(
                rect=(x1, y1, x2, y2),
                quad_points=_quad(x1, y1, x2, y2),
                highlight_color=color,
            )
        elif item.type == "underline":
            annotation = Rectangle(
                rect=(x1, y1, x2, y1 + 1.5), interior_color=color, border_color=color
            )
        elif item.type == "note":
            annotation = Text(rect=(x1, y1, x2, y2), text=item.text or "", open=False)
        elif item.type == "text":
            annotation = FreeText(
                text=item.text or "",
                rect=(x1, y1, x2, y2),
                font_size="12pt",
                font_color=color,
                border_color=None,
                background_color=None,
            )
        else:
            annotation = Rectangle(rect=(x1, y1, x2, y2), border_color=color)
        writer.add_annotation(item.page - 1, annotation)
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "annotated"))
    with output.open("wb") as fh:
        writer.write(fh)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return AnnotateOut(annotation_count=len(req.annotations), artifact=artifact)


def _rect(rect: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = rect
    if x2 <= x1 or y2 <= y1:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"invalid rectangle: {rect}",
            hint="Use (x1, y1, x2, y2).",
        )
    return rect


def _quad(x1: float, y1: float, x2: float, y2: float) -> ArrayObject:
    values = [x1, y1, x2, y1, x2, y2, x1, y2]
    return ArrayObject([FloatObject(value) for value in values])


def _color(value: str) -> object:
    if not _HEX_RE.fullmatch(value):
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid color: {value}", hint="Use #RRGGBB.")
    return HexColor(value)


def _hex(value: str) -> str:
    if not _HEX_RE.fullmatch(value):
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid color: {value}", hint="Use #RRGGBB.")
    return value.lstrip("#").lower()
