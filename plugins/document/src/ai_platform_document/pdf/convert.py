from __future__ import annotations

import csv
import io
import shutil
import subprocess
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
from ai_platform.core.engines.protocol import require_engine
from ai_platform.core.registry.registry import Registry
from ai_platform.media import save_image
from PIL import Image
from pydantic import Field, SecretStr

from .._shared.build import images_to_pdf
from .._shared.pdfio import open_pdfium, open_pdfplumber
from .._shared.schemas import Input, password_of, stem_of

_MIME_BY_FORMAT = {
    "pdf": "application/pdf",
    "txt": "text/plain; charset=utf-8",
    "csv": "text/csv",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "bmp": "image/bmp",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def _format_of(ref: FileRef) -> str:
    suffix = Path(ref.filename or "").suffix.lower().lstrip(".")
    if suffix:
        return "jpg" if suffix == "jpeg" else suffix
    mime = (ref.mime or "").lower()
    if "pdf" in mime:
        return "pdf"
    if "png" in mime:
        return "png"
    if "jpeg" in mime or "jpg" in mime:
        return "jpg"
    if "wordprocessingml" in mime:
        return "docx"
    if "spreadsheetml" in mime:
        return "xlsx"
    if "presentationml" in mime:
        return "pptx"
    raise ToolError(ErrorCode.UNSUPPORTED_FORMAT, "cannot determine the source file format")


class ConvertIn(Input):
    file: FileRef
    target: Literal[
        "txt", "csv", "pdf", "png", "jpg", "webp", "tiff", "bmp", "docx"
    ]
    password: SecretStr | None = None
    dpi: int = Field(default=150, ge=36, le=600)
    page: int = Field(default=1, ge=1)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class ConvertOut(Input):
    source_format: str
    target_format: str
    engines: list[str]
    artifact: ArtifactRef


@tool(
    name="document.convert",
    summary="Convert between supported formats via the conversion graph.",
    inputs=ConvertIn,
    outputs=ConvertOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    tags=("document", "convert"),
)
def convert(ctx: ToolContext, req: ConvertIn) -> ConvertOut:
    source = _format_of(req.file)
    target = req.target
    edges = ctx.conversions.resolve(source, target)
    if edges is None:
        available = ", ".join(ctx.conversions.targets(source)) or "none"
        raise ToolError(
            ErrorCode.UNSUPPORTED_FORMAT,
            f"no conversion path from {source} to {target}",
            hint=f"Available targets from {source}: {available}",
        )
    engines = [edge.engine for edge in edges if edge.engine]
    for engine in engines:
        require_engine(engine)

    current = ctx.materialize(req.file)
    options: dict[str, Any] = {
        "password": password_of(req.password),
        "dpi": req.dpi,
        "page": req.page,
        "image_dpi": 96,
        "target": target,
        "quality": req.quality,
    }
    for edge in edges:
        current = edge.handler(ctx, current, options)

    filename = req.output_filename or f"{stem_of(req.file)}.{target}"
    if not filename.lower().endswith(f".{target}"):
        filename = f"{filename}.{target}"
    artifact = ctx.emit(
        current,
        filename=filename,
        mime=_MIME_BY_FORMAT.get(target, "application/octet-stream"),
    )
    return ConvertOut(
        source_format=source, target_format=target, engines=engines, artifact=artifact
    )


class FromImagesIn(Input):
    files: list[FileRef] = Field(min_length=1)
    image_dpi: int = Field(default=96, ge=36, le=600)
    output_filename: str | None = None


class FromImagesOut(Input):
    page_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.from_images",
    summary="Build a PDF from one or more images, one image per page.",
    inputs=FromImagesIn,
    outputs=FromImagesOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "reportlab"),
    tags=("pdf", "create", "images"),
)
def from_images(ctx: ToolContext, req: FromImagesIn) -> FromImagesOut:
    pages: list[tuple[Image.Image, tuple[float, float]]] = []
    for ref in req.files:
        path = ctx.materialize(ref)
        try:
            with Image.open(path) as probe:
                image = probe.convert("RGB")
        except Exception as exc:
            raise ToolError(
                ErrorCode.INVALID_INPUT, f"cannot read image {ref.filename}: {exc}"
            ) from exc
        width = image.width * 72.0 / req.image_dpi
        height = image.height * 72.0 / req.image_dpi
        pages.append((image, (width, height)))
    stem = Path(req.files[0].filename).stem if req.files[0].filename else "images"
    output = ctx.temp_path(req.output_filename or f"{stem}-images.pdf")
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")
    images_to_pdf(pages, output, dpi=req.image_dpi)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return FromImagesOut(page_count=len(pages), artifact=artifact)


# ---------------------------------------------------------------------------
# Conversion handlers
# ---------------------------------------------------------------------------


