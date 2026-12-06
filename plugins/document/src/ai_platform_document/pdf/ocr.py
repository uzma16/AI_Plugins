from __future__ import annotations

import io

from ai_platform.core import ArtifactRef, ErrorCode, SideEffect, ToolContext, ToolError, tool
from pydantic import Field
from pypdf import PdfReader, PdfWriter

from .._shared.page_ops import pages as resolve_pages
from .._shared.pdfio import open_pikepdf, render_pages
from .._shared.schemas import Input, PdfInput, password_of, pdf_name, stem_of


class OcrPage(Input):
    page: int
    text: str
    char_count: int


class OcrIn(PdfInput):
    pages: str = "all"
    language: str = Field(default="eng", min_length=2)
    dpi: int = Field(default=300, ge=72, le=600)
    make_searchable: bool = True
    as_file: bool = True
    output_filename: str | None = None


class OcrOut(Input):
    page_count: int
    char_count: int
    text: str
    pages: list[OcrPage]
    searchable_pdf: ArtifactRef | None = None
    text_artifact: ArtifactRef | None = None


@tool(
    name="document.pdf.ocr",
    summary="OCR a scanned PDF with Tesseract and optionally build a searchable PDF.",
    inputs=OcrIn,
    outputs=OcrOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("tesseract", "pytesseract", "pypdfium2", "pypdf"),
    tags=("pdf", "ocr"),
)
def ocr(ctx: ToolContext, req: OcrIn) -> OcrOut:
    import pytesseract

    password = password_of(req.password)
    path = ctx.materialize(req.file)
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
    indices = resolve_pages(req.pages, total)

    writer = PdfWriter() if req.make_searchable else None
    page_texts: list[OcrPage] = []
    for index, image, _size in render_pages(
        ctx, path, indices, dpi=req.dpi, password=password
    ):
        try:
            if writer is not None:
                pdf_bytes = pytesseract.image_to_pdf_or_hocr(
                    image, extension="pdf", lang=req.language
                )
                page_reader = PdfReader(io.BytesIO(pdf_bytes))
                text = page_reader.pages[0].extract_text() or ""
                writer.append(page_reader)
            else:
                text = pytesseract.image_to_string(image, lang=req.language)
        except Exception as exc:
            raise ToolError(
                ErrorCode.ENGINE_FAILED,
                f"Tesseract OCR failed on page {index + 1}: {exc}",
                hint="Check that the requested language pack is installed.",
            ) from exc
        page_texts.append(OcrPage(page=index + 1, text=text, char_count=len(text)))

    full_text = "\n\f\n".join(item.text for item in page_texts)
    searchable = None
    if writer is not None and page_texts:
        buffer = io.BytesIO()
        writer.write(buffer)
        searchable = ctx.emit(
            buffer.getvalue(),
            filename=req.output_filename or pdf_name(req.file, "ocr"),
            mime="application/pdf",
        )
    if not full_text.strip():
        ctx.warn("NO_TEXT", "OCR produced no text; check scan quality and language.")
    text_artifact = None
    if req.as_file:
        text_artifact = ctx.emit_text(
            full_text, filename=f"{stem_of(req.file)}-ocr.txt"
        )
    return OcrOut(
        page_count=total,
        char_count=len(full_text),
        text=full_text,
        pages=page_texts,
        searchable_pdf=searchable,
        text_artifact=text_artifact,
    )
