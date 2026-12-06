from __future__ import annotations

import difflib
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
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches
from pydantic import Field

from .._shared.page_ops import groups as resolve_groups
from .._shared.schemas import Input, slug_of, stem_of

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_LayoutKind = Literal["title", "title_content", "title_only", "blank"]
_LAYOUT_INDEX: dict[str, int] = {
    "title": 0,
    "title_content": 1,
    "title_only": 5,
    "blank": 6,
}


def _open(ctx: ToolContext, file: FileRef) -> Any:
    path = ctx.materialize(file)
    try:
        return Presentation(str(path))
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open PPTX: {exc}") from exc


def _save(ctx: ToolContext, presentation: Any, filename: str) -> ArtifactRef:
    output = ctx.temp_path(filename)
    if output.suffix.lower() != ".pptx":
        output = output.with_suffix(".pptx")
    try:
        presentation.save(str(output))
    except Exception as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"cannot save PPTX: {exc}") from exc
    return ctx.emit(output, filename=output.name, mime=PPTX_MIME)


def _slide_text(slide: Any) -> list[str]:
    lines: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                if paragraph.text.strip():
                    lines.append(paragraph.text)
    return lines


class SlideSpec(Input):
    title: str = ""
    bullets: list[str] = Field(default_factory=list)
    layout: _LayoutKind = "title_content"


class PptxCreateIn(Input):
    title: str | None = None
    slides: list[SlideSpec] = Field(default_factory=list)
    output_filename: str | None = None


class PptxCreateOut(Input):
    slide_count: int
    artifact: ArtifactRef


@tool(
    name="document.pptx.create",
    summary="Create a PPTX with titled slides and bullet bodies.",
    inputs=PptxCreateIn,
    outputs=PptxCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pptx",),
    tags=("powerpoint", "create"),
)
def create_pptx(ctx: ToolContext, req: PptxCreateIn) -> PptxCreateOut:
    presentation = Presentation()
    frame_width = presentation.slide_width or Inches(13.333)
    frame_height = presentation.slide_height or Inches(7.5)
    if req.title:
        cover = presentation.slides.add_slide(presentation.slide_layouts[0])
        cover.shapes.title.text = req.title
        if len(cover.placeholders) > 1:
            cover.placeholders[1].text = "Created by ai-platform"
    for spec in req.slides:
        layout_index = min(_LAYOUT_INDEX[spec.layout], len(presentation.slide_layouts) - 1)
        slide = presentation.slides.add_slide(presentation.slide_layouts[layout_index])
        if slide.shapes.title is not None and spec.title:
            slide.shapes.title.text = spec.title
        if spec.bullets:
            if spec.layout in {"title", "title_content"} and len(slide.placeholders) > 1:
                slide.placeholders[1].text = "\n".join(spec.bullets)
            else:
                box = slide.shapes.add_textbox(
                    Inches(1), Inches(1), frame_width - Inches(2), frame_height - Inches(2)
                )
                frame = box.text_frame
                frame.word_wrap = True
                for index, bullet in enumerate(spec.bullets):
                    paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
                    paragraph.text = bullet
    filename = req.output_filename or f"{slug_of(req.title or '', 'slides')}.pptx"
    artifact = _save(ctx, presentation, filename)
    return PptxCreateOut(slide_count=len(presentation.slides), artifact=artifact)


class SlideText(Input):
    slide: int
    lines: list[str]
    text: str


class PptxExtractTextIn(Input):
    file: FileRef
    per_slide: bool = False
    as_file: bool = False
    output_filename: str | None = None


class PptxExtractTextOut(Input):
    slide_count: int
    char_count: int
    text: str
    slides: list[SlideText] | None = None
    artifact: ArtifactRef | None = None


@tool(
    name="document.pptx.extract_text",
    summary="Extract all text frames from a PPTX, per slide.",
    inputs=PptxExtractTextIn,
    outputs=PptxExtractTextOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pptx",),
    tags=("powerpoint", "text"),
)
def extract_pptx_text(ctx: ToolContext, req: PptxExtractTextIn) -> PptxExtractTextOut:
    presentation = _open(ctx, req.file)
    slides: list[SlideText] = []
    chunks: list[str] = []
    for number, slide in enumerate(presentation.slides, start=1):
        lines = _slide_text(slide)
        slides.append(SlideText(slide=number, lines=lines, text="\n".join(lines)))
        chunks.append("\n".join(lines))
    text = "\n\f\n".join(chunks)
    artifact = None
    if req.as_file:
        artifact = ctx.emit_text(
            text,
            filename=req.output_filename or f"{stem_of(req.file)}-slides.txt",
        )
    return PptxExtractTextOut(
        slide_count=len(presentation.slides),
        char_count=len(text),
        text=text,
        slides=slides if req.per_slide else None,
        artifact=artifact,
    )


