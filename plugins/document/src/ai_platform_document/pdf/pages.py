from __future__ import annotations

from typing import Literal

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
from pydantic import Field, SecretStr

from .._shared.page_ops import groups as page_groups
from .._shared.page_ops import pages as resolve_pages
from .._shared.page_ops import permutation as resolve_permutation
from .._shared.pdfio import open_pikepdf
from .._shared.schemas import Input, PdfInput, password_of, pdf_name, stem_of


class MergeIn(Input):
    files: list[FileRef] = Field(min_length=1)
    password: SecretStr | None = None
    output_filename: str | None = None


class MergeOut(Input):
    page_count: int
    input_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.merge",
    summary="Merge several PDFs into one document, preserving page order.",
    inputs=MergeIn,
    outputs=MergeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def merge(ctx: ToolContext, req: MergeIn) -> MergeOut:
    output = pikepdf.Pdf.new()
    total = 0
    password = password_of(req.password)
    for ref in req.files:
        with open_pikepdf(ctx, ref, password) as source:
            total += len(source.pages)
            ctx.require_pages(total)
            output.pages.extend(source.pages)
    artifact = _save(ctx, output, req.output_filename or "merged.pdf")
    return MergeOut(page_count=total, input_count=len(req.files), artifact=artifact)


class SplitIn(PdfInput):
    mode: Literal["single", "ranges", "every_n"] = "single"
    ranges: str | None = None
    every_n: int | None = Field(default=None, ge=1, le=1000)
    max_parts: int = Field(default=200, ge=1, le=200)
    output_prefix: str | None = None


class SplitPart(Input):
    index: int
    pages: str
    page_count: int
    artifact: ArtifactRef


class SplitOut(Input):
    part_count: int
    parts: list[SplitPart]


@tool(
    name="document.pdf.split",
    summary="Split a PDF by ranges, every N pages, or into single pages.",
    inputs=SplitIn,
    outputs=SplitOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def split(ctx: ToolContext, req: SplitIn) -> SplitOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as source:
        total = len(source.pages)

    if req.mode == "single":
        plan = [[index] for index in range(total)]
    elif req.mode == "ranges":
        if not req.ranges:
            raise ToolError(ErrorCode.INVALID_INPUT, "`ranges` is required when mode='ranges'")
        plan = page_groups(req.ranges, total)
    else:
        if not req.every_n:
            raise ToolError(ErrorCode.INVALID_INPUT, "`every_n` is required when mode='every_n'")
        plan = [list(range(i, min(i + req.every_n, total))) for i in range(0, total, req.every_n)]

    if len(plan) > req.max_parts:
        raise ToolError(
            ErrorCode.LIMIT_EXCEEDED,
            f"split would produce {len(plan)} files; max_parts is {req.max_parts}",
        )

    prefix = req.output_prefix or stem_of(req.file)
    parts: list[SplitPart] = []
    for index, page_indices in enumerate(plan, start=1):
        with open_pikepdf(ctx, req.file, password) as source:
            part = pikepdf.Pdf.new()
            part.pages.extend(source.pages[i] for i in page_indices)
            name = f"{prefix}-part-{index:03d}.pdf"
            artifact = _save(ctx, part, name)
        parts.append(
            SplitPart(
                index=index,
                pages=_label(page_indices),
                page_count=len(page_indices),
                artifact=artifact,
            )
        )
    return SplitOut(part_count=len(parts), parts=parts)


class ExtractPagesIn(PdfInput):
    pages: str = "1"
    output_filename: str | None = None


class ExtractPagesOut(Input):
    page_count: int
    pages: list[int]
    artifact: ArtifactRef


@tool(
    name="document.pdf.extract_pages",
    summary="Create a new PDF containing only the requested pages, in order.",
    inputs=ExtractPagesIn,
    outputs=ExtractPagesOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def extract_pages(ctx: ToolContext, req: ExtractPagesIn) -> ExtractPagesOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as source:
        total = len(source.pages)
        indices = resolve_pages(req.pages, total)
        output = pikepdf.Pdf.new()
        output.pages.extend(source.pages[i] for i in indices)
        artifact = _save(ctx, output, req.output_filename or pdf_name(req.file, "pages"))
    return ExtractPagesOut(
        page_count=len(indices), pages=[i + 1 for i in indices], artifact=artifact
    )


class ReorderIn(PdfInput):
    order: str
    output_filename: str | None = None


class ReorderOut(Input):
    page_count: int
    order: list[int]
    artifact: ArtifactRef


@tool(
    name="document.pdf.reorder",
    summary="Reorder every page; `order` must list all pages exactly once (e.g. '3,1,2').",
    inputs=ReorderIn,
    outputs=ReorderOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def reorder(ctx: ToolContext, req: ReorderIn) -> ReorderOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as source:
        total = len(source.pages)
        order = resolve_permutation(req.order, total)
        output = pikepdf.Pdf.new()
        output.pages.extend(source.pages[i] for i in order)
        artifact = _save(ctx, output, req.output_filename or pdf_name(req.file, "reordered"))
    return ReorderOut(page_count=total, order=[i + 1 for i in order], artifact=artifact)


class RotateIn(PdfInput):
    pages: str = "all"
    angle: Literal[90, 180, 270] = 90
    relative: bool = True
    output_filename: str | None = None


class RotateOut(Input):
    rotated_pages: list[int]
    angle: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.rotate",
    summary="Rotate selected pages by 90, 180, or 270 degrees.",
    inputs=RotateIn,
    outputs=RotateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def rotate(ctx: ToolContext, req: RotateIn) -> RotateOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        indices = resolve_pages(req.pages, total)
        for index in indices:
            pdf.pages[index].rotate(req.angle, relative=req.relative)
        artifact = _save(ctx, pdf, req.output_filename or pdf_name(req.file, "rotated"))
    return RotateOut(rotated_pages=[i + 1 for i in indices], angle=req.angle, artifact=artifact)


class DeletePagesIn(PdfInput):
    pages: str
    output_filename: str | None = None


class DeletePagesOut(Input):
    removed_count: int
    remaining_count: int
    artifact: ArtifactRef


@tool(
    name="document.pdf.delete_pages",
    summary="Delete selected pages from a PDF.",
    inputs=DeletePagesIn,
    outputs=DeletePagesOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "pages"),
)
def delete_pages(ctx: ToolContext, req: DeletePagesIn) -> DeletePagesOut:
    password = password_of(req.password)
    with open_pikepdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        indices = sorted(set(resolve_pages(req.pages, total)))
        if len(indices) >= total:
            raise ToolError(ErrorCode.INVALID_INPUT, "cannot delete every page")
        for index in reversed(indices):
            del pdf.pages[index]
        artifact = _save(ctx, pdf, req.output_filename or pdf_name(req.file, "deleted"))
    return DeletePagesOut(
        removed_count=len(indices), remaining_count=total - len(indices), artifact=artifact
    )


def _save(ctx: ToolContext, pdf: pikepdf.Pdf, filename: str) -> ArtifactRef:
    output = ctx.temp_path(filename)
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")
    pdf.save(output)
    pdf.close()
    return ctx.emit(output, filename=output.name, mime="application/pdf")


def _label(indices: list[int]) -> str:
    if not indices:
        return ""
    runs: list[str] = []
    start = previous = indices[0]
    for index in indices[1:]:
        if index == previous + 1:
            previous = index
            continue
        runs.append(_run(start, previous))
        start = previous = index
    runs.append(_run(start, previous))
    return ",".join(runs)


def _run(start: int, end: int) -> str:
    first, last = start + 1, end + 1
    return str(first) if first == last else f"{first}-{last}"
