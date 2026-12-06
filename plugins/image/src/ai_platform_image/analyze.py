from __future__ import annotations

from typing import Literal, cast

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

from ._shared.hash import average_hash, difference_hash, hamming
from ._shared.schemas import Input, emit_image, open_image_ref, out_name

_QUANTIZE = {
    "median_cut": Image.Quantize.MEDIANCUT,
    "max_coverage": Image.Quantize.MAXCOVERAGE,
    "octree": Image.Quantize.FASTOCTREE,
}


class AnalyzeIn(Input):
    file: FileRef
    dominant_colors: int = Field(default=5, ge=1, le=32)


class AnalyzeOut(Input):
    width: int
    height: int
    mode: str
    format: str
    has_alpha: bool
    is_animated: bool
    frames: int
    average_color: str
    dominant_colors: list[str]
    brightness: float
    contrast: float
    sharpness: float
    entropy: float
    transparent_ratio: float


def _hex(red: float, green: float, blue: float) -> str:
    return f"#{round(red):02x}{round(green):02x}{round(blue):02x}"


@tool(
    name="image.analyze",
    summary="Measure average/dominant color, brightness, contrast, sharpness and entropy.",
    inputs=AnalyzeIn,
    outputs=AnalyzeOut,
    engines=("pillow", "numpy"),
    tags=("image", "analysis", "stats"),
)
def analyze_image(ctx: ToolContext, req: AnalyzeIn) -> AnalyzeOut:
    image, fmt = open_image_ref(ctx, req.file)
    rgba = np.asarray(image.convert("RGBA")).astype(np.float64)
    rgb = rgba[..., :3]
    alpha = rgba[..., 3]
    visible = alpha > 0
    sample = rgb[visible] if visible.any() else rgb.reshape(-1, 3)
    average = sample.mean(axis=0)
    luma = 0.299 * sample[:, 0] + 0.587 * sample[:, 1] + 0.114 * sample[:, 2]
    gray = np.asarray(image.convert("L"), dtype=np.float64)
    laplacian = (
        -4 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    )
    sharpness = float(laplacian.var()) if laplacian.size else 0.0
    flattened = flatten_alpha(image)
    quantized = flattened.quantize(colors=req.dominant_colors)
    palette = quantized.getpalette() or []
    entries = sorted(quantized.getcolors(maxcolors=req.dominant_colors) or [], reverse=True)
    colors: list[str] = []
    for _count, index in entries:
        offset = cast(int, index) * 3
        if offset + 2 < len(palette):
            colors.append(_hex(palette[offset], palette[offset + 1], palette[offset + 2]))
    return AnalyzeOut(
        width=image.width,
        height=image.height,
        mode=image.mode,
        format=fmt,
        has_alpha=image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info,
        is_animated=bool(getattr(image, "is_animated", False)),
        frames=int(getattr(image, "n_frames", 1)),
        average_color=_hex(*average),
        dominant_colors=colors,
        brightness=round(float(luma.mean()), 2),
        contrast=round(float(luma.std()), 2),
        sharpness=round(sharpness, 2),
        entropy=round(float(image.convert("L").entropy()), 4),
        transparent_ratio=round(float((alpha == 0).mean()), 4),
    )


class PaletteIn(Input):
    file: FileRef
    colors: int = Field(default=8, ge=2, le=64)
    method: Literal["median_cut", "max_coverage", "octree"] = "median_cut"
    swatch: bool = True
    swatch_size: int = Field(default=64, ge=8, le=256)
    output_filename: str | None = None


class PaletteOut(Input):
    colors: list[str]
    artifact: ArtifactRef | None


