from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from xml.sax.saxutils import escape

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
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image as RLImage,
)
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

from .._shared.schemas import Input

_PAGE_SIZES = {"a4": A4, "letter": LETTER}


class CreateIn(Input):
    title: str = ""
    text: str = ""
    page_size: Literal["a4", "letter"] = "a4"
    margin_mm: float = Field(default=20, ge=5, le=60)
    font_size: float = Field(default=11, ge=6, le=36)
    images: list[FileRef] = Field(default_factory=list)
    image_page_break: bool = True
    metadata: dict[str, str] = Field(default_factory=dict)
    output_filename: str | None = None


class CreateOut(Input):
    page_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.create",
    summary="Create a PDF from text and optional images.",
    inputs=CreateIn,
    outputs=CreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("reportlab", "pillow", "pypdf"),
    tags=("pdf", "create"),
)
def create_pdf(ctx: ToolContext, req: CreateIn) -> CreateOut:
    if not req.text.strip() and not req.images:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `text` or at least one image")

    page_size = _PAGE_SIZES[req.page_size]
    margin = req.margin_mm * mm
    output = ctx.temp_path(req.output_filename or _default_filename(req.title))
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")

    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "Body",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=req.font_size,
        leading=req.font_size * 1.45,
        spaceAfter=req.font_size * 0.6,
    )
    heading = ParagraphStyle(
        "Heading",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=req.font_size * 1.8,
        leading=req.font_size * 2.2,
        spaceAfter=req.font_size,
    )

    story: list[object] = []
    if req.title.strip():
        story.append(Paragraph(escape(req.title), heading))
    for block in req.text.split("\n\n"):
        cleaned = block.strip()
        if cleaned:
            story.append(Paragraph(escape(cleaned).replace("\n", "<br/>"), body))
    content_width = page_size[0] - 2 * margin
    for ref in req.images:
        image_path = ctx.materialize(ref)
        try:
            with PILImage.open(image_path) as probe:
                width, height = probe.size
        except Exception as exc:
            raise ToolError(
                ErrorCode.INVALID_INPUT, f"cannot read image {ref.filename}: {exc}"
            ) from exc
        scale = min(1.0, content_width / float(width))
        if req.image_page_break and story:
            story.append(PageBreak())
        story.append(RLImage(str(image_path), width=width * scale, height=height * scale))
        story.append(Spacer(1, 6))
    if not story:
        story.append(Spacer(1, 1))

    document = SimpleDocTemplate(
        str(output),
        pagesize=page_size,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=req.metadata.get("title", req.title) or "Document",
        author=req.metadata.get("author", ""),
        subject=req.metadata.get("subject", ""),
        creator=req.metadata.get("creator", "ai-platform"),
        producer="ai-platform",
        keywords=req.metadata.get("keywords", ""),
    )
    document.build(story)
    page_count = _page_count(output)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return CreateOut(page_count=page_count, artifact=artifact)


def _default_filename(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
    return f"{slug or 'created'}.pdf"


def _page_count(path: Path) -> int:
    reader = PdfReader(str(path))
    return len(reader.pages)
