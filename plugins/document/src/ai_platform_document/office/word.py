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
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from pydantic import Field

from .._shared.schemas import Input, slug_of, stem_of

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_ALIGNMENTS = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}


def _open(ctx: ToolContext, file: FileRef) -> Any:
    path = ctx.materialize(file)
    try:
        return Document(str(path))
    except Exception as exc:
        raise ToolError(
            ErrorCode.CORRUPT_INPUT, f"cannot open DOCX: {exc}"
        ) from exc


def _save(ctx: ToolContext, document: Any, filename: str) -> ArtifactRef:
    output = ctx.temp_path(filename)
    if output.suffix.lower() != ".docx":
        output = output.with_suffix(".docx")
    document.save(str(output))
    return ctx.emit(output, filename=output.name, mime=DOCX_MIME)


class WordHeading(Input):
    text: str
    level: int = Field(default=1, ge=1, le=9)


class WordTable(Input):
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


class WordCreateIn(Input):
    title: str | None = None
    headings: list[WordHeading] = Field(default_factory=list)
    paragraphs: list[str] = Field(default_factory=list)
    table: WordTable | None = None
    output_filename: str | None = None


class WordCreateOut(Input):
    paragraph_count: int
    table_count: int
    artifact: ArtifactRef


@tool(
    name="document.word.create",
    summary="Create a DOCX from a title, headings, paragraphs and one table.",
    inputs=WordCreateIn,
    outputs=WordCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("docx",),
    tags=("word", "create"),
)
def create_word(ctx: ToolContext, req: WordCreateIn) -> WordCreateOut:
    document = Document()
    if req.title:
        document.add_heading(req.title, level=0)
    for heading in req.headings:
        document.add_heading(heading.text, level=heading.level)
    for paragraph in req.paragraphs:
        document.add_paragraph(paragraph)
    table_count = 0
    if req.table is not None:
        columns = len(req.table.headers) or max(
            (len(row) for row in req.table.rows), default=0
        )
        if columns:
            table = document.add_table(rows=1, cols=columns)
            table.style = "Table Grid"
            for index, header in enumerate(req.table.headers):
                table.rows[0].cells[index].text = header
            for row in req.table.rows:
                cells = table.add_row().cells
                for index, value in enumerate(row[:columns]):
                    cells[index].text = value
            table_count = 1
    filename = req.output_filename or f"{slug_of(req.title or '', 'document')}.docx"
    artifact = _save(ctx, document, filename)
    return WordCreateOut(
        paragraph_count=len(document.paragraphs),
        table_count=table_count,
        artifact=artifact,
    )


class WordParagraph(Input):
    index: int
    style: str
    text: str


class WordExtractTextIn(Input):
    file: FileRef
    include_tables: bool = True
    per_paragraph: bool = False
    as_file: bool = False
    output_filename: str | None = None


class WordExtractTextOut(Input):
    paragraph_count: int
    table_count: int
    char_count: int
    text: str
    paragraphs: list[WordParagraph] | None = None
    artifact: ArtifactRef | None = None


def _document_lines(document: Any, include_tables: bool) -> list[str]:
    lines = [paragraph.text for paragraph in document.paragraphs]
    if include_tables:
        for table in document.tables:
            for row in table.rows:
                lines.append("\t".join(cell.text for cell in row.cells))
    return lines


@tool(
    name="document.word.extract_text",
    summary="Extract paragraph and table text from a DOCX.",
    inputs=WordExtractTextIn,
    outputs=WordExtractTextOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("docx",),
    tags=("word", "text"),
)
def extract_word_text(ctx: ToolContext, req: WordExtractTextIn) -> WordExtractTextOut:
    document = _open(ctx, req.file)
    lines = _document_lines(document, req.include_tables)
    text = "\n".join(line for line in lines if line)
    paragraphs = [
        WordParagraph(index=index + 1, style=paragraph.style.name, text=paragraph.text)
        for index, paragraph in enumerate(document.paragraphs)
    ]
    artifact = None
    if req.as_file:
        artifact = ctx.emit_text(
            text,
            filename=req.output_filename
            or f"{stem_of(req.file, 'document')}.txt",
        )
    return WordExtractTextOut(
        paragraph_count=len(document.paragraphs),
        table_count=len(document.tables),
        char_count=len(text),
        text=text,
        paragraphs=paragraphs if req.per_paragraph else None,
        artifact=artifact,
    )


