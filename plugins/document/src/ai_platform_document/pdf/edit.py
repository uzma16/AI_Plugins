from __future__ import annotations

from typing import Any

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
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas

from .._shared.pdfio import open_pikepdf
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_DEFAULT_COLOR = "#000000"


class TextStamp(Input):
    page: int = Field(ge=1)
    text: str = Field(min_length=1)
    x: float = 72.0
    y: float = 72.0
    font_size: float = Field(default=12, gt=0, le=200)
    color: str = _DEFAULT_COLOR
    opacity: float = Field(default=1.0, ge=0, le=1)


class ImageStamp(Input):
    page: int = Field(ge=1)
    file: FileRef
    x: float = 72.0
    y: float = 72.0
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    opacity: float = Field(default=1.0, ge=0, le=1)


class EditIn(PdfInput):
    text_stamps: list[TextStamp] = Field(default_factory=list)
    image_stamps: list[ImageStamp] = Field(default_factory=list)
    output_filename: str | None = None


class EditOut(Input):
    page_count: int
    text_stamps: int
    image_stamps: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.edit",
    summary="Overlay text or images on PDF pages. Page-level editing, not text reflow.",
    inputs=EditIn,
    outputs=EditOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("reportlab", "pillow", "pikepdf"),
    tags=("pdf", "edit"),
)
def edit(ctx: ToolContext, req: EditIn) -> EditOut:
    if not req.text_stamps and not req.image_stamps:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide at least one text or image stamp")
    password = password_of(req.password)

    with open_pikepdf(ctx, req.file, password) as source:
        total = len(source.pages)
        sizes = [
            (float(page.mediabox[2]), float(page.mediabox[3])) for page in source.pages
        ]
    stamps: list[TextStamp | ImageStamp] = [*req.text_stamps, *req.image_stamps]
    for stamp in stamps:
        if stamp.page > total:
            raise ToolError(ErrorCode.INVALID_INPUT, f"page {stamp.page} is outside 1-{total}")

    overlay_path = ctx.temp_path("overlay.pdf")
    writer = canvas.Canvas(str(overlay_path), pageCompression=1)
    by_page: dict[int, list[TextStamp | ImageStamp]] = {}
    for stamp in stamps:
        by_page.setdefault(stamp.page, []).append(stamp)

    for page_number in range(1, total + 1):
        writer.setPageSize(sizes[page_number - 1])
        for stamp in by_page.get(page_number, []):
            if isinstance(stamp, TextStamp):
                _draw_text(writer, stamp)
            else:
                _draw_image(ctx, writer, stamp)
        writer.showPage()
    writer.save()

    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "edited"))
    with open_pikepdf(ctx, req.file, password) as pdf, pikepdf.open(overlay_path) as overlay:
        for index, page in enumerate(pdf.pages):
            page.add_overlay(overlay.pages[index], None)
        pdf.save(output)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return EditOut(
        page_count=total,
        text_stamps=len(req.text_stamps),
        image_stamps=len(req.image_stamps),
        artifact=artifact,
    )


def _draw_text(writer: canvas.Canvas, stamp: TextStamp) -> None:
    writer.saveState()
    writer.setFillColor(_color(stamp.color))
    writer.setFillAlpha(stamp.opacity)
    writer.setFont("Helvetica", stamp.font_size)
    writer.drawString(stamp.x, stamp.y, stamp.text)
    writer.restoreState()


def _draw_image(ctx: ToolContext, writer: canvas.Canvas, stamp: ImageStamp) -> None:
    path = ctx.materialize(stamp.file)
    try:
        with PILImage.open(path) as probe:
            image = probe.convert("RGBA")
    except Exception as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"cannot read image: {exc}") from exc
    if stamp.opacity < 1.0:
        alpha = image.getchannel("A").point(lambda value: int(value * stamp.opacity))
        image.putalpha(alpha)
    prepared = ctx.temp_path(f"stamp-{stamp.page}.png")
    image.save(prepared, format="PNG")
    writer.drawImage(
        str(prepared),
        stamp.x,
        stamp.y,
        width=stamp.width,
        height=stamp.height,
        mask="auto",
        preserveAspectRatio=False,
    )


def _color(value: str) -> Any:
    try:
        return HexColor(value)
    except Exception as exc:
        raise ToolError(
            ErrorCode.INVALID_INPUT, f"invalid color: {value}", hint="Use #RRGGBB."
        ) from exc
