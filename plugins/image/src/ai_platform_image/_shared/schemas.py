from __future__ import annotations

from pathlib import Path

from ai_platform.core import ArtifactRef, ErrorCode, FileRef, ToolContext, ToolError
from ai_platform.media import image_mime, open_image, parse_color, save_image, target_format
from PIL import Image, ImageFont
from pydantic import BaseModel, ConfigDict


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


def stem_of(ref: FileRef, fallback: str = "image") -> str:
    name = Path(ref.filename or fallback).stem
    return name or fallback


def color_of(value: str) -> tuple[int, int, int, int]:
    try:
        return parse_color(value)
    except ValueError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid color: {value!r}") from exc


def guard_size(ctx: ToolContext, width: int, height: int) -> None:
    if width < 1 or height < 1:
        raise ToolError(ErrorCode.INVALID_INPUT, "width and height must be positive")
    if width * height > ctx.settings.max_pixels:
        raise ToolError(
            ErrorCode.LIMIT_EXCEEDED,
            f"image would have {width * height:,} pixels; limit is {ctx.settings.max_pixels:,}",
        )


def open_image_ref(ctx: ToolContext, ref: FileRef) -> tuple[Image.Image, str]:
    path = ctx.materialize(ref)
    try:
        image, fmt = open_image(path)
    except Exception as exc:
        raise ToolError(ErrorCode.CORRUPT_INPUT, f"cannot open image: {exc}") from exc
    if image.width * image.height > ctx.settings.max_pixels:
        raise ToolError(
            ErrorCode.LIMIT_EXCEEDED,
            f"image has {image.width * image.height:,} pixels; "
            f"limit is {ctx.settings.max_pixels:,}",
        )
    if getattr(image, "is_animated", False):
        ctx.warn("ANIMATION_FLATTENED", "Only the first frame of an animated image is processed.")
    return image, fmt


def extension_for(fmt: str) -> str:
    key = fmt.lower()
    if key in {"jpeg", "mpo"}:
        return "jpg"
    if key in {"png", "webp", "tiff", "bmp"}:
        return key
    return "png"


def out_name(
    ref: FileRef, suffix: str, ext: str, explicit: str | None = None
) -> str:
    if explicit:
        base = Path(explicit).stem or stem_of(ref)
    else:
        base = stem_of(ref)
        if suffix:
            base = f"{base}-{suffix}"
    return f"{base}.{ext}"


def synthetic_name(suffix: str, ext: str, explicit: str | None = None) -> str:
    base = Path(explicit).stem if explicit else suffix
    return f"{base}.{ext}"


def emit_image(
    ctx: ToolContext,
    image: Image.Image,
    *,
    name: str,
    target: str,
    quality: int = 90,
    progressive: bool = False,
) -> ArtifactRef:
    key = target_format(target)
    output = ctx.temp_path(name)
    if output.suffix.lower().lstrip(".") != key and not (
        key == "jpg" and output.suffix.lower() == ".jpeg"
    ):
        output = output.with_suffix(f".{key}")
    save_image(image, output, key, quality=quality, progressive=progressive)
    return ctx.emit(output, filename=output.name, mime=image_mime(key))


def font_of(
    ctx: ToolContext, ref: FileRef | None, size: int
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if ref is not None:
        path = ctx.materialize(ref)
        try:
            return ImageFont.truetype(str(path), size)
        except OSError as exc:
            raise ToolError(ErrorCode.INVALID_INPUT, f"cannot load font: {exc}") from exc
    ctx.warn("DEFAULT_FONT_USED", "No font supplied; using Pillow's built-in bitmap font.")
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - older Pillow
        return ImageFont.load_default()


__all__ = [
    "Input",
    "color_of",
    "emit_image",
    "extension_for",
    "font_of",
    "guard_size",
    "open_image_ref",
    "out_name",
    "stem_of",
    "synthetic_name",
]