class Replacement(Input):
    find: str = Field(min_length=1)
    replace: str = ""
    match_case: bool = True


class WordEditIn(Input):
    file: FileRef
    replacements: list[Replacement] = Field(default_factory=list)
    append_paragraphs: list[str] = Field(default_factory=list)
    output_filename: str | None = None


class WordEditOut(Input):
    replacements_applied: int
    appended: int
    artifact: ArtifactRef


def _replace_in_paragraph(paragraph: Any, replacement: Replacement) -> int:
    count = 0
    for run in paragraph.runs:
        source = run.text
        if replacement.match_case:
            if replacement.find in source:
                count += source.count(replacement.find)
                run.text = source.replace(replacement.find, replacement.replace)
        else:
            lowered = source.lower()
            needle = replacement.find.lower()
            if needle in lowered:
                start = 0
                pieces: list[str] = []
                while True:
                    found = lowered.find(needle, start)
                    if found == -1:
                        pieces.append(source[start:])
                        break
                    pieces.append(source[start:found])
                    pieces.append(replacement.replace)
                    start = found + len(replacement.find)
                    count += 1
                run.text = "".join(pieces)
    return count


@tool(
    name="document.word.edit",
    summary="Find/replace across runs and paragraphs, and append paragraphs.",
    inputs=WordEditIn,
    outputs=WordEditOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("docx",),
    tags=("word", "edit"),
)
def edit_word(ctx: ToolContext, req: WordEditIn) -> WordEditOut:
    if not req.replacements and not req.append_paragraphs:
        raise ToolError(
            ErrorCode.INVALID_INPUT, "provide `replacements` or `append_paragraphs`"
        )
    document = _open(ctx, req.file)
    applied = 0
    targets: list[Any] = list(document.paragraphs)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                targets.extend(cell.paragraphs)
    for replacement in req.replacements:
        for paragraph in targets:
            applied += _replace_in_paragraph(paragraph, replacement)
    for text in req.append_paragraphs:
        document.add_paragraph(text)
    filename = req.output_filename or f"{stem_of(req.file, 'document')}-edited.docx"
    artifact = _save(ctx, document, filename)
    return WordEditOut(
        replacements_applied=applied,
        appended=len(req.append_paragraphs),
        artifact=artifact,
    )


class WordFormatIn(Input):
    file: FileRef
    apply_to: Literal["all", "body", "headings"] = "body"
    font_name: str | None = None
    font_size: float | None = Field(default=None, ge=4, le=96)
    bold: bool | None = None
    italic: bool | None = None
    alignment: Literal["left", "center", "right", "justify"] | None = None
    space_after_pt: float | None = Field(default=None, ge=0, le=200)
    output_filename: str | None = None


class WordFormatOut(Input):
    paragraphs_styled: int
    artifact: ArtifactRef


@tool(
    name="document.word.format",
    summary="Apply font, size, weight and alignment to paragraph runs.",
    inputs=WordFormatIn,
    outputs=WordFormatOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("docx",),
    tags=("word", "format"),
)
def format_word(ctx: ToolContext, req: WordFormatIn) -> WordFormatOut:
    document = _open(ctx, req.file)
    styled = 0
    for paragraph in document.paragraphs:
        is_heading = paragraph.style.name.lower().startswith("heading")
        if req.apply_to == "body" and is_heading:
            continue
        if req.apply_to == "headings" and not is_heading:
            continue
        if req.alignment is not None:
            paragraph.alignment = _ALIGNMENTS[req.alignment]
        if req.space_after_pt is not None:
            paragraph.paragraph_format.space_after = Pt(req.space_after_pt)
        for run in paragraph.runs:
            if req.font_name is not None:
                run.font.name = req.font_name
            if req.font_size is not None:
                run.font.size = Pt(req.font_size)
            if req.bold is not None:
                run.font.bold = req.bold
            if req.italic is not None:
                run.font.italic = req.italic
        styled += 1
    filename = req.output_filename or f"{stem_of(req.file, 'document')}-styled.docx"
    artifact = _save(ctx, document, filename)
    return WordFormatOut(paragraphs_styled=styled, artifact=artifact)


