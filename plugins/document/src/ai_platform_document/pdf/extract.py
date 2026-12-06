from __future__ import annotations

import csv
import io
from typing import Any, Literal

import pikepdf
from ai_platform.core import ArtifactRef, SideEffect, ToolContext, tool
from pydantic import Field

from .._shared.page_ops import pages as resolve_pages
from .._shared.pdfio import open_pdfplumber, open_pikepdf
from .._shared.schemas import Input, PdfInput, password_of, stem_of


class PageText(Input):
    page: int
    text: str
    char_count: int


class ExtractTextIn(PdfInput):
    pages: str = "all"
    layout: bool = False
    per_page: bool = False
    as_file: bool = False
    output_filename: str | None = None


class ExtractTextOut(Input):
    page_count: int
    char_count: int
    text: str
    pages: list[PageText] | None = None
    artifact: ArtifactRef | None = None


@tool(
    name="document.pdf.extract_text",
    summary="Extract text from a PDF; layout mode preserves spacing.",
    inputs=ExtractTextIn,
    outputs=ExtractTextOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pdfplumber",),
    tags=("pdf", "text"),
)
def extract_text(ctx: ToolContext, req: ExtractTextIn) -> ExtractTextOut:
    password = password_of(req.password)
    path = ctx.materialize(req.file)
    pdf = open_pdfplumber(path, password)
    try:
        total = len(pdf.pages)
        indices = resolve_pages(req.pages, total)
        chunks: list[str] = []
        page_texts: list[PageText] = []
        for index in indices:
            page = pdf.pages[index]
            content = page.extract_text(layout=req.layout) or ""
            chunks.append(content)
            page_texts.append(
                PageText(page=index + 1, text=content, char_count=len(content))
            )
    finally:
        pdf.close()

    full_text = "\n\f\n".join(chunks)
    if not full_text.strip():
        ctx.warn("NO_TEXT", "no text found; the PDF may be scanned. Try document.pdf.ocr.")
    artifact = None
    if req.as_file:
        artifact = ctx.emit_text(
            full_text,
            filename=req.output_filename or f"{stem_of(req.file)}-text.txt",
        )
    return ExtractTextOut(
        page_count=total,
        char_count=len(full_text),
        text=full_text,
        pages=page_texts if req.per_page else None,
        artifact=artifact,
    )


class ExtractedTable(Input):
    page: int
    index: int
    rows: list[list[str]]
    row_count: int
    artifact: ArtifactRef | None = None


class ExtractTablesIn(PdfInput):
    pages: str = "all"
    export_csv: bool = True
    table_settings: dict[str, Any] | None = None


class ExtractTablesOut(Input):
    table_count: int
    tables: list[ExtractedTable]


@tool(
    name="document.pdf.extract_tables",
    summary="Extract tables as rows and optional CSV files.",
    inputs=ExtractTablesIn,
    outputs=ExtractTablesOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pdfplumber",),
    tags=("pdf", "tables"),
)
def extract_tables(ctx: ToolContext, req: ExtractTablesIn) -> ExtractTablesOut:
    password = password_of(req.password)
    path = ctx.materialize(req.file)
    pdf = open_pdfplumber(path, password)
    results: list[ExtractedTable] = []
    try:
        total = len(pdf.pages)
        indices = resolve_pages(req.pages, total)
        for index in indices:
            page = pdf.pages[index]
            raw_tables = page.extract_tables(table_settings=req.table_settings) or []
            for table_index, raw in enumerate(raw_tables, start=1):
                rows = [
                    ["" if cell is None else str(cell) for cell in row] for row in raw
                ]
                artifact = None
                if req.export_csv:
                    buffer = io.StringIO(newline="")
                    writer = csv.writer(buffer)
                    writer.writerows(rows)
                    artifact = ctx.emit(
                        buffer.getvalue(),
                        filename=f"page-{index + 1:03d}-table-{table_index}.csv",
                        mime="text/csv",
                    )
                results.append(
                    ExtractedTable(
                        page=index + 1,
                        index=table_index,
                        rows=rows,
                        row_count=len(rows),
                        artifact=artifact,
                    )
                )
    finally:
        pdf.close()
    if not results:
        ctx.warn("NO_TABLES", "no tables detected with the current extraction settings.")
    return ExtractTablesOut(table_count=len(results), tables=results)


