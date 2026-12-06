from __future__ import annotations

from typing import Annotated, Literal

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from pydantic import Field

from ._shared import ops
from ._shared.schemas import (
    Input,
    color_of,
    emit_image,
    extension_for,
    font_of,
    open_image_ref,
    out_name,
)


class AdjustIn(Input):
    file: FileRef
    brightness: float = Field(default=1.0, ge=0, le=3)
    contrast: float = Field(default=1.0, ge=0, le=3)
    saturation: float = Field(default=1.0, ge=0, le=3)
    sharpness: float = Field(default=1.0, ge=0, le=3)
    autocontrast: bool = False
    grayscale: bool = False
    invert: bool = False
    posterize_bits: int | None = Field(default=None, ge=1, le=8)
    solarize_threshold: int | None = Field(default=None, ge=0, le=255)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class AdjustOut(Input):
    applied: list[str]
    artifact: ArtifactRef


@tool(
    name="image.adjust",
    summary="Adjust brightness, contrast, saturation, sharpness, and tonal effects.",
    inputs=AdjustIn,
    outputs=AdjustOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "adjust", "color"),
)
def adjust_image(ctx: ToolContext, req: AdjustIn) -> AdjustOut:
    image, fmt = open_image_ref(ctx, req.file)
    has_alpha = image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info
    work = image.convert("RGBA") if has_alpha else image.convert("RGB")
    applied: list[str] = []

    def enhance(name: str, factor: float) -> None:
        nonlocal work
        if factor != 1.0:
            enhancer = getattr(ImageEnhance, name)(work)
            work = enhancer.enhance(factor)
            applied.append(f"{name.lower()}={factor}")

    enhance("Brightness", req.brightness)
    enhance("Contrast", req.contrast)
    enhance("Color", req.saturation)
    enhance("Sharpness", req.sharpness)
    if req.autocontrast:
        work = ImageOps.autocontrast(work)
        applied.append("autocontrast")
    if req.grayscale:
        work = work.convert("L")
        applied.append("grayscale")
    if req.invert:
        work = ImageOps.invert(work.convert("RGB"))
        applied.append("invert")
    if req.posterize_bits is not None:
        work = ImageOps.posterize(work.convert("RGB"), req.posterize_bits)
        applied.append(f"posterize={req.posterize_bits}")
    if req.solarize_threshold is not None:
        work = ImageOps.solarize(work.convert("RGB"), req.solarize_threshold)
        applied.append(f"solarize={req.solarize_threshold}")
    if not applied:
        raise ToolError(ErrorCode.INVALID_INPUT, "no adjustments were requested")
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        work,
        name=out_name(req.file, "adjusted", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return AdjustOut(applied=applied, artifact=artifact)


class FilterIn(Input):
    file: FileRef
    kind: Literal[
        "gaussian_blur",
        "box_blur",
        "median",
        "unsharp",
        "smooth",
        "sharpen",
        "edge_enhance",
        "emboss",
        "contour",
        "detail",
        "find_edges",
    ]
    radius: float = Field(default=2.0, ge=0, le=100)
    percent: int = Field(default=150, ge=0, le=500)
    threshold: int = Field(default=3, ge=0, le=255)
    size: int = Field(default=3, ge=1, le=99)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class FilterOut(Input):
    kind: str
    artifact: ArtifactRef


@tool(
    name="image.filter",
    summary="Apply blur, sharpen, median, emboss, contour or edge-enhancement filters.",
    inputs=FilterIn,
    outputs=FilterOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "filter"),
)
def filter_image(ctx: ToolContext, req: FilterIn) -> FilterOut:
    image, fmt = open_image_ref(ctx, req.file)
    work = image.convert("RGBA") if image.mode in {"RGBA", "LA"} else image.convert("RGB")
    fixed: dict[str, type[ImageFilter.Filter]] = {
        "smooth": ImageFilter.SMOOTH,
        "sharpen": ImageFilter.SHARPEN,
        "edge_enhance": ImageFilter.EDGE_ENHANCE,
        "emboss": ImageFilter.EMBOSS,
        "contour": ImageFilter.CONTOUR,
        "detail": ImageFilter.DETAIL,
        "find_edges": ImageFilter.FIND_EDGES,
    }
    if req.kind in fixed:
        work = work.filter(fixed[req.kind]())
    elif req.kind == "gaussian_blur":
        work = work.filter(ImageFilter.GaussianBlur(req.radius))
    elif req.kind == "box_blur":
        work = work.filter(ImageFilter.BoxBlur(req.radius))
    elif req.kind == "median":
        size = req.size if req.size % 2 == 1 else req.size + 1
        work = work.filter(ImageFilter.MedianFilter(size))
    else:
        work = work.filter(
            ImageFilter.UnsharpMask(radius=req.radius, percent=req.percent, threshold=req.threshold)
        )
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        work,
        name=out_name(req.file, f"filter-{req.kind}", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return FilterOut(kind=req.kind, artifact=artifact)


class CompositeIn(Input):
    base: FileRef
    overlay: FileRef
    position: Literal[
        "top-left",
        "top",
        "top-right",
        "left",
        "center",
        "right",
        "bottom-left",
        "bottom",
        "bottom-right",
    ] = "center"
    offset: tuple[int, int] = (0, 0)
    opacity: float = Field(default=1.0, ge=0, le=1)
    blend: Literal[
        "normal",
        "multiply",
        "screen",
        "overlay",
        "add",
        "subtract",
        "difference",
        "darker",
        "lighter",
    ] = "normal"
    resize_overlay: Literal["none", "contain"] = "none"
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class CompositeOut(Input):
    x: int
    y: int
    blend: str
    artifact: ArtifactRef


@tool(
    name="image.composite",
    summary="Overlay an image at an anchor position with opacity and blend modes.",
    inputs=CompositeIn,
    outputs=CompositeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "composite", "blend"),
)
def composite_image(ctx: ToolContext, req: CompositeIn) -> CompositeOut:
    base, fmt = open_image_ref(ctx, req.base)
    overlay, _fmt = open_image_ref(ctx, req.overlay)
    base_rgba = base.convert("RGBA")
    overlay_rgba = overlay.convert("RGBA")
    if req.resize_overlay == "contain":
        overlay_rgba = ops.fit_contain(overlay_rgba, base_rgba.size, (0, 0, 0, 0))
    if overlay_rgba.width > base_rgba.width or overlay_rgba.height > base_rgba.height:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"overlay {overlay_rgba.size} is larger than base {base_rgba.size}",
        )
    if req.opacity < 1.0:
        alpha = overlay_rgba.getchannel("A").point(lambda value: round(value * req.opacity))
        overlay_rgba.putalpha(alpha)
    x, y = ops.place(req.position, base_rgba.size, overlay_rgba.size)
    x = max(0, min(x + req.offset[0], base_rgba.width - overlay_rgba.width))
    y = max(0, min(y + req.offset[1], base_rgba.height - overlay_rgba.height))
    layer = Image.new("RGBA", base_rgba.size, (0, 0, 0, 0))
    layer.alpha_composite(overlay_rgba, (x, y))
    result = ops.blend_layers(base_rgba, layer, req.blend)
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.base, "composite", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return CompositeOut(x=x, y=y, blend=req.blend, artifact=artifact)