class SectionChange(Input):
    section: str
    similarity: float


class WordCompareIn(Input):
    a: FileRef
    b: FileRef
    include_tables: bool = False
    max_diff_lines: int = Field(default=200, ge=10, le=2000)


class WordCompareOut(Input):
    paragraphs_a: int
    paragraphs_b: int
    identical: bool
    similarity: float
    added_lines: int
    removed_lines: int
    sections_a: int
    sections_b: int
    missing_in_a: list[str]
    missing_in_b: list[str]
    changed_sections: list[SectionChange]
    diff: str | None = None


def _sections(document: Any) -> dict[str, tuple[str, list[str]]]:
    sections: dict[str, tuple[str, list[str]]] = {}
    current: str | None = None
    for paragraph in document.paragraphs:
        style = paragraph.style.name.lower()
        text = paragraph.text.strip()
        if style.startswith("heading") or style == "title":
            if not text:
                continue
            current = text
            sections.setdefault(text.lower(), (text, []))
        elif current is not None and text:
            sections[current.lower()][1].append(text)
    return sections


@tool(
    name="document.word.compare",
    summary="Compare two DOCX files by paragraph text and heading sections.",
    inputs=WordCompareIn,
    outputs=WordCompareOut,
    engines=("docx",),
    tags=("word", "compare"),
)
def compare_word(ctx: ToolContext, req: WordCompareIn) -> WordCompareOut:
    document_a = _open(ctx, req.a)
    document_b = _open(ctx, req.b)
    lines_a = _document_lines(document_a, req.include_tables)
    lines_b = _document_lines(document_b, req.include_tables)
    sections_a = _sections(document_a)
    sections_b = _sections(document_b)
    missing_in_a = [
        name for key, (name, _) in sections_b.items() if key not in sections_a
    ]
    missing_in_b = [
        name for key, (name, _) in sections_a.items() if key not in sections_b
    ]
    changed_sections: list[SectionChange] = []
    for key, (name, body) in sections_a.items():
        if key not in sections_b:
            continue
        similarity = difflib.SequenceMatcher(
            None, body, sections_b[key][1]
        ).ratio()
        if similarity < 1.0:
            changed_sections.append(
                SectionChange(section=name, similarity=round(similarity, 6))
            )
    matcher = difflib.SequenceMatcher(None, lines_a, lines_b)
    ratio = matcher.ratio()
    diff_lines = list(
        difflib.unified_diff(
            lines_a, lines_b, fromfile="a", tofile="b", lineterm="", n=2
        )
    )
    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(
        1 for line in diff_lines if line.startswith("-") and not line.startswith("---")
    )
    diff_text = None
    if ratio < 1.0:
        diff_text = "\n".join(diff_lines[: req.max_diff_lines])
        if len(diff_lines) > req.max_diff_lines:
            diff_text += f"\n... {len(diff_lines) - req.max_diff_lines} more lines"
    return WordCompareOut(
        paragraphs_a=len(lines_a),
        paragraphs_b=len(lines_b),
        identical=ratio == 1.0,
        similarity=round(ratio, 6),
        added_lines=added,
        removed_lines=removed,
        sections_a=len(sections_a),
        sections_b=len(sections_b),
        missing_in_a=missing_in_a,
        missing_in_b=missing_in_b,
        changed_sections=changed_sections,
        diff=diff_text,
    )


__all__ = [
    "SectionChange",
    "WordCompareIn",
    "WordCompareOut",
    "WordCreateIn",
    "WordCreateOut",
    "WordEditIn",
    "WordEditOut",
    "WordExtractTextIn",
    "WordExtractTextOut",
    "WordFormatIn",
    "WordFormatOut",
    "compare_word",
    "create_word",
    "edit_word",
    "extract_word_text",
    "format_word",
]
