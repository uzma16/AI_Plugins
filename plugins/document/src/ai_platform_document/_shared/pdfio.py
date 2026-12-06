from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
from ai_platform.core import ErrorCode, FileRef, ToolContext, ToolError
from PIL import Image
from pypdf import PdfReader


@contextmanager
def open_pikepdf(
    ctx: ToolContext, file: FileRef, password: str | None
) -> Iterator[pikepdf.Pdf]:
    path = ctx.materialize(file)
    try:
        pdf = pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as exc:
        code = ErrorCode.WRONG_PASSWORD if password else ErrorCode.PASSWORD_REQUIRED
        message = "wrong PDF password" if password else "PDF is password protected"
        raise ToolError(
            code,
            message,
            hint="Pass `password` with the document password." if not password else None,
        ) from exc
    except pikepdf.PdfError as exc:
        raise ToolError(
            ErrorCode.CORRUPT_INPUT,
            f"cannot open PDF: {exc}",
            hint="The file may be truncated or not a PDF.",
        ) from exc
    try:
        yield pdf
    finally:
        pdf.close()


def open_reader(
    ctx: ToolContext, file: FileRef, password: str | None
) -> tuple[PdfReader, Path]:
    path = ctx.materialize(file)
    try:
        reader = PdfReader(str(path), strict=False)
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot read PDF: {exc}") from exc
    if reader.is_encrypted:
        if not password:
            raise ToolError(
                ErrorCode.PASSWORD_REQUIRED,
                "PDF is password protected",
                hint="Pass `password` with the document password.",
            )
        if not reader.decrypt(password):
            raise ToolError(ErrorCode.WRONG_PASSWORD, "wrong PDF password")
    ctx.require_pages(len(reader.pages))
    return reader, path


@contextmanager
def open_pdfium(path: Path, password: str | None) -> Iterator[pdfium.PdfDocument]:
    try:
        document = pdfium.PdfDocument(str(path), password=password)
    except pdfium.PdfiumError as exc:
        text = str(exc).lower()
        if "password" in text:
            code = ErrorCode.WRONG_PASSWORD if password else ErrorCode.PASSWORD_REQUIRED
            raise ToolError(code, "PDF is password protected") from exc
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot render PDF: {exc}") from exc
    try:
        yield document
    finally:
        document.close()


def check_pixel_limit(ctx: ToolContext, width_pt: float, height_pt: float, dpi: int) -> None:
    scale = dpi / 72.0
    pixels = (width_pt * scale) * (height_pt * scale)
    if pixels > ctx.settings.max_pixels:
        raise ToolError(
            ErrorCode.LIMIT_EXCEEDED,
            f"page would rasterize to {int(pixels):,} pixels at {dpi} dpi",
            hint=f"Lower `dpi` or raise the limit (current {ctx.settings.max_pixels:,}).",
        )


def render_pages(
    ctx: ToolContext,
    path: Path,
    indices: list[int],
    *,
    dpi: int,
    password: str | None,
) -> Iterator[tuple[int, Image.Image, tuple[float, float]]]:
    """Yield (0-based page index, RGB image, page size in points)."""

    with open_pdfium(path, password) as document:
        if len(document) > ctx.settings.max_pages:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"document has {len(document)} pages; limit is {ctx.settings.max_pages}",
            )
        for index in indices:
            page = document[index]
            try:
                width, height = page.get_size()
                check_pixel_limit(ctx, width, height, dpi)
                bitmap = page.render(scale=dpi / 72.0)
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()
            yield index, image, (width, height)


def open_pdfplumber(path: Path, password: str | None) -> Any:
    import pdfplumber

    try:
        return pdfplumber.open(path, password=password or "")
    except Exception as exc:
        text = str(exc).lower()
        if "password" in text:
            code = ErrorCode.WRONG_PASSWORD if password else ErrorCode.PASSWORD_REQUIRED
            raise ToolError(code, "PDF is password protected") from exc
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open PDF: {exc}") from exc