class TextShape(Input):
    kind: Literal["text"]
    text: str = Field(min_length=1)
    x: int
    y: int
    size: int = Field(default=24, ge=1, le=1000)
    color: str = "#000000ff"
    anchor: Literal["la", "ma", "ra", "lm", "mm", "rm", "ld", "md", "rd"] = "la"
    opacity: float = Field(default=1.0, ge=0, le=1)


class RectangleShape(Input):
    kind: Literal["rectangle"]
    box: tuple[int, int, int, int]
    fill: str | None = "#000000ff"
    outline: str | None = None
    width: int = Field(default=1, ge=0, le=100)
    radius: int = Field(default=0, ge=0)
    opacity: float = Field(default=1.0, ge=0, le=1)


class EllipseShape(Input):
    kind: Literal["ellipse"]
    box: tuple[int, int, int, int]
    fill: str | None = "#000000ff"
    outline: str | None = None
    width: int = Field(default=1, ge=0, le=100)
    opacity: float = Field(default=1.0, ge=0, le=1)


class LineShape(Input):
    kind: Literal["line"]
    start: tuple[int, int]
    end: tuple[int, int]
    color: str = "#000000ff"
    width: int = Field(default=1, ge=1, le=100)
    opacity: float = Field(default=1.0, ge=0, le=1)


