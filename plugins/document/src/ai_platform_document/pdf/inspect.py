from __future__ import annotations

import io
import subprocess
from typing import Any

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from ai_platform.core.engines.protocol import status
from pydantic import Field

from .._shared.page_ops import pages as resolve_pages
from .._shared.pdfio import open_pikepdf, open_reader, render_pages
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_METADATA_KEYS = {
    "title": "/Title",
    "author": "/Author",
    "subject": "/Subject",
    "keywords": "/Keywords",
    "creator": "/Creator",
    "producer": "/Producer",
}

_PERMISSION_FIELDS = (
    "accessibility",
    "extract",
    "modify_annotation",
    "modify_assembly",
    "modify_form",
    "modify_other",
    "print_lowres",
    "print_highres",
)


class PageSize(Input):
    width_pt: float
    height_pt: float
    width_mm: float
    height_mm: float
    rotation: int = 0


class OutlineNode(Input):
    title: str
    page: int | None = None
    children: list[OutlineNode] = Field(default_factory=list)


class PdfInfo(Input):
    page_count: int
    encrypted: bool
    pdf_version: str | None = None
    metadata: dict[str, str | None] = Field(default_factory=dict)
    permissions: dict[str, bool] | None = None
    page_sizes: list[PageSize] = Field(default_factory=list)
    outline: list[OutlineNode] | None = None


class InspectIn(PdfInput):
    include_outline: bool = True
    include_page_sizes: bool = True


class InspectOut(Input):
    info: PdfInfo


def _metadata_dict(reader: Any) -> dict[str, str | None]:
    meta = reader.metadata
    if meta is None:
        return {key: None for key in _METADATA_KEYS}

    def text(value: Any) -> str | None:
        if value is None:
            return None
        return str(value)

    def iso(value: Any) -> str | None:
        if value is None:
            return None
        formatter = getattr(value, "isoformat", None)
        return str(formatter()) if callable(formatter) else str(value)

    return {
        "title": text(meta.title),
        "author": text(meta.author),
        "subject": text(meta.subject),
        "keywords": text(meta.keywords),
        "creator": text(meta.creator),
        "producer": text(meta.producer),
        "creation_date": iso(getattr(meta, "creation_date", None)),
        "modification_date": iso(getattr(meta, "modification_date", None)),
    }


def _outline(reader: Any, entries: Any) -> list[OutlineNode]:
    nodes: list[OutlineNode] = []
    for entry in entries or []:
        if isinstance(entry, list):
            if nodes:
                nodes[-1].children = _outline(reader, entry)
            continue
        page_number: int | None = None
        try:
            resolved = reader.get_destination_page_number(entry)
            page_number = resolved + 1 if resolved is not None and resolved >= 0 else None
        except Exception:
            page_number = None
        nodes.append(OutlineNode(title=str(getattr(entry, "title", "")), page=page_number))
    return nodes


@tool(
    name="document.pdf.inspect",
    summary="Read PDF structure: pages, metadata, encryption, permissions, outline.",
    inputs=InspectIn,
    outputs=InspectOut,
    engines=("pypdf", "pikepdf"),
    tags=("pdf", "read"),
    examples=({"file": {"file_id": "<id>"}},),
)
def inspect(ctx: ToolContext, req: InspectIn) -> InspectOut:
    password = password_of(req.password)
    reader, _ = open_reader(ctx, req.file, password)

    page_sizes: list[PageSize] = []
    if req.include_page_sizes:
        for page in reader.pages:
            box = page.mediabox
            rotation = int(page.get("/Rotate", 0) or 0) % 360
            page_sizes.append(
                PageSize(
                    width_pt=float(box.width),
                    height_pt=float(box.height),
                    width_mm=float(box.width) * 25.4 / 72.0,
                    height_mm=float(box.height) * 25.4 / 72.0,
                    rotation=rotation,
                )
            )

    permissions: dict[str, bool] | None = None
    with open_pikepdf(ctx, req.file, password) as pdf:
        allow = pdf.allow
        permissions = {name: bool(getattr(allow, name)) for name in _PERMISSION_FIELDS}

    return InspectOut(
        info=PdfInfo(
            page_count=len(reader.pages),
            encrypted=reader.is_encrypted,
            pdf_version=str(reader.pdf_header).removeprefix("%PDF-"),
            metadata=_metadata_dict(reader),
            permissions=permissions,
            page_sizes=page_sizes,
            outline=_outline(reader, reader.outline) if req.include_outline else None,
        )
    )


class MetadataIn(PdfInput):
    set: dict[str, str] | None = None
    clear_all: bool = False


class MetadataOut(Input):
    metadata: dict[str, str | None]
    artifact: ArtifactRef | None = None