def _pdf_to_txt(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    pdf = open_pdfplumber(path, options.get("password"))
    try:
        text = "\n\f\n".join((page.extract_text() or "") for page in pdf.pages)
    finally:
        pdf.close()
    output = ctx.temp_path(f"{path.stem}.txt")
    output.write_text(text, encoding="utf-8")
    return output


def _pdf_to_png(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    dpi = int(options.get("dpi", 150))
    page_number = int(options.get("page", 1))
    with open_pdfium(path, options.get("password")) as document:
        if page_number > len(document):
            raise ToolError(
                ErrorCode.INVALID_INPUT, f"page {page_number} is outside 1-{len(document)}"
            )
        page = document[page_number - 1]
        bitmap = page.render(scale=dpi / 72.0)
        try:
            image = bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
            page.close()
    output = ctx.temp_path(f"{path.stem}-page-{page_number}.png")
    image.save(output, format="PNG", optimize=True)
    return output


def _office_to_pdf(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    binary = shutil.which("soffice")
    if not binary:
        raise ToolError(ErrorCode.ENGINE_MISSING, "LibreOffice soffice is not available")
    outdir = ctx.temp_path(f"office-{path.stem}")
    outdir.mkdir(parents=True, exist_ok=True)
    profile = ctx.temp_path("lo-profile").resolve()
    argv = [
        binary,
        "--headless",
        "--norestore",
        f"-env:UserInstallation={profile.as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(path),
    ]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=180, check=False, errors="replace"
        )
    except subprocess.SubprocessError as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"LibreOffice conversion failed: {exc}") from exc
    produced = outdir / f"{path.stem}.pdf"
    if proc.returncode != 0 or not produced.exists():
        raise ToolError(
            ErrorCode.ENGINE_FAILED,
            "LibreOffice did not produce a PDF",
            details={"returncode": proc.returncode, "output": (proc.stdout + proc.stderr)[:2000]},
        )
    return produced


def _image_to_pdf(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    dpi = int(options.get("image_dpi", 96))
    try:
        with Image.open(path) as probe:
            image = probe.convert("RGB")
    except Exception as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"cannot read image: {exc}") from exc
    output = ctx.temp_path(f"{path.stem}.pdf")
    width = image.width * 72.0 / dpi
    height = image.height * 72.0 / dpi
    images_to_pdf([(image, (width, height))], output, dpi=dpi)
    return output


def _pdf_to_docx(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    from docx import Document

    pdf = open_pdfplumber(path, options.get("password"))
    document = Document()
    try:
        for index, page in enumerate(pdf.pages, start=1):
            if index > 1:
                document.add_page_break()  # type: ignore[no-untyped-call]
            text = page.extract_text() or ""
            for line in text.splitlines():
                if line.strip():
                    document.add_paragraph(line)
            for raw in page.extract_tables() or []:
                rows = [
                    ["" if cell is None else str(cell) for cell in row]
                    for row in raw
                    if row
                ]
                if not rows:
                    continue
                columns = max(len(row) for row in rows)
                table = document.add_table(rows=0, cols=columns)
                table.style = "Table Grid"
                for row in rows:
                    cells = table.add_row().cells
                    for position, value in enumerate(row[:columns]):
                        cells[position].text = value
    finally:
        pdf.close()
    output = ctx.temp_path(f"{path.stem}.docx")
    document.save(str(output))
    ctx.warn(
        "PDF_TO_DOCX_REFLOW",
        "text and tables are rebuilt; original fonts, images and layout are not preserved.",
    )
    return output


def _docx_to_txt(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    from docx import Document

    try:
        document = Document(str(path))
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot read DOCX: {exc}") from exc
    lines = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lines.append("\t".join(cell.text for cell in row.cells))
    output = ctx.temp_path(f"{path.stem}.txt")
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def _pptx_to_txt(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    from pptx import Presentation

    try:
        presentation = Presentation(str(path))
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot read PPTX: {exc}") from exc
    chunks: list[str] = []
    for slide in presentation.slides:
        lines: list[str] = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for paragraph in shape.text_frame.paragraphs:
                if paragraph.text.strip():
                    lines.append(paragraph.text)
        chunks.append("\n".join(lines))
    output = ctx.temp_path(f"{path.stem}.txt")
    output.write_text("\n\f\n".join(chunks), encoding="utf-8")
    return output


def _xlsx_to_csv(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(str(path), data_only=True, read_only=True)
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot read XLSX: {exc}") from exc
    try:
        names = workbook.sheetnames
        worksheet = workbook[names[0]]
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        for row in worksheet.iter_rows(values_only=True):
            writer.writerow(["" if value is None else value for value in row])
    finally:
        workbook.close()
    if len(names) > 1:
        ctx.warn(
            "SHEETS_SKIPPED",
            f"only the first sheet '{names[0]}' was converted to CSV.",
        )
    output = ctx.temp_path(f"{path.stem}.csv")
    output.write_text(buffer.getvalue(), encoding="utf-8", newline="")
    return output


def _image_to_image(ctx: ToolContext, path: Path, options: dict[str, Any]) -> Path:
    target = str(options.get("target") or "png")
    quality = int(options.get("quality", 90))
    try:
        with Image.open(path) as probe:
            image = probe.copy()
    except Exception as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"cannot read image: {exc}") from exc
    output = ctx.temp_path(f"{path.stem}.{target}")
    save_image(image, output, target, quality=quality)
    return output


def register_conversions(registry: Registry) -> None:
    registry.add_conversion("pdf", "txt", _pdf_to_txt, engine="pdfplumber")
    registry.add_conversion("pdf", "png", _pdf_to_png, engine="pypdfium2")
    registry.add_conversion("pdf", "docx", _pdf_to_docx, engine="docx")
    registry.add_conversion("docx", "txt", _docx_to_txt, engine="docx")
    registry.add_conversion("pptx", "txt", _pptx_to_txt, engine="pptx")
    registry.add_conversion("xlsx", "csv", _xlsx_to_csv, engine="openpyxl")
    for source in ("docx", "xlsx", "pptx"):
        registry.add_conversion(source, "pdf", _office_to_pdf, engine="soffice")
    image_formats = ("png", "jpg", "webp", "tiff", "bmp")
    for source in image_formats:
        registry.add_conversion(source, "pdf", _image_to_pdf, engine="pillow")
        for target in image_formats:
            if source != target:
                registry.add_conversion(source, target, _image_to_image, engine="pillow")


__all__ = [
    "ConvertIn",
    "ConvertOut",
    "FromImagesIn",
    "FromImagesOut",
    "convert",
    "from_images",
    "register_conversions",
]
