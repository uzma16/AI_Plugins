from __future__ import annotations

import json
import math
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
from ai_platform.media import flatten_alpha
from PIL import Image
from pydantic import Field

from ._shared import ops
from ._shared.schemas import (
    Input,
    color_of,
    emit_image,
    extension_for,
    guard_size,
    open_image_ref,
    out_name,
    synthetic_name,
)

_CANVAS_PRESETS: dict[str, tuple[int, int]] = {
    "hd": (1280, 720),
    "fhd": (1920, 1080),
    "4k": (3840, 2160),
    "square": (1080, 1080),
    "story": (1080, 1920),
    "og": (1200, 630),
}

_SOCIAL_PRESETS: dict[str, tuple[int, int]] = {
    "og": (1200, 630),
    "x": (1600, 900),
    "instagram_square": (1080, 1080),
    "instagram_story": (1080, 1920),
    "linkedin": (1200, 627),
    "youtube_thumb": (1280, 720),
    "pinterest": (1000, 1500),
}


class CanvasIn(Input):
    preset: Literal["hd", "fhd", "4k", "square", "story", "og"] | None = None
    width: int | None = Field(default=None, ge=1, le=20_000)
    height: int | None = Field(default=None, ge=1, le=20_000)
    color: str = "#ffffffff"
    transparent: bool = False
    gradient: Literal["none", "linear", "radial"] = "none"
    gradient_from: str = "#ffffffff"
    gradient_to: str = "#000000ff"
    angle: float = Field(default=0.0, ge=-360, le=360)
    output_filename: str | None = None


class CanvasOut(Input):
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.canvas",
    summary="Create a solid or gradient canvas from a preset or explicit dimensions.",
    inputs=CanvasIn,
    outputs=CanvasOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "design", "canvas"),
)
def create_canvas(ctx: ToolContext, req: CanvasIn) -> CanvasOut:
    if req.preset is not None and (req.width is not None or req.height is not None):
        raise ToolError(ErrorCode.INVALID_INPUT, "use `preset` or `width`/`height`, not both")
    if req.preset is not None:
        width, height = _CANVAS_PRESETS[req.preset]
    elif req.width is not None and req.height is not None:
        width, height = req.width, req.height
    else:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `preset` or both `width` and `height`")
    guard_size(ctx, width, height)
    if req.transparent and req.gradient != "none":
        raise ToolError(
            ErrorCode.INVALID_INPUT, "transparent canvases do not support gradients"
        )
    if req.gradient == "none":
        mode = "RGBA" if req.transparent else "RGB"
        fill = (0, 0, 0, 0) if req.transparent else color_of(req.color)
        canvas = Image.new(mode, (width, height), fill)
    else:
        canvas = ops.gradient_image(
            (width, height),
            color_of(req.gradient_from),
            color_of(req.gradient_to),
            req.gradient,
            req.angle,
        )
    artifact = emit_image(
        ctx,
        canvas,
        name=synthetic_name("canvas", "png", req.output_filename),
        target="png",
    )
    return CanvasOut(width=width, height=height, artifact=artifact)


class CollageIn(Input):
    files: list[FileRef] = Field(min_length=2, max_length=36)
    columns: int | None = Field(default=None, ge=1, le=12)
    cell_width: int | None = Field(default=None, ge=1, le=5000)
    cell_height: int | None = Field(default=None, ge=1, le=5000)
    spacing: int = Field(default=0, ge=0, le=100)
    background: str = "#ffffffff"
    fit: Literal["contain", "cover"] = "contain"
    output_filename: str | None = None


