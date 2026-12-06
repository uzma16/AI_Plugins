from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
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
)


class InspectIn(Input):
    file: FileRef


class InspectOut(Input):
    width: int
    height: int
    mode: str
    format: str
    has_alpha: bool
    is_animated: bool
    frames: int
    dpi: tuple[float, float] | None


@tool(
    name="image.inspect",
    summary="Report image dimensions, mode, format, alpha, animation frames and DPI.",
    inputs=InspectIn,
    outputs=InspectOut,
    engines=("pillow",),
    tags=("image", "inspect"),
)
def inspect_image(ctx: ToolContext, req: InspectIn) -> InspectOut:
    image, fmt = open_image_ref(ctx, req.file)
    raw_dpi = image.info.get("dpi")
    dpi: tuple[float, float] | None = None
    if isinstance(raw_dpi, (tuple, list)) and len(raw_dpi) >= 2:
        dpi = (float(raw_dpi[0]), float(raw_dpi[1]))
    return InspectOut(
        width=image.width,
        height=image.height,
        mode=image.mode,
        format=fmt,
        has_alpha=image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info,
        is_animated=bool(getattr(image, "is_animated", False)),
        frames=int(getattr(image, "n_frames", 1)),
        dpi=dpi,
    )


class ResizeIn(Input):
    file: FileRef
    width: int | None = Field(default=None, ge=1, le=20_000)
    height: int | None = Field(default=None, ge=1, le=20_000)
    percent: float | None = Field(default=None, gt=0, le=1000)
    fit: Literal["stretch", "contain", "cover"] = "stretch"
    background: str = "#00000000"
    resampling: Literal["lanczos", "bicubic", "bilinear", "nearest"] = "lanczos"
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class ResizeOut(Input):
    width: int
    height: int
    upscaled: bool
    artifact: ArtifactRef


@tool(
    name="image.resize",
    summary="Resize by pixels or percent with stretch, contain or cover fitting.",
    inputs=ResizeIn,
    outputs=ResizeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "resize"),
)
def resize_image(ctx: ToolContext, req: ResizeIn) -> ResizeOut:
    image, fmt = open_image_ref(ctx, req.file)
    if req.percent is not None and (req.width is not None or req.height is not None):
        raise ToolError(
            ErrorCode.INVALID_INPUT, "use either `percent` or `width`/`height`, not both"
        )
    background = color_of(req.background)
    if req.percent is not None:
        target = (
            max(1, round(image.width * req.percent / 100)),
            max(1, round(image.height * req.percent / 100)),
        )
        result = image.resize(target, ops.resample(req.resampling))
    elif req.width is not None and req.height is not None:
        target = (req.width, req.height)
        result = (
            ops.fit(image, target, req.fit, background)
            if req.fit != "stretch"
            else image.resize(target, ops.resample(req.resampling))
        )
    elif req.width is not None:
        target = (req.width, max(1, round(image.height * req.width / image.width)))
        result = image.resize(target, ops.resample(req.resampling))
    elif req.height is not None:
        target = (max(1, round(image.width * req.height / image.height)), req.height)
        result = image.resize(target, ops.resample(req.resampling))
    else:
        raise ToolError(ErrorCode.INVALID_INPUT, "provide `percent` or `width`/`height`")
    guard_size(ctx, *target)
    upscaled = target[0] > image.width or target[1] > image.height
    if upscaled:
        ctx.warn("UPSCALED", "Target is larger than the source; detail is interpolated.")
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, f"resized-{target[0]}x{target[1]}", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return ResizeOut(width=target[0], height=target[1], upscaled=upscaled, artifact=artifact)