@tool(
    name="document.pdf.metadata",
    summary="Read or update PDF document metadata (title, author, subject, keywords).",
    inputs=MetadataIn,
    outputs=MetadataOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdf", "pikepdf"),
    tags=("pdf", "metadata"),
)
def metadata(ctx: ToolContext, req: MetadataIn) -> MetadataOut:
    password = password_of(req.password)
    reader, _ = open_reader(ctx, req.file, password)
    if not req.set and not req.clear_all:
        return MetadataOut(metadata=_metadata_dict(reader))

    unknown = set(req.set or {}) - set(_METADATA_KEYS)
    if unknown:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unsupported metadata keys: {', '.join(sorted(unknown))}",
            hint=f"Allowed keys: {', '.join(_METADATA_KEYS)}",
        )

    output = ctx.temp_path(pdf_name(req.file, "metadata"))
    with open_pikepdf(ctx, req.file, password) as pdf:
        if req.clear_all:
            for key in _METADATA_KEYS.values():
                if key in pdf.docinfo:
                    del pdf.docinfo[key]
        for key, value in (req.set or {}).items():
            pdf.docinfo[_METADATA_KEYS[key]] = value
        pdf.save(output)
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    updated, _ = open_reader(ctx, _artifact_ref(artifact), password)
    return MetadataOut(metadata=_metadata_dict(updated), artifact=artifact)

class ValidateIn(PdfInput):
    pass


class ValidationIssue(Input):
    severity: str
    message: str


class ValidateOut(Input):
    valid: bool
    issues: list[ValidationIssue]
    engines_used: list[str]


@tool(
    name="document.pdf.validate",
    summary="Validate PDF structure and report corruption or warnings.",
    inputs=ValidateIn,
    outputs=ValidateOut,
    engines=("pypdf",),
    tags=("pdf", "quality"),
)
def validate(ctx: ToolContext, req: ValidateIn) -> ValidateOut:
    password = password_of(req.password)
    reader, path = open_reader(ctx, req.file, password)
    issues: list[ValidationIssue] = []
    engines_used = ["pypdf"]
    for index, page in enumerate(reader.pages):
        try:
            _ = page.mediabox
        except Exception as exc:
            issues.append(ValidationIssue(severity="error", message=f"page {index + 1}: {exc}"))

    qpdf = status("qpdf")
    if qpdf.available:
        engines_used.append("qpdf")
        argv = ["qpdf"]
        if password:
            argv.append(f"--password={password}")
        argv.extend(["--check", str(path)])
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=60, check=False, errors="replace"
            )
            output = (proc.stdout + proc.stderr).strip()
            if proc.returncode >= 3:
                issues.append(
                    ValidationIssue(severity="error", message=output[:4000] or "qpdf check failed")
                )
            elif proc.returncode == 2:
                issues.append(
                    ValidationIssue(severity="warning", message=output[:4000] or "qpdf warnings")
                )
        except (OSError, subprocess.SubprocessError) as exc:
            issues.append(ValidationIssue(severity="warning", message=f"qpdf failed: {exc}"))
    else:
        ctx.warn("QPDF_MISSING", "qpdf is not installed; structural checks limited to pypdf.")

    return ValidateOut(
        valid=not any(issue.severity == "error" for issue in issues),
        issues=issues,
        engines_used=engines_used,
    )


class BookmarksIn(PdfInput):
    pass


class BookmarksOut(Input):
    outline: list[OutlineNode]


@tool(
    name="document.pdf.bookmarks",
    summary="Read the PDF bookmark/outline tree.",
    inputs=BookmarksIn,
    outputs=BookmarksOut,
    engines=("pypdf",),
    tags=("pdf", "read"),
)
def bookmarks(ctx: ToolContext, req: BookmarksIn) -> BookmarksOut:
    reader, _ = open_reader(ctx, req.file, password_of(req.password))
    return BookmarksOut(outline=_outline(reader, reader.outline))


class RenderIn(PdfInput):
    pages: str = "all"
    dpi: int = Field(default=150, ge=36, le=600)
    image_format: str = Field(default="png", pattern="^(png|jpeg)$")
    quality: int = Field(default=85, ge=1, le=100)


class RenderedPage(Input):
    page: int
    width: int
    height: int
    dpi: int
    artifact: ArtifactRef


class RenderOut(Input):
    page_count: int
    images: list[RenderedPage]


@tool(
    name="document.pdf.render_pages",
    summary="Render PDF pages to PNG or JPEG images.",
    inputs=RenderIn,
    outputs=RenderOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdfium2", "pillow", "pikepdf"),
    tags=("pdf", "image"),
)
def render_pages_tool(ctx: ToolContext, req: RenderIn) -> RenderOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
    indices = resolve_pages(req.pages, total)
    if len(indices) > 500:
        raise ToolError(ErrorCode.LIMIT_EXCEEDED, "render at most 500 pages per call")
    path = ctx.materialize(req.file)
    images: list[RenderedPage] = []
    for index, image, _size in render_pages(
        ctx, path, indices, dpi=req.dpi, password=password
    ):
        buffer = io.BytesIO()
        if req.image_format == "png":
            image.save(buffer, format="PNG", optimize=True)
            ext, mime = "png", "image/png"
        else:
            image.save(buffer, format="JPEG", quality=req.quality, optimize=True)
            ext, mime = "jpg", "image/jpeg"
        artifact = ctx.emit(
            buffer.getvalue(), filename=f"page-{index + 1:03d}.{ext}", mime=mime
        )
        images.append(
            RenderedPage(
                page=index + 1,
                width=image.width,
                height=image.height,
                dpi=req.dpi,
                artifact=artifact,
            )
        )
    return RenderOut(page_count=total, images=images)


def _artifact_ref(artifact: ArtifactRef) -> FileRef:
    return FileRef(file_id=artifact.id, filename=artifact.filename, mime=artifact.mime)
