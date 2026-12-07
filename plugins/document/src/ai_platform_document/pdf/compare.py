from __future__ import annotations

import difflib
import io
from pathlib import Path
from typing import Literal

from ai_platform.core import ArtifactRef, FileRef, SideEffect, ToolContext, tool
from PIL import ImageChops
from pydantic import Field, SecretStr

from .._shared.pdfio import check_pixel_limit, open_pdfium, open_pdfplumber
from .._shared.schemas import Input, password_of


class CompareIn(Input):
    a: FileRef
    b: FileRef
    password_a: SecretStr | None = None
    password_b: SecretStr | None = None
    mode: Literal["text", "visual", "both"] = "text"
    dpi: int = Field(default=100, ge=36, le=300)
    include_diff_images: bool = False
    similarity_threshold: float = Field(default=0.995, ge=0, le=1)
    max_diff_lines: int = Field(default=200, ge=10, le=2000)


class PageComparison(Input):
    page: int
    status: str
    similarity: float | None = None
    added_lines: int | None = None
    removed_lines: int | None = None
    diff: str | None = None
    visual_changed_ratio: float | None = None
    visual_bbox: list[int] | None = None
    diff_artifact: ArtifactRef | None = None


class CompareOut(Input):
    pages_a: int
    pages_b: int
    page_count_delta: int
    pages_missing_in_a: list[int]
    pages_missing_in_b: list[int]
    identical: bool
    average_similarity: float | None
    pages: list[PageComparison]


@tool(
    name="document.pdf.compare",
    summary="Compare two PDFs by text and optionally by rendered pixels.",
    inputs=CompareIn,
    outputs=CompareOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pdfplumber", "pypdfium2", "pillow"),
    tags=("pdf", "compare"),
)
def compare(ctx: ToolContext, req: CompareIn) -> CompareOut:
    password_a = password_of(req.password_a)
    password_b = password_of(req.password_b)
    path_a = ctx.materialize(req.a)
    path_b = ctx.materialize(req.b)

    texts_a = _texts(path_a, password_a)
    texts_b = _texts(path_b, password_b)
    overlap = min(len(texts_a), len(texts_b))
    comparisons: list[PageComparison] = []
    similarities: list[float] = []

    for index in range(overlap):
        left, right = texts_a[index], texts_b[index]
        matcher = difflib.SequenceMatcher(None, left, right)
        ratio = matcher.ratio()
        similarities.append(ratio)
        diff_lines = list(
            difflib.unified_diff(
                left.splitlines(),
                right.splitlines(),
                fromfile=f"a-page-{index + 1}",
                tofile=f"b-page-{index + 1}",
                lineterm="",
                n=2,
            )
        )
        added = sum(
            1 for line in diff_lines if line.startswith("+") and not line.startswith("+++")
        )
        removed = sum(
            1 for line in diff_lines if line.startswith("-") and not line.startswith("---")
        )
        diff_text = None
        if ratio < req.similarity_threshold:
            diff_text = "\n".join(diff_lines[: req.max_diff_lines])
            if len(diff_lines) > req.max_diff_lines:
                diff_text += f"\n... {len(diff_lines) - req.max_diff_lines} more lines"
        comparisons.append(
            PageComparison(
                page=index + 1,
                status="identical" if ratio >= req.similarity_threshold else "different",
                similarity=round(ratio, 6),
                added_lines=added,
                removed_lines=removed,
                diff=diff_text,
            )
        )

    if req.mode in {"visual", "both"}:
        _visual_compare(ctx, req, path_a, path_b, password_a, password_b, overlap, comparisons)

    average = sum(similarities) / len(similarities) if similarities else None
    identical = (
        len(texts_a) == len(texts_b)
        and all(item.status == "identical" for item in comparisons)
        and all((item.visual_changed_ratio or 0.0) < 0.001 for item in comparisons)
    )
    return CompareOut(
        pages_a=len(texts_a),
        pages_b=len(texts_b),
        page_count_delta=len(texts_b) - len(texts_a),
        pages_missing_in_a=list(range(overlap + 1, len(texts_b) + 1)),
        pages_missing_in_b=list(range(overlap + 1, len(texts_a) + 1)),
        identical=identical,
        average_similarity=round(average, 6) if average is not None else None,
        pages=comparisons,
    )


def _texts(path: Path, password: str | None) -> list[str]:
    pdf = open_pdfplumber(path, password)
    try:
        return [(page.extract_text() or "") for page in pdf.pages]
    finally:
        pdf.close()


def _visual_compare(
    ctx: ToolContext,
    req: CompareIn,
    path_a: Path,
    path_b: Path,
    password_a: str | None,
    password_b: str | None,
    overlap: int,
    comparisons: list[PageComparison],
) -> None:
    with open_pdfium(path_a, password_a) as doc_a, open_pdfium(path_b, password_b) as doc_b:
        for index in range(overlap):
            page_a, page_b = doc_a[index], doc_b[index]
            width_pt, height_pt = page_a.get_size()
            check_pixel_limit(ctx, width_pt, height_pt, req.dpi)
            bitmap_a = page_a.render(scale=req.dpi / 72.0)
            bitmap_b = page_b.render(scale=req.dpi / 72.0)
            try:
                image_a = bitmap_a.to_pil().convert("RGB")
                image_b = bitmap_b.to_pil().convert("RGB")
            finally:
                bitmap_a.close()
                bitmap_b.close()
                page_a.close()
                page_b.close()
            width = min(image_a.width, image_b.width)
            height = min(image_a.height, image_b.height)
            if (image_a.width, image_a.height) != (width, height):
                image_a = image_a.resize((width, height))
            if (image_b.width, image_b.height) != (width, height):
                image_b = image_b.resize((width, height))
            difference = ImageChops.difference(image_a, image_b).convert("L")
            histogram = difference.histogram()
            changed = sum(
                count for value, count in enumerate(histogram) if value > 12
            ) / max(1, width * height)
            bbox = difference.getbbox()
            artifact = None
            if req.include_diff_images:
                buffer = io.BytesIO()
                amplified = difference.point(lambda value: min(255, value * 3))
                amplified.save(buffer, format="PNG")
                artifact = ctx.emit(
                    buffer.getvalue(),
                    filename=f"diff-page-{index + 1:03d}.png",
                    mime="image/png",
                )
            comparisons[index].visual_changed_ratio = round(changed, 6)
            comparisons[index].visual_bbox = list(bbox) if bbox else None
            comparisons[index].diff_artifact = artifact