class Replacement(Input):
    find: str = Field(min_length=1)
    replace: str = ""


class PptxEditIn(Input):
    file: FileRef
    replacements: list[Replacement] = Field(default_factory=list)
    append_slides: list[SlideSpec] = Field(default_factory=list)
    output_filename: str | None = None


class PptxEditOut(Input):
    replacements_applied: int
    slides_added: int
    slide_count: int
    artifact: ArtifactRef


@tool(
    name="document.pptx.edit",
    summary="Find/replace text across slides and append new slides.",
    inputs=PptxEditIn,
    outputs=PptxEditOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pptx",),
    tags=("powerpoint", "edit"),
)
def edit_pptx(ctx: ToolContext, req: PptxEditIn) -> PptxEditOut:
    if not req.replacements and not req.append_slides:
        raise ToolError(
            ErrorCode.INVALID_INPUT, "provide `replacements` or `append_slides`"
        )
    presentation = _open(ctx, req.file)
    applied = 0
    for slide in presentation.slides:
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for paragraph in shape.text_frame.paragraphs:
                for replacement in req.replacements:
                    if replacement.find in paragraph.text:
                        applied += paragraph.text.count(replacement.find)
                        paragraph.text = paragraph.text.replace(
                            replacement.find, replacement.replace
                        )
    for spec in req.append_slides:
        layout_index = min(_LAYOUT_INDEX[spec.layout], len(presentation.slide_layouts) - 1)
        slide = presentation.slides.add_slide(presentation.slide_layouts[layout_index])
        if slide.shapes.title is not None and spec.title:
            slide.shapes.title.text = spec.title
        if spec.bullets and len(slide.placeholders) > 1:
            slide.placeholders[1].text = "\n".join(spec.bullets)
    filename = req.output_filename or f"{stem_of(req.file)}-edited.pptx"
    artifact = _save(ctx, presentation, filename)
    return PptxEditOut(
        replacements_applied=applied,
        slides_added=len(req.append_slides),
        slide_count=len(presentation.slides),
        artifact=artifact,
    )


def _blank_layout(presentation: Any) -> Any:
    for layout in presentation.slide_layouts:
        if layout.name.lower() == "blank":
            return layout
    return presentation.slide_layouts[min(6, len(presentation.slide_layouts) - 1)]


def _copy_slide(ctx: ToolContext, destination: Any, source: Any) -> int:
    slide = destination.slides.add_slide(_blank_layout(destination))
    for index, shape in enumerate(source.shapes, start=1):
        if shape.left is None or shape.top is None:
            ctx.warn("SHAPE_SKIPPED", f"slide shape {index} has no position")
            continue
        try:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                image = shape.image
                path = ctx.temp_path(f"slide-image-{index}.{image.ext}")
                path.write_bytes(image.blob)
                slide.shapes.add_picture(
                    str(path), shape.left, shape.top, shape.width, shape.height
                )
            elif shape.has_table:
                rows = len(shape.table.rows)
                cols = len(shape.table.columns)
                frame = slide.shapes.add_table(
                    rows, cols, shape.left, shape.top, shape.width, shape.height
                )
                for row in range(rows):
                    for column in range(cols):
                        frame.table.cell(row, column).text = shape.table.cell(
                            row, column
                        ).text
            elif shape.has_text_frame:
                box = slide.shapes.add_textbox(
                    shape.left, shape.top, shape.width, shape.height
                )
                box.text_frame.word_wrap = True
                for paragraph_index, paragraph in enumerate(shape.text_frame.paragraphs):
                    target = (
                        box.text_frame.paragraphs[0]
                        if paragraph_index == 0
                        else box.text_frame.add_paragraph()
                    )
                    target.text = paragraph.text
                    target.level = paragraph.level
            else:
                ctx.warn(
                    "SHAPE_SKIPPED",
                    f"slide shape {index} ({shape.shape_type}) was not copied",
                )
        except Exception as exc:
            ctx.warn("SHAPE_SKIPPED", f"slide shape {index} skipped: {exc}")
    return len(destination.slides)