class CropIn(Input):
    file: FileRef
    box: tuple[int, int, int, int] | None = None
    percent_box: tuple[float, float, float, float] | None = None
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class CropOut(Input):
    box: tuple[int, int, int, int]
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.crop",
    summary="Crop to a pixel box or a fractional box (left, top, right, bottom).",
    inputs=CropIn,
    outputs=CropOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "crop"),
)
def crop_image(ctx: ToolContext, req: CropIn) -> CropOut:
    image, fmt = open_image_ref(ctx, req.file)
    if (req.box is None) == (req.percent_box is None):
        raise ToolError(ErrorCode.INVALID_INPUT, "provide exactly one of `box` or `percent_box`")
    if req.percent_box is not None:
        left, top, right, bottom = req.percent_box
        if not (0.0 <= left < right <= 1.0 and 0.0 <= top < bottom <= 1.0):
            raise ToolError(
                ErrorCode.INVALID_INPUT, "percent_box values must satisfy 0 <= edge < 1"
            )
        box = (
            round(left * image.width),
            round(top * image.height),
            round(right * image.width),
            round(bottom * image.height),
        )
    else:
        box = req.box  # type: ignore[assignment]
    left, top, right, bottom = box
    if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"box {box} is outside the {image.width}x{image.height} image",
        )
    cropped = image.crop(box)
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        cropped,
        name=out_name(req.file, f"crop-{right - left}x{bottom - top}", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return CropOut(box=box, width=cropped.width, height=cropped.height, artifact=artifact)


class TrimIn(Input):
    file: FileRef
    background: str | None = None
    tolerance: int = Field(default=10, ge=0, le=255)
    padding: int = Field(default=0, ge=0, le=1000)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class TrimOut(Input):
    box: tuple[int, int, int, int]
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.trim",
    summary="Auto-trim uniform or transparent borders with a color tolerance.",
    inputs=TrimIn,
    outputs=TrimOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "crop", "trim"),
)
def trim_image(ctx: ToolContext, req: TrimIn) -> TrimOut:
    image, fmt = open_image_ref(ctx, req.file)
    pixels = np.asarray(image.convert("RGBA")).astype(np.int16)
    reference = (
        np.array(color_of(req.background)[:3], dtype=np.int16)
        if req.background is not None
        else pixels[0, 0, :3]
    )
    difference = np.abs(pixels[..., :3] - reference).max(axis=2)
    content = difference > req.tolerance
    if np.any(pixels[..., 3] == 0):
        content &= pixels[..., 3] > 0
    rows = np.flatnonzero(content.any(axis=1))
    columns = np.flatnonzero(content.any(axis=0))
    if rows.size == 0 or columns.size == 0:
        raise ToolError(ErrorCode.INVALID_INPUT, "image is uniformly background; nothing to keep")
    left = max(0, int(columns[0]) - req.padding)
    top = max(0, int(rows[0]) - req.padding)
    right = min(image.width, int(columns[-1]) + 1 + req.padding)
    bottom = min(image.height, int(rows[-1]) + 1 + req.padding)
    box = (left, top, right, bottom)
    trimmed = image.crop(box)
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        trimmed,
        name=out_name(req.file, "trimmed", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return TrimOut(
        box=box, width=trimmed.width, height=trimmed.height, artifact=artifact
    )


class RotateIn(Input):
    file: FileRef
    angle: float = Field(default=0.0, ge=-360, le=360)
    expand: bool = True
    flip: Literal["none", "horizontal", "vertical", "both"] = "none"
    background: str = "#00000000"
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class RotateOut(Input):
    width: int
    height: int
    angle: float
    flip: str
    artifact: ArtifactRef


@tool(
    name="image.rotate",
    summary="Rotate counter-clockwise by any angle and/or flip horizontally or vertically.",
    inputs=RotateIn,
    outputs=RotateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "rotate", "flip"),
)
def rotate_image(ctx: ToolContext, req: RotateIn) -> RotateOut:
    image, fmt = open_image_ref(ctx, req.file)
    if req.angle == 0 and req.flip == "none":
        raise ToolError(ErrorCode.INVALID_INPUT, "provide a non-zero angle or a flip")
    background = color_of(req.background)
    has_alpha = image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info
    work = image.convert("RGBA") if has_alpha else image.convert("RGB")
    flips = {
        "horizontal": Image.Transpose.FLIP_LEFT_RIGHT,
        "vertical": Image.Transpose.FLIP_TOP_BOTTOM,
        "both": Image.Transpose.ROTATE_180,
    }
    if req.flip != "none":
        work = work.transpose(flips[req.flip])
    if req.angle != 0:
        work = work.rotate(
            req.angle,
            resample=Image.Resampling.BICUBIC,
            expand=req.expand,
            fillcolor=background if has_alpha else background[:3],
        )
    guard_size(ctx, work.width, work.height)
    ext = extension_for(fmt)
    if ext == "jpg" and work.mode == "RGBA":
        work = flatten_alpha(work, background[:3])
    artifact = emit_image(
        ctx,
        work,
        name=out_name(req.file, "rotated", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return RotateOut(
        width=work.width, height=work.height, angle=req.angle, flip=req.flip, artifact=artifact
    )


class OptimizeIn(Input):
    file: FileRef
    target: Literal["png", "jpg", "webp", "tiff", "bmp"] | None = None
    quality: int = Field(default=85, ge=1, le=100)
    max_dimension: int | None = Field(default=None, ge=1, le=20_000)
    progressive: bool = True
    output_filename: str | None = None


class OptimizeOut(Input):
    width: int
    height: int
    target_format: str
    original_size: int
    output_size: int
    saved_bytes: int
    saved_ratio: float
    metadata_stripped: bool
    artifact: ArtifactRef


@tool(
    name="image.optimize",
    summary="Re-encode an image to shrink it, optionally capping size and dropping metadata.",
    inputs=OptimizeIn,
    outputs=OptimizeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow",),
    tags=("image", "optimize", "compress"),
)
def optimize_image(ctx: ToolContext, req: OptimizeIn) -> OptimizeOut:
    image, fmt = open_image_ref(ctx, req.file)
    path: Path = ctx.materialize(req.file)
    original_size = path.stat().st_size
    try:
        had_metadata = bool(image.getexif())
    except Exception:
        had_metadata = False
    if req.max_dimension is not None and max(image.size) > req.max_dimension:
        ratio = req.max_dimension / max(image.size)
        target = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
        image = image.resize(target, Image.Resampling.LANCZOS)
    guard_size(ctx, image.width, image.height)
    ext = req.target or extension_for(fmt)
    artifact = emit_image(
        ctx,
        image,
        name=out_name(req.file, "optimized", ext, req.output_filename),
        target=ext,
        quality=req.quality,
        progressive=req.progressive,
    )
    saved = original_size - artifact.size
    if had_metadata and saved >= 0:
        ctx.warn("METADATA_STRIPPED", "EXIF/metadata was dropped during re-encoding.")
    return OptimizeOut(
        width=image.width,
        height=image.height,
        target_format=ext,
        original_size=original_size,
        output_size=artifact.size,
        saved_bytes=saved,
        saved_ratio=round(saved / original_size, 4) if original_size else 0.0,
        metadata_stripped=had_metadata,
        artifact=artifact,
    )


__all__ = [
    "CropIn",
    "CropOut",
    "InspectIn",
    "InspectOut",
    "OptimizeIn",
    "OptimizeOut",
    "ResizeIn",
    "ResizeOut",
    "RotateIn",
    "RotateOut",
    "TrimIn",
    "TrimOut",
    "crop_image",
    "inspect_image",
    "optimize_image",
    "resize_image",
    "rotate_image",
    "trim_image",
]
