from __future__ import annotations

import io
from typing import Literal

import pikepdf
from ai_platform.core import ArtifactRef, SideEffect, ToolContext, tool
from PIL import Image
from pydantic import Field

from .._shared.build import images_to_pdf
from .._shared.pdfio import open_pikepdf, render_pages
from .._shared.schemas import Input, PdfInput, password_of, pdf_name


class CompressIn(PdfInput):
    mode: Literal["lossless", "raster"] = "lossless"
    quality: int = Field(default=75, ge=1, le=100)
    dpi: int = Field(default=150, ge=36, le=600)
    output_filename: str | None = None


class CompressOut(Input):
    mode: str
    original_bytes: int
    output_bytes: int
    ratio: float
    page_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.compress",
    summary="Shrink a PDF losslessly, or rasterize pages for stronger compression.",
    inputs=CompressIn,
    outputs=CompressOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf", "pypdfium2", "pillow", "reportlab"),
    tags=("pdf", "optimize"),
)
def compress(ctx: ToolContext, req: CompressIn) -> CompressOut:
    password = password_of(req.password)
    path = ctx.materialize(req.file)
    original_bytes = path.stat().st_size
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "compressed"))
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")

    with open_pikepdf(ctx, req.file, password) as pdf:
        page_count = len(pdf.pages)
        if req.mode == "lossless":
            pdf.save(
                output,
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                recompress_flate=True,
            )
        else:
            rasterized: list[tuple[Image.Image, tuple[float, float]]] = []
            for _index, image, size in render_pages(
                ctx, path, list(range(page_count)), dpi=req.dpi, password=password
            ):
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=req.quality, optimize=True)
                buffer.seek(0)
                rasterized.append((Image.open(buffer).convert("RGB"), size))
            images_to_pdf(rasterized, output, dpi=req.dpi)
            ctx.warn(
                "TEXT_LAYER_REMOVED",
                "raster compression rebuilds pages as images; text is no longer selectable.",
            )

    output_bytes = output.stat().st_size
    ratio = output_bytes / original_bytes if original_bytes else 1.0
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return CompressOut(
        mode=req.mode,
        original_bytes=original_bytes,
        output_bytes=output_bytes,
        ratio=round(ratio, 4),
        page_count=page_count,
        artifact=artifact,
    )