class ExtractedImage(Input):
    page: int
    index: int
    width: int
    height: int
    colorspace: str
    artifact: ArtifactRef


class ExtractImagesIn(PdfInput):
    pages: str = "all"
    min_width: int = Field(default=1, ge=0)
    min_height: int = Field(default=1, ge=0)
    image_format: Literal["png", "jpeg"] = "png"
    quality: int = Field(default=90, ge=1, le=100)


class ExtractImagesOut(Input):
    image_count: int
    images: list[ExtractedImage]


@tool(
    name="document.pdf.extract_images",
    summary="Extract embedded raster images from PDF pages.",
    inputs=ExtractImagesIn,
    outputs=ExtractImagesOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf", "pillow"),
    tags=("pdf", "images"),
)
def extract_images(ctx: ToolContext, req: ExtractImagesIn) -> ExtractImagesOut:
    password = password_of(req.password)
    extracted: list[ExtractedImage] = []
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        indices = resolve_pages(req.pages, total)
        for index in indices:
            page = pdf.pages[index]
            for image_index, (_name, obj) in enumerate(page.get_images().items(), start=1):
                try:
                    image = pikepdf.PdfImage(obj)  # type: ignore[arg-type]
                    width, height = int(image.width), int(image.height)
                    if width < req.min_width or height < req.min_height:
                        continue
                    pil = image.as_pil_image()
                    if req.image_format == "jpeg" and pil.mode not in {"RGB", "L"}:
                        pil = pil.convert("RGB")
                    buffer = io.BytesIO()
                    if req.image_format == "png":
                        pil.save(buffer, format="PNG", optimize=True)
                        ext, mime = "png", "image/png"
                    else:
                        pil.save(buffer, format="JPEG", quality=req.quality, optimize=True)
                        ext, mime = "jpg", "image/jpeg"
                    artifact = ctx.emit(
                        buffer.getvalue(),
                        filename=f"page-{index + 1:03d}-image-{image_index:02d}.{ext}",
                        mime=mime,
                    )
                    extracted.append(
                        ExtractedImage(
                            page=index + 1,
                            index=image_index,
                            width=width,
                            height=height,
                            colorspace=str(image.colorspace),
                            artifact=artifact,
                        )
                    )
                except Exception as exc:
                    ctx.warn(
                        "IMAGE_SKIPPED",
                        f"page {index + 1} image {image_index} skipped: {exc}",
                    )
    if not extracted:
        ctx.warn("NO_IMAGES", "no extractable raster images found.")
    return ExtractImagesOut(image_count=len(extracted), images=extracted)


class PdfLink(Input):
    page: int
    uri: str | None = None
    rect: list[float] = Field(default_factory=list)


class ExtractLinksIn(PdfInput):
    pages: str = "all"


class ExtractLinksOut(Input):
    link_count: int
    links: list[PdfLink]


@tool(
    name="document.pdf.extract_links",
    summary="List hyperlinks with their page and rectangle.",
    inputs=ExtractLinksIn,
    outputs=ExtractLinksOut,
    engines=("pikepdf",),
    tags=("pdf", "links"),
)
def extract_links(ctx: ToolContext, req: ExtractLinksIn) -> ExtractLinksOut:
    password = password_of(req.password)
    links: list[PdfLink] = []
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        indices = resolve_pages(req.pages, total)
        for index in indices:
            annotations: Any = pdf.pages[index].obj.get("/Annots") or []
            for annotation in annotations:
                if str(annotation.get("/Subtype")) != "/Link":
                    continue
                action = annotation.get("/A")
                uri = None
                if action is not None:
                    uri = action.get("/URI")
                rect = [float(value) for value in annotation.get("/Rect", [])]
                links.append(
                    PdfLink(
                        page=index + 1,
                        uri=str(uri) if uri is not None else None,
                        rect=rect,
                    )
                )
    return ExtractLinksOut(link_count=len(links), links=links)