class PolygonShape(Input):
    kind: Literal["polygon"]
    points: list[tuple[int, int]] = Field(min_length=3)
    fill: str | None = "#000000ff"
    outline: str | None = None
    width: int = Field(default=1, ge=0, le=100)
    opacity: float = Field(default=1.0, ge=0, le=1)


Shape = Annotated[
    TextShape | RectangleShape | EllipseShape | LineShape | PolygonShape,
    Field(discriminator="kind"),
]


class DrawIn(Input):
    file: FileRef
    shapes: list[Shape] = Field(min_length=1)
    font_file: FileRef | None = None
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class DrawOut(Input):
    shape_count: int
    artifact: ArtifactRef


def _paint(color: str, opacity: float) -> tuple[int, int, int, int]:
    red, green, blue, alpha = color_of(color)
    return red, green, blue, round(alpha * opacity)


@tool(
    name="image.draw",
    summary="Draw text, rectangles, ellipses, lines and polygons onto an image.",
    inputs=DrawIn,
    outputs=DrawOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "draw", "annotate"),
)
def draw_image(ctx: ToolContext, req: DrawIn) -> DrawOut:
    image, fmt = open_image_ref(ctx, req.file)
    base = image.convert("RGBA")
    for shape in req.shapes:
        layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        if isinstance(shape, TextShape):
            font = font_of(ctx, req.font_file, shape.size)
            draw.text(
                (shape.x, shape.y),
                shape.text,
                font=font,
                fill=_paint(shape.color, shape.opacity),
                anchor=shape.anchor,
            )
        elif isinstance(shape, RectangleShape):
            fill = _paint(shape.fill, shape.opacity) if shape.fill else None
            outline = _paint(shape.outline, shape.opacity) if shape.outline else None
            if shape.radius > 0:
                draw.rounded_rectangle(
                    shape.box, radius=shape.radius, fill=fill, outline=outline, width=shape.width
                )
            else:
                draw.rectangle(shape.box, fill=fill, outline=outline, width=shape.width)
        elif isinstance(shape, EllipseShape):
            fill = _paint(shape.fill, shape.opacity) if shape.fill else None
            outline = _paint(shape.outline, shape.opacity) if shape.outline else None
            draw.ellipse(shape.box, fill=fill, outline=outline, width=shape.width)
        elif isinstance(shape, LineShape):
            draw.line(
                [shape.start, shape.end],
                fill=_paint(shape.color, shape.opacity),
                width=shape.width,
            )
        else:
            fill = _paint(shape.fill, shape.opacity) if shape.fill else None
            outline = _paint(shape.outline, shape.opacity) if shape.outline else None
            draw.polygon(shape.points, fill=fill, outline=outline, width=shape.width)
        base = Image.alpha_composite(base, layer)
    ext = extension_for(fmt)
    if ext in {"jpg", "bmp"}:
        base = base.convert("RGB")
    artifact = emit_image(
        ctx,
        base,
        name=out_name(req.file, "drawn", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return DrawOut(shape_count=len(req.shapes), artifact=artifact)


class WatermarkIn(Input):
    file: FileRef
    text: str | None = None
    watermark_file: FileRef | None = None
    font_file: FileRef | None = None
    position: Literal[
        "top-left",
        "top",
        "top-right",
        "left",
        "center",
        "right",
        "bottom-left",
        "bottom",
        "bottom-right",
    ] = "bottom-right"
    opacity: float = Field(default=0.35, ge=0, le=1)
    margin: int = Field(default=16, ge=0)
    rotate: float = Field(default=0.0, ge=-180, le=180)
    scale: float = Field(default=1.0, gt=0, le=10)
    tile: bool = False
    tile_gap: int = Field(default=40, ge=0)
    font_size: int = Field(default=36, ge=1, le=1000)
    color: str = "#ffffffff"
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class WatermarkOut(Input):
    tiled: bool
    artifact: ArtifactRef


def _text_layer(
    text: str,
    size: int,
    color: tuple[int, int, int, int],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> Image.Image:
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox = probe.textbbox((0, 0), text, font=font)
    padding = max(2, size // 4)
    layer = Image.new(
        "RGBA",
        (
            int(bbox[2] - bbox[0]) + padding * 2,
            int(bbox[3] - bbox[1]) + padding * 2,
        ),
        (0, 0, 0, 0),
    )
    ImageDraw.Draw(layer).text(
        (padding - bbox[0], padding - bbox[1]), text, font=font, fill=color
    )
    return layer


@tool(
    name="image.watermark",
    summary="Stamp text or an image watermark, optionally tiled and rotated.",
    inputs=WatermarkIn,
    outputs=WatermarkOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "watermark"),
)
def watermark_image(ctx: ToolContext, req: WatermarkIn) -> WatermarkOut:
    image, fmt = open_image_ref(ctx, req.file)
    base = image.convert("RGBA")
    if req.text is not None and req.watermark_file is not None:
        raise ToolError(
            ErrorCode.INVALID_INPUT, "provide exactly one of `text` or `watermark_file`"
        )
    if req.text is not None:
        font = font_of(ctx, req.font_file, req.font_size)
        layer = _text_layer(req.text, req.font_size, color_of(req.color), font)
    elif req.watermark_file is not None:
        mark, _fmt = open_image_ref(ctx, req.watermark_file)
        layer = mark.convert("RGBA")
        if req.scale != 1.0:
            layer = layer.resize(
                (max(1, round(layer.width * req.scale)), max(1, round(layer.height * req.scale))),
                Image.Resampling.LANCZOS,
            )
    else:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `text` or `watermark_file`")
    if req.opacity < 1.0:
        alpha = layer.getchannel("A").point(lambda value: round(value * req.opacity))
        layer.putalpha(alpha)
    if req.rotate != 0:
        layer = layer.rotate(
            req.rotate,
            resample=Image.Resampling.BICUBIC,
            expand=True,
            fillcolor=(0, 0, 0, 0),
        )
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    if req.tile:
        step_x = layer.width + req.tile_gap
        step_y = layer.height + req.tile_gap
        for top in range(0, base.height, max(1, step_y)):
            for left in range(0, base.width, max(1, step_x)):
                overlay.alpha_composite(layer, (left, top))
    else:
        x, y = ops.place(req.position, base.size, layer.size, req.margin)
        overlay.alpha_composite(layer, (x, y))
    result = Image.alpha_composite(base, overlay)
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, "watermarked", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return WatermarkOut(tiled=req.tile, artifact=artifact)


class MaskIn(Input):
    file: FileRef
    shape: Literal["rounded", "circle"] = "rounded"
    radius: int = Field(default=24, ge=0, le=1000)
    feather: float = Field(default=0.0, ge=0, le=100)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class MaskOut(Input):
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.mask",
    summary="Apply a rounded-rectangle or circle alpha mask (PNG output).",
    inputs=MaskIn,
    outputs=MaskOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "mask", "design"),
)
def mask_image(ctx: ToolContext, req: MaskIn) -> MaskOut:
    image, _fmt = open_image_ref(ctx, req.file)
    rgba = image.convert("RGBA")
    mask = Image.new("L", rgba.size, 0)
    draw = ImageDraw.Draw(mask)
    if req.shape == "circle":
        draw.ellipse((0, 0, rgba.width - 1, rgba.height - 1), fill=255)
    else:
        limit = min(rgba.width, rgba.height) // 2
        draw.rounded_rectangle(
            (0, 0, rgba.width - 1, rgba.height - 1), radius=min(req.radius, limit), fill=255
        )
    if req.feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(req.feather))
    rgba.putalpha(ImageChops.multiply(rgba.getchannel("A"), mask))
    artifact = emit_image(
        ctx,
        rgba,
        name=out_name(req.file, "masked", "png", req.output_filename),
        target="png",
        quality=req.quality,
    )
    return MaskOut(width=rgba.width, height=rgba.height, artifact=artifact)


__all__ = [
    "AdjustIn",
    "AdjustOut",
    "CompositeIn",
    "CompositeOut",
    "DrawIn",
    "DrawOut",
    "EllipseShape",
    "FilterIn",
    "FilterOut",
    "LineShape",
    "MaskIn",
    "MaskOut",
    "PolygonShape",
    "RectangleShape",
    "TextShape",
    "WatermarkIn",
    "WatermarkOut",
    "adjust_image",
    "composite_image",
    "draw_image",
    "filter_image",
    "mask_image",
    "watermark_image",
]
