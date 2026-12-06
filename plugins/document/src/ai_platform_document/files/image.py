from __future__ import annotations

from typing import Literal

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from ai_platform.media import IMAGE_MIME, save_image
from PIL import ExifTags, Image
from pydantic import Field

from .._shared.schemas import Input, jsonable, stem_of

_TAG_BY_NAME = {name.lower(): tag for tag, name in ExifTags.TAGS.items()}


def _open(ctx: ToolContext, file: FileRef) -> tuple[Image.Image, str]:
    path = ctx.materialize(file)
    try:
        image = Image.open(path)
        image.load()
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open image: {exc}") from exc
    return image, (image.format or "PNG")


def _mime_for(fmt: str) -> str:
    return Image.MIME.get(fmt, IMAGE_MIME.get(fmt.lower(), "application/octet-stream"))


class ImageConvertIn(Input):
    file: FileRef
    target: Literal["png", "jpg", "webp", "tiff", "bmp"]
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class ImageConvertOut(Input):
    width: int
    height: int
    source_format: str
    target_format: str
    artifact: ArtifactRef


@tool(
    name="document.image.convert",
    summary="Convert an image between PNG, JPEG, WebP, TIFF and BMP.",
    inputs=ImageConvertIn,
    outputs=ImageConvertOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "convert"),
)
def convert_image(ctx: ToolContext, req: ImageConvertIn) -> ImageConvertOut:
    image, source_format = _open(ctx, req.file)
    output = ctx.temp_path(req.output_filename or f"{stem_of(req.file)}.{req.target}")
    if output.suffix.lower().lstrip(".") != req.target:
        output = output.with_suffix(f".{req.target}")
    save_image(image, output, req.target, quality=req.quality)
    artifact = ctx.emit(output, filename=output.name, mime=IMAGE_MIME[req.target])
    return ImageConvertOut(
        width=image.width,
        height=image.height,
        source_format=source_format,
        target_format=req.target,
        artifact=artifact,
    )


class ImageMetadataIn(Input):
    file: FileRef
    action: Literal["read", "set", "clear"] = "read"
    fields: dict[str, str] = Field(default_factory=dict)
    output_filename: str | None = None


class ImageMetadataOut(Input):
    format: str
    action: str
    exif: dict[str, str]
    artifact: ArtifactRef | None = None


def _read_exif(image: Image.Image) -> dict[str, str]:
    try:
        exif = image.getexif()
    except Exception:
        return {}
    result: dict[str, str] = {}
    for tag, value in exif.items():
        name = ExifTags.TAGS.get(tag, str(tag))
        result[str(name)] = str(jsonable(value))
    return result


@tool(
    name="document.image.metadata",
    summary="Read, set or clear EXIF metadata on JPEG/TIFF/WebP images.",
    inputs=ImageMetadataIn,
    outputs=ImageMetadataOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "metadata"),
)
def image_metadata(ctx: ToolContext, req: ImageMetadataIn) -> ImageMetadataOut:
    image, fmt = _open(ctx, req.file)
    if req.action == "read":
        return ImageMetadataOut(format=fmt, action="read", exif=_read_exif(image))

    extension = _extension(fmt)
    if req.action == "set":
        if not req.fields:
            raise ToolError(ErrorCode.INVALID_INPUT, "provide `fields` to set")
        exif = image.getexif()
        for name, value in req.fields.items():
            tag = _TAG_BY_NAME.get(name.lower())
            if tag is None and name.isdigit():
                tag = int(name)
            if tag is None:
                raise ToolError(
                    ErrorCode.INVALID_INPUT,
                    f"unknown EXIF tag '{name}'",
                    hint="Use standard EXIF tag names such as Artist or DateTime.",
                )
            exif[tag] = value
        output = ctx.temp_path(
            req.output_filename or f"{stem_of(req.file)}-meta.{extension}"
        )
        if output.suffix.lower().lstrip(".") != extension:
            output = output.with_suffix(f".{extension}")
        image.save(output, format=fmt, exif=exif.tobytes())
    else:
        output = ctx.temp_path(
            req.output_filename or f"{stem_of(req.file)}-clean.{extension}"
        )
        if output.suffix.lower().lstrip(".") != extension:
            output = output.with_suffix(f".{extension}")
        image.save(output, format=fmt)
    if fmt.upper() not in {"JPEG", "TIFF", "WEBP"}:
        ctx.warn(
            "EXIF_MAY_BE_IGNORED",
            f"{fmt} has limited EXIF support; metadata may not be persisted.",
        )
    with Image.open(output) as saved:
        saved_exif = _read_exif(saved)
    artifact = ctx.emit(output, filename=output.name, mime=_mime_for(fmt))
    return ImageMetadataOut(
        format=fmt, action=req.action, exif=saved_exif, artifact=artifact
    )


def _extension(fmt: str) -> str:
    return "jpg" if fmt.upper() == "JPEG" else fmt.lower()


class ImageOcrIn(Input):
    file: FileRef
    language: str = Field(default="eng", min_length=2)
    make_searchable: bool = True
    as_file: bool = True
    output_filename: str | None = None


class ImageOcrOut(Input):
    char_count: int
    text: str
    searchable_pdf: ArtifactRef | None = None
    text_artifact: ArtifactRef | None = None


@tool(
    name="document.image.ocr",
    summary="OCR a single image with Tesseract and optionally build a searchable PDF.",
    inputs=ImageOcrIn,
    outputs=ImageOcrOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("tesseract", "pytesseract", "pillow"),
    tags=("image", "ocr"),
)
def ocr_image(ctx: ToolContext, req: ImageOcrIn) -> ImageOcrOut:
    import pytesseract

    image, _fmt = _open(ctx, req.file)
    try:
        text = pytesseract.image_to_string(image, lang=req.language)
        pdf_bytes = (
            pytesseract.image_to_pdf_or_hocr(image, extension="pdf", lang=req.language)
            if req.make_searchable
            else None
        )
    except Exception as exc:
        raise ToolError(
            ErrorCode.ENGINE_FAILED,
            f"Tesseract OCR failed: {exc}",
            hint="Check that the requested language pack is installed.",
        ) from exc
    searchable = None
    if pdf_bytes is not None:
        searchable = ctx.emit(
            pdf_bytes,
            filename=req.output_filename or f"{stem_of(req.file)}-ocr.pdf",
            mime="application/pdf",
        )
    text_artifact = None
    if req.as_file:
        text_artifact = ctx.emit_text(
            text, filename=f"{stem_of(req.file)}-ocr.txt"
        )
    if not text.strip():
        ctx.warn("NO_TEXT", "OCR produced no text; check image quality and language.")
    return ImageOcrOut(
        char_count=len(text),
        text=text,
        searchable_pdf=searchable,
        text_artifact=text_artifact,
    )


__all__ = [
    "ImageConvertIn",
    "ImageConvertOut",
    "ImageMetadataIn",
    "ImageMetadataOut",
    "ImageOcrIn",
    "ImageOcrOut",
    "convert_image",
    "image_metadata",
    "ocr_image",
]
