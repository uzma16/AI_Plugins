from __future__ import annotations

from urllib.parse import urlparse

from ai_platform.core import ArtifactRef, ErrorCode, SideEffect, ToolContext, ToolError, tool
from pydantic import Field
from pypdf import PdfWriter
from pypdf.annotations import Link

from .._shared.pdfio import open_reader
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_ALLOWED_SCHEMES = {"http", "https", "mailto"}


class LinkSpec(Input):
    page: int = Field(ge=1)
    rect: tuple[float, float, float, float]
    url: str = Field(min_length=1)


class AddLinksIn(PdfInput):
    links: list[LinkSpec] = Field(min_length=1)
    output_filename: str | None = None


class AddLinksOut(Input):
    link_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.add_links",
    summary="Add clickable hyperlinks to PDF pages.",
    inputs=AddLinksIn,
    outputs=AddLinksOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdf",),
    tags=("pdf", "links"),
)
def add_links(ctx: ToolContext, req: AddLinksIn) -> AddLinksOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    total = len(reader.pages)
    writer = PdfWriter()
    writer.append(reader)
    for link in req.links:
        if link.page > total:
            raise ToolError(ErrorCode.INVALID_INPUT, f"page {link.page} is outside 1-{total}")
        x1, y1, x2, y2 = link.rect
        if x2 <= x1 or y2 <= y1:
            raise ToolError(ErrorCode.INVALID_INPUT, f"invalid link rectangle: {link.rect}")
        scheme = urlparse(link.url).scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise ToolError(
                ErrorCode.INVALID_INPUT,
                f"unsupported URL scheme: {scheme or '(none)'}",
                hint="Allowed schemes: http, https, mailto.",
            )
        writer.add_annotation(
            link.page - 1, Link(rect=(x1, y1, x2, y2), url=link.url)
        )
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "links"))
    with output.open("wb") as fh:
        writer.write(fh)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return AddLinksOut(link_count=len(req.links), artifact=artifact)