@tool(
    name="image.palette",
    summary="Extract a color palette and optionally render a swatch strip.",
    inputs=PaletteIn,
    outputs=PaletteOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "analysis", "color"),
)
def image_palette(ctx: ToolContext, req: PaletteIn) -> PaletteOut:
    image, _fmt = open_image_ref(ctx, req.file)
    quantized = flatten_alpha(image).quantize(
        colors=req.colors, method=_QUANTIZE[req.method]
    )
    palette = quantized.getpalette() or []
    colors: list[bytes] = []
    for index in range(len(palette) // 3):
        offset = index * 3
        colors.append(
            bytes((palette[offset], palette[offset + 1], palette[offset + 2]))
        )
    seen: list[str] = []
    for color in colors:
        value = _hex(*color)
        if value not in seen:
            seen.append(value)
    artifact = None
    if req.swatch and seen:
        size = req.swatch_size
        strip = Image.new("RGB", (size * len(seen), size), (255, 255, 255))
        for index, value in enumerate(seen):
            strip.paste(Image.new("RGB", (size, size), value), (index * size, 0))
        artifact = emit_image(
            ctx,
            strip,
            name=out_name(req.file, "palette", "png", req.output_filename),
            target="png",
        )
    return PaletteOut(colors=seen, artifact=artifact)


class CompareIn(Input):
    a: FileRef
    b: FileRef
    threshold: int = Field(default=0, ge=0, le=255)
    heatmap: bool = True
    output_filename: str | None = None


class CompareOut(Input):
    width: int
    height: int
    rmse: float
    mae: float
    max_difference: int
    psnr: float | None
    differing_ratio: float
    hash_distance: int
    heatmap: ArtifactRef | None


@tool(
    name="image.compare",
    summary="Compare two same-size images with RMSE/PSNR metrics and an optional heatmap.",
    inputs=CompareIn,
    outputs=CompareOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "compare", "diff"),
)
def compare_images(ctx: ToolContext, req: CompareIn) -> CompareOut:
    left, _fmt = open_image_ref(ctx, req.a)
    right, _fmt = open_image_ref(ctx, req.b)
    if left.size != right.size:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"images differ in size: {left.size} vs {right.size}",
        )
    left_rgb = np.asarray(left.convert("RGB"), dtype=np.float64)
    right_rgb = np.asarray(right.convert("RGB"), dtype=np.float64)
    difference = left_rgb - right_rgb
    absolute = np.abs(difference)
    squared_error = float((difference**2).mean())
    rmse = float(np.sqrt(squared_error))
    mae = float(absolute.mean())
    maximum = int(absolute.max()) if absolute.size else 0
    psnr = round(20 * float(np.log10(255.0 / rmse)), 4) if rmse > 0 else None
    changed = np.any(absolute > req.threshold, axis=2)
    artifact = None
    if req.heatmap:
        heat = np.clip(absolute.max(axis=2) * 4, 0, 255).astype(np.uint8)
        artifact = emit_image(
            ctx,
            Image.fromarray(heat, "L"),
            name=out_name(req.a, "diff-heatmap", "png", req.output_filename),
            target="png",
        )
    return CompareOut(
        width=left.width,
        height=left.height,
        rmse=round(rmse, 4),
        mae=round(mae, 4),
        max_difference=maximum,
        psnr=psnr,
        differing_ratio=round(float(changed.mean()), 6),
        hash_distance=hamming(difference_hash(left), difference_hash(right)),
        heatmap=artifact,
    )


HashAlgorithm = Literal["average", "difference"]


def _default_algorithms() -> list[HashAlgorithm]:
    return ["average", "difference"]


class HashIn(Input):
    file: FileRef
    algorithms: list[HashAlgorithm] = Field(
        default_factory=_default_algorithms, min_length=1
    )
    size: int = Field(default=8, ge=4, le=16)


class HashOut(Input):
    hashes: dict[str, str]


@tool(
    name="image.hash",
    summary="Compute perceptual average/difference hashes for duplicate detection.",
    inputs=HashIn,
    outputs=HashOut,
    engines=("pillow", "numpy"),
    tags=("image", "hash", "dedupe"),
)
def hash_image(ctx: ToolContext, req: HashIn) -> HashOut:
    image, _fmt = open_image_ref(ctx, req.file)
    hashes: dict[str, str] = {}
    for algorithm in dict.fromkeys(req.algorithms):
        hashes[algorithm] = (
            average_hash(image, req.size)
            if algorithm == "average"
            else difference_hash(image, req.size)
        )
    return HashOut(hashes=hashes)


__all__ = [
    "AnalyzeIn",
    "AnalyzeOut",
    "CompareIn",
    "CompareOut",
    "HashIn",
    "HashOut",
    "PaletteIn",
    "PaletteOut",
    "analyze_image",
    "compare_images",
    "hash_image",
    "image_palette",
]