class CollageOut(Input):
    columns: int
    rows: int
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.collage",
    summary="Arrange images into a grid collage with spacing, padding and fit modes.",
    inputs=CollageIn,
    outputs=CollageOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "design", "collage"),
)
def collage(ctx: ToolContext, req: CollageIn) -> CollageOut:
    images = [open_image_ref(ctx, ref)[0].convert("RGBA") for ref in req.files]
    columns = req.columns or math.ceil(math.sqrt(len(images)))
    rows = math.ceil(len(images) / columns)
    cell = (
        req.cell_width or max(image.width for image in images),
        req.cell_height or max(image.height for image in images),
    )
    width = columns * cell[0] + (columns - 1) * req.spacing
    height = rows * cell[1] + (rows - 1) * req.spacing
    guard_size(ctx, width, height)
    background = color_of(req.background)
    canvas = Image.new("RGBA", (width, height), background)
    for index, image in enumerate(images):
        row, column = divmod(index, columns)
        cell_image = ops.fit(image, cell, req.fit, background)
        position = (
            column * (cell[0] + req.spacing),
            row * (cell[1] + req.spacing),
        )
        canvas.alpha_composite(cell_image, position)
    artifact = emit_image(
        ctx,
        canvas,
        name=synthetic_name("collage", "png", req.output_filename),
        target="png",
    )
    return CollageOut(
        columns=columns, rows=rows, width=width, height=height, artifact=artifact
    )


class SpriteSheetIn(Input):
    files: list[FileRef] = Field(min_length=1, max_length=64)
    columns: int | None = Field(default=None, ge=1, le=16)
    padding: int = Field(default=0, ge=0, le=100)
    background: str = "#00000000"
    output_filename: str | None = None


class SpriteSheetOut(Input):
    columns: int
    rows: int
    width: int
    height: int
    sheet: ArtifactRef
    coordinates: ArtifactRef


@tool(
    name="image.sprite_sheet",
    summary="Pack images into a sprite sheet and emit a JSON coordinate map.",
    inputs=SpriteSheetIn,
    outputs=SpriteSheetOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "design", "sprite"),
)
def sprite_sheet(ctx: ToolContext, req: SpriteSheetIn) -> SpriteSheetOut:
    images = [open_image_ref(ctx, ref)[0].convert("RGBA") for ref in req.files]
    columns = req.columns or math.ceil(math.sqrt(len(images)))
    rows = math.ceil(len(images) / columns)
    cell = (max(image.width for image in images), max(image.height for image in images))
    width = columns * cell[0] + (columns - 1) * req.padding
    height = rows * cell[1] + (rows - 1) * req.padding
    guard_size(ctx, width, height)
    canvas = Image.new("RGBA", (width, height), color_of(req.background))
    entries: list[dict[str, object]] = []
    for index, image in enumerate(images):
        row, column = divmod(index, columns)
        x = column * (cell[0] + req.padding)
        y = row * (cell[1] + req.padding)
        canvas.alpha_composite(image, (x, y))
        entries.append(
            {
                "index": index,
                "filename": req.files[index].filename or f"image-{index}",
                "x": x,
                "y": y,
                "width": image.width,
                "height": image.height,
            }
        )
    sheet = emit_image(
        ctx,
        canvas,
        name=synthetic_name("sprite", "png", req.output_filename),
        target="png",
    )
    coordinates = ctx.emit_text(
        json.dumps({"width": width, "height": height, "frames": entries}, indent=2),
        filename=synthetic_name("sprite", "json", req.output_filename),
    )
    return SpriteSheetOut(
        columns=columns,
        rows=rows,
        width=width,
        height=height,
        sheet=sheet,
        coordinates=coordinates,
    )


class SocialIn(Input):
    file: FileRef
    preset: Literal[
        "og",
        "x",
        "instagram_square",
        "instagram_story",
        "linkedin",
        "youtube_thumb",
        "pinterest",
    ] | None = None
    width: int | None = Field(default=None, ge=1, le=20_000)
    height: int | None = Field(default=None, ge=1, le=20_000)
    fit: Literal["cover", "contain"] = "cover"
    background: str = "#ffffffff"
    target: Literal["jpg", "png", "webp"] = "jpg"
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class SocialOut(Input):
    width: int
    height: int
    preset: str | None
    artifact: ArtifactRef


