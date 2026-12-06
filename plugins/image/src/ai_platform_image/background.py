from __future__ import annotations

from ai_platform.core import (
    ArtifactRef,
    FileRef,
    SideEffect,
    ToolContext,
    tool,
)
from PIL import Image
from pydantic import Field

from ._shared import ops
from ._shared.schemas import (
    Input,
    color_of,
    emit_image,
    extension_for,
    open_image_ref,
    out_name,
)


class ChromaKeyIn(Input):
    file: FileRef
    color: str = "#00ff00"
    tolerance: int = Field(default=30, ge=0, le=255)
    feather: int = Field(default=0, ge=0, le=255)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class ChromaKeyOut(Input):
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.chroma_key",
    summary="Remove a color range to transparency with tolerance and soft edges.",
    inputs=ChromaKeyIn,
    outputs=ChromaKeyOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "background", "chroma"),
)
def chroma_key(ctx: ToolContext, req: ChromaKeyIn) -> ChromaKeyOut:
    image, _fmt = open_image_ref(ctx, req.file)
    result = ops.key_alpha(image, color_of(req.color), req.tolerance, req.feather)
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, "chroma", "png", req.output_filename),
        target="png",
        quality=req.quality,
    )
    return ChromaKeyOut(width=result.width, height=result.height, artifact=artifact)


class RemoveBackgroundIn(Input):
    file: FileRef
    tolerance: int = Field(default=30, ge=0, le=255)
    feather: int = Field(default=0, ge=0, le=255)
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class RemoveBackgroundOut(Input):
    changed: bool
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.remove_background",
    summary="Remove a connected, near-uniform background by flooding from the corners.",
    inputs=RemoveBackgroundIn,
    outputs=RemoveBackgroundOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "background", "cutout"),
)
def remove_background(ctx: ToolContext, req: RemoveBackgroundIn) -> RemoveBackgroundOut:
    image, _fmt = open_image_ref(ctx, req.file)
    result, changed = ops.flood_alpha(image, req.tolerance, req.feather)
    if not changed:
        ctx.warn(
            "NO_BACKGROUND_FOUND",
            "Corner flood removed nothing; the background may be busy or textured.",
        )
    ctx.warn(
        "FLOOD_BACKGROUND_ONLY",
        "This is a corner flood fill, not AI segmentation; it targets solid backdrops.",
    )
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, "cutout", "png", req.output_filename),
        target="png",
        quality=req.quality,
    )
    return RemoveBackgroundOut(
        changed=changed, width=result.width, height=result.height, artifact=artifact
    )


class ReplaceBackgroundIn(Input):
    file: FileRef
    key_color: str = "#00ff00"
    tolerance: int = Field(default=30, ge=0, le=255)
    feather: int = Field(default=0, ge=0, le=255)
    background_color: str = "#ffffff"
    background_file: FileRef | None = None
    quality: int = Field(default=90, ge=1, le=100)
    output_filename: str | None = None


class ReplaceBackgroundOut(Input):
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.replace_background",
    summary="Key out a color, then composite onto a solid color or another image.",
    inputs=ReplaceBackgroundIn,
    outputs=ReplaceBackgroundOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "background", "chroma"),
)
def replace_background(ctx: ToolContext, req: ReplaceBackgroundIn) -> ReplaceBackgroundOut:
    image, fmt = open_image_ref(ctx, req.file)
    keyed = ops.key_alpha(image, color_of(req.key_color), req.tolerance, req.feather)
    if req.background_file is not None:
        backdrop, _fmt = open_image_ref(ctx, req.background_file)
        plate = ops.fit_cover(backdrop, keyed.size)
    else:
        plate = Image.new("RGBA", keyed.size, color_of(req.background_color))
    result = Image.alpha_composite(plate, keyed)
    ext = extension_for(fmt)
    artifact = emit_image(
        ctx,
        result,
        name=out_name(req.file, "rebg", ext, req.output_filename),
        target=ext,
        quality=req.quality,
    )
    return ReplaceBackgroundOut(width=result.width, height=result.height, artifact=artifact)


__all__ = [
    "ChromaKeyIn",
    "ChromaKeyOut",
    "RemoveBackgroundIn",
    "RemoveBackgroundOut",
    "ReplaceBackgroundIn",
    "ReplaceBackgroundOut",
    "chroma_key",
    "remove_background",
    "replace_background",
]