class PptxMergeIn(Input):
    files: list[FileRef] = Field(min_length=1)
    output_filename: str | None = None


class PptxMergeOut(Input):
    slide_count: int
    artifact: ArtifactRef


@tool(
    name="document.pptx.merge",
    summary="Merge presentations by copying slides (text, tables and pictures).",
    inputs=PptxMergeIn,
    outputs=PptxMergeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pptx",),
    tags=("powerpoint", "merge"),
)
def merge_pptx(ctx: ToolContext, req: PptxMergeIn) -> PptxMergeOut:
    destination = Presentation()
    for ref in req.files:
        source = _open(ctx, ref)
        for slide in source.slides:
            _copy_slide(ctx, destination, slide)
    filename = req.output_filename or "merged.pptx"
    artifact = _save(ctx, destination, filename)
    return PptxMergeOut(slide_count=len(destination.slides), artifact=artifact)


class PptxSplitIn(Input):
    file: FileRef
    groups: str = "1"
    output_prefix: str | None = None


class PptxPart(Input):
    artifact: ArtifactRef
    slide_count: int


class PptxSplitOut(Input):
    part_count: int
    parts: list[PptxPart]


@tool(
    name="document.pptx.split",
    summary="Split a deck into parts by slide ranges, e.g. '1-2,3-'.",
    inputs=PptxSplitIn,
    outputs=PptxSplitOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pptx",),
    tags=("powerpoint", "split"),
)
def split_pptx(ctx: ToolContext, req: PptxSplitIn) -> PptxSplitOut:
    source = _open(ctx, req.file)
    slides = list(source.slides)
    selections = resolve_groups(req.groups, len(slides))
    prefix = req.output_prefix or stem_of(req.file)
    parts: list[PptxPart] = []
    for number, indices in enumerate(selections, start=1):
        part = Presentation()
        for index in indices:
            _copy_slide(ctx, part, slides[index])
        artifact = _save(ctx, part, f"{prefix}-part-{number}.pptx")
        parts.append(PptxPart(artifact=artifact, slide_count=len(part.slides)))
    return PptxSplitOut(part_count=len(parts), parts=parts)


class PptxCompareIn(Input):
    a: FileRef
    b: FileRef
    max_diff_lines: int = Field(default=200, ge=10, le=2000)


class PptxCompareOut(Input):
    slides_a: int
    slides_b: int
    identical: bool
    similarity: float
    diff: str | None = None


@tool(
    name="document.pptx.compare",
    summary="Compare two decks by slide text.",
    inputs=PptxCompareIn,
    outputs=PptxCompareOut,
    engines=("pptx",),
    tags=("powerpoint", "compare"),
)
def compare_pptx(ctx: ToolContext, req: PptxCompareIn) -> PptxCompareOut:
    deck_a = _open(ctx, req.a)
    deck_b = _open(ctx, req.b)
    lines_a = [line for slide in deck_a.slides for line in _slide_text(slide)]
    lines_b = [line for slide in deck_b.slides for line in _slide_text(slide)]
    ratio = difflib.SequenceMatcher(None, lines_a, lines_b).ratio()
    diff_text = None
    if ratio < 1.0:
        diff_lines = list(
            difflib.unified_diff(lines_a, lines_b, fromfile="a", tofile="b", lineterm="", n=2)
        )
        diff_text = "\n".join(diff_lines[: req.max_diff_lines])
        if len(diff_lines) > req.max_diff_lines:
            diff_text += f"\n... {len(diff_lines) - req.max_diff_lines} more lines"
    return PptxCompareOut(
        slides_a=len(deck_a.slides),
        slides_b=len(deck_b.slides),
        identical=ratio == 1.0,
        similarity=round(ratio, 6),
        diff=diff_text,
    )


__all__ = [
    "PptxCompareIn",
    "PptxCompareOut",
    "PptxCreateIn",
    "PptxCreateOut",
    "PptxEditIn",
    "PptxEditOut",
    "PptxExtractTextIn",
    "PptxExtractTextOut",
    "PptxMergeIn",
    "PptxMergeOut",
    "PptxSplitIn",
    "PptxSplitOut",
    "compare_pptx",
    "create_pptx",
    "edit_pptx",
    "extract_pptx_text",
    "merge_pptx",
    "split_pptx",
]