@tool(
    name="image.social",
    summary="Crop/letterbox an image to social-media size presets (OG, X, IG, LinkedIn).",
    inputs=SocialIn,
    outputs=SocialOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "design", "social"),
)
def social_image(ctx: ToolContext, req: SocialIn) -> SocialOut:
    image, _fmt = open_image_ref(ctx, req.file)
    if req.preset is not None and (req.width is not None or req.height is not None):
        raise ToolError(ErrorCode.INVALID_INPUT, "use `preset` or `width`/`height`, not both")
    if req.preset is not None:
        width, height = _SOCIAL_PRESETS[req.preset]
    elif req.width is not None and req.height is not None:
        width, height = req.width, req.height
    else:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `preset` or both `width` and `height`")
    guard_size(ctx, width, height)
    background = color_of(req.background)
    result = ops.fit(image, (width, height), req.fit, background)
    if req.target == "jpg":
        result = flatten_alpha(result, background[:3])
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, req.preset or f"{width}x{height}", req.target, req.output_filename),
        target=req.target,
        quality=req.quality,
    )
    return SocialOut(width=width, height=height, preset=req.preset, artifact=artifact)


class Thumb(Input):
    size: int
    width: int
    height: int
    artifact: ArtifactRef


class ThumbnailIn(Input):
    file: FileRef
    sizes: list[int] = Field(min_length=1, max_length=8)
    target: Literal["png", "jpg", "webp", "tiff", "bmp"] | None = None
    quality: int = Field(default=88, ge=1, le=100)
    output_filename: str | None = None


class ThumbnailOut(Input):
    thumbs: list[Thumb]


@tool(
    name="image.thumbnail",
    summary="Generate multiple max-dimension thumbnails (e.g. web srcset widths).",
    inputs=ThumbnailIn,
    outputs=ThumbnailOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "design", "thumbnail"),
)
def thumbnails(ctx: ToolContext, req: ThumbnailIn) -> ThumbnailOut:
    image, fmt = open_image_ref(ctx, req.file)
    target = req.target or extension_for(fmt)
    results: list[Thumb] = []
    for size in req.sizes:
        if not 8 <= size <= 4096:
            raise ToolError(ErrorCode.INVALID_INPUT, f"thumbnail size {size} must be 8-4096")
        scale = min(1.0, size / max(image.size))
        new_size = (
            max(1, round(image.width * scale)),
            max(1, round(image.height * scale)),
        )
        resized = image.resize(new_size, Image.Resampling.LANCZOS)
        artifact = emit_image(
            ctx,
            resized,
            name=out_name(req.file, f"thumb-{size}", target),
            target=target,
            quality=req.quality,
        )
        results.append(
            Thumb(size=size, width=new_size[0], height=new_size[1], artifact=artifact)
        )
    return ThumbnailOut(thumbs=results)


class FaviconIn(Input):
    file: FileRef
    sizes: list[int] = Field(
        default_factory=lambda: [16, 24, 32, 48, 64, 128, 256], min_length=1, max_length=8
    )
    output_filename: str | None = None


class FaviconOut(Input):
    sizes: list[int]
    artifact: ArtifactRef


@tool(
    name="image.favicon",
    summary="Build a multi-size .ico favicon from a square-cropped source image.",
    inputs=FaviconIn,
    outputs=FaviconOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "design", "favicon"),
)
def favicon(ctx: ToolContext, req: FaviconIn) -> FaviconOut:
    image, _fmt = open_image_ref(ctx, req.file)
    for size in req.sizes:
        if not 16 <= size <= 256:
            raise ToolError(ErrorCode.INVALID_INPUT, f"favicon size {size} must be 16-256")
    side = max(req.sizes)
    square = ops.fit_cover(image, (side, side))
    output = ctx.temp_path(
        synthetic_name("favicon", "ico", req.output_filename)
    )
    square.save(output, format="ICO", sizes=[(size, size) for size in req.sizes])
    artifact = ctx.emit(output, filename=output.name, mime="image/x-icon")
    return FaviconOut(sizes=req.sizes, artifact=artifact)


__all__ = [
    "CanvasIn",
    "CanvasOut",
    "CollageIn",
    "CollageOut",
    "FaviconIn",
    "FaviconOut",
    "SocialIn",
    "SocialOut",
    "SpriteSheetIn",
    "SpriteSheetOut",
    "Thumb",
    "ThumbnailIn",
    "ThumbnailOut",
    "collage",
    "create_canvas",
    "favicon",
    "social_image",
    "sprite_sheet",
    "thumbnails",
]
