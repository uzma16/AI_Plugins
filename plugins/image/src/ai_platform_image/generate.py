from __future__ import annotations

import shutil
import subprocess
from typing import Annotated, Literal
from xml.sax.saxutils import escape, quoteattr

import barcode
import numpy as np
import qrcode
from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from barcode.writer import ImageWriter
from PIL import Image
from pydantic import Field

from ._shared import ops
from ._shared.schemas import (
    Input,
    color_of,
    emit_image,
    guard_size,
    open_image_ref,
    out_name,
    synthetic_name,
)

_ERROR_CORRECTION = {
    "L": qrcode.constants.ERROR_CORRECT_L,
    "M": qrcode.constants.ERROR_CORRECT_M,
    "Q": qrcode.constants.ERROR_CORRECT_Q,
    "H": qrcode.constants.ERROR_CORRECT_H,
}


class GenerateIn(Input):
    kind: Literal[
        "solid",
        "linear_gradient",
        "radial_gradient",
        "checkerboard",
        "stripes",
        "dots",
        "noise",
        "plasma",
    ]
    width: int = Field(ge=1, le=20_000)
    height: int = Field(ge=1, le=20_000)
    colors: list[str] = Field(
        default_factory=lambda: ["#ffffffff", "#000000ff"], min_length=1, max_length=4
    )
    seed: int = Field(default=0, ge=0, le=2**32 - 1)
    cell: int = Field(default=32, ge=1, le=2048)
    angle: float = Field(default=0.0, ge=-360, le=360)
    output_filename: str | None = None


class GenerateOut(Input):
    kind: str
    width: int
    height: int
    artifact: ArtifactRef


def _color(colors: list[str], index: int) -> tuple[int, int, int, int]:
    return color_of(colors[min(index, len(colors) - 1)])


@tool(
    name="image.generate",
    summary="Generate deterministic patterns and gradients (seeded, no model needed).",
    inputs=GenerateIn,
    outputs=GenerateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "numpy"),
    tags=("image", "generate", "pattern"),
)
def generate_image(ctx: ToolContext, req: GenerateIn) -> GenerateOut:
    guard_size(ctx, req.width, req.height)
    first = _color(req.colors, 0)
    second = _color(req.colors, 1)
    if req.kind == "solid":
        result = Image.new("RGBA", (req.width, req.height), first)
    elif req.kind in {"linear_gradient", "radial_gradient"}:
        kind = "linear" if req.kind == "linear_gradient" else "radial"
        result = ops.gradient_image(
            (req.width, req.height), first, second, kind, req.angle
        )
    else:
        ys, xs = np.mgrid[0 : req.height, 0 : req.width].astype(np.float64)
        if req.kind == "checkerboard":
            parity = ((xs // req.cell).astype(int) + (ys // req.cell).astype(int)) % 2
            mask = parity.astype(bool)
        elif req.kind == "stripes":
            radians = np.deg2rad(req.angle)
            projection = xs * np.cos(radians) + ys * np.sin(radians)
            mask = (np.floor(projection / req.cell).astype(int) % 2).astype(bool)
        elif req.kind == "dots":
            offset_x = xs % req.cell - req.cell / 2
            offset_y = ys % req.cell - req.cell / 2
            mask = np.sqrt(offset_x**2 + offset_y**2) <= req.cell * 0.25
        elif req.kind == "noise":
            rng = np.random.default_rng(req.seed)
            grey = rng.integers(0, 256, (req.height, req.width), dtype=np.uint8)
            result = Image.fromarray(grey, "L").convert("RGBA")
            return _emit_generated(ctx, req, result)
        else:
            rng = np.random.default_rng(req.seed)
            phases = rng.uniform(0, 2 * np.pi, 3)
            field = (
                np.sin(xs / req.cell + phases[0])
                + np.sin(ys / (req.cell * 1.3) + phases[1])
                + np.sin((xs + ys) / (req.cell * 1.7) + phases[2])
            )
            normalized = (field - field.min()) / (field.max() - field.min() or 1)
            mask = normalized > 0.5
        pixels = np.zeros((req.height, req.width, 4), dtype=np.uint8)
        pixels[mask] = first
        pixels[~mask] = second
        return _emit_generated(ctx, req, Image.fromarray(pixels, "RGBA"))
    return _emit_generated(ctx, req, result)


def _emit_generated(
    ctx: ToolContext, req: GenerateIn, image: Image.Image
) -> GenerateOut:
    artifact = emit_image(
        ctx,
        image,
        name=synthetic_name(f"generated-{req.kind}", "png", req.output_filename),
        target="png",
    )
    return GenerateOut(
        kind=req.kind, width=req.width, height=req.height, artifact=artifact
    )


def _qr_color(value: tuple[int, int, int, int]) -> str:
    return f"#{value[0]:02x}{value[1]:02x}{value[2]:02x}"


class QrIn(Input):
    content: str = Field(min_length=1, max_length=2953)
    box_size: int = Field(default=10, ge=1, le=50)
    border: int = Field(default=4, ge=0, le=16)
    error_correction: Literal["L", "M", "Q", "H"] = "M"
    fill: str = "#000000ff"
    back: str = "#ffffffff"
    output_filename: str | None = None


class QrOut(Input):
    size: int | None
    artifact: ArtifactRef


@tool(
    name="image.qr",
    summary="Generate a QR code PNG with selectable error correction and colors.",
    inputs=QrIn,
    outputs=QrOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "qrcode"),
    tags=("image", "generate", "qr"),
)
def qr_code(ctx: ToolContext, req: QrIn) -> QrOut:
    code = qrcode.QRCode(
        error_correction=_ERROR_CORRECTION[req.error_correction],
        box_size=req.box_size,
        border=req.border,
    )
    try:
        code.add_data(req.content)
        code.make(fit=True)
        rendered = code.make_image(
            fill_color=_qr_color(color_of(req.fill)),
            back_color=_qr_color(color_of(req.back)),
        )
    except Exception as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"cannot encode QR content: {exc}") from exc
    image = rendered.get_image() if hasattr(rendered, "get_image") else rendered
    artifact = emit_image(
        ctx,
        image,
        name=synthetic_name("qr", "png", req.output_filename),
        target="png",
    )
    return QrOut(size=image.width, artifact=artifact)


class QrCode(Input):
    type: str
    data: str
    rect: tuple[int, int, int, int] | None = None


class QrDecodeIn(Input):
    file: FileRef


class QrDecodeOut(Input):
    codes: list[QrCode]


@tool(
    name="image.qr_decode",
    summary="Decode QR/barcodes in an image using pyzbar (optional engine).",
    inputs=QrDecodeIn,
    outputs=QrDecodeOut,
    engines=("pillow",),
    tags=("image", "analysis", "qr"),
)
def qr_decode(ctx: ToolContext, req: QrDecodeIn) -> QrDecodeOut:
    try:
        from pyzbar.pyzbar import decode
    except Exception as exc:  # missing package or native zbar library
        raise ToolError(
            ErrorCode.ENGINE_MISSING,
            "pyzbar/zbar is not available",
            hint="pip install 'ai-platform-plugin-image[qr-read]' and install zbar.",
        ) from exc
    image, _fmt = open_image_ref(ctx, req.file)
    results: list[QrCode] = []
    for item in decode(image):
        rect = None
        raw_rect = getattr(item, "rect", None)
        if raw_rect is not None:
            rect = (
                int(raw_rect.left),
                int(raw_rect.top),
                int(raw_rect.width),
                int(raw_rect.height),
            )
        results.append(
            QrCode(
                type=str(item.type),
                data=item.data.decode("utf-8", "replace"),
                rect=rect,
            )
        )
    if not results:
        ctx.warn("NO_CODES_FOUND", "No QR or barcode was detected in the image.")
    return QrDecodeOut(codes=results)


class BarcodeIn(Input):
    data: str = Field(min_length=1)
    format: Literal["code128", "code39", "ean13", "ean8", "upca", "itf"] = "code128"
    module_width: float = Field(default=0.2, gt=0, le=5)
    module_height: float = Field(default=15.0, gt=0, le=100)
    font_size: int = Field(default=10, ge=1, le=72)
    text_distance: float = Field(default=5.0, ge=0, le=50)
    quiet_zone: float = Field(default=6.5, ge=0, le=50)
    write_text: bool = True
    output_filename: str | None = None


class BarcodeOut(Input):
    format: str
    artifact: ArtifactRef


@tool(
    name="image.barcode",
    summary="Generate a 1D barcode PNG (Code128/39, EAN-13/8, UPC-A, ITF).",
    inputs=BarcodeIn,
    outputs=BarcodeOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pillow", "barcode"),
    tags=("image", "generate", "barcode"),
)
def barcode_image(ctx: ToolContext, req: BarcodeIn) -> BarcodeOut:
    try:
        barcode_class = barcode.get_barcode_class(req.format)
        code = barcode_class(req.data, writer=ImageWriter())
        output = ctx.temp_path(synthetic_name("barcode", "png", req.output_filename))
        produced = code.save(
            str(output.with_suffix("")),
            options={
                "module_width": req.module_width,
                "module_height": req.module_height,
                "font_size": req.font_size,
                "text_distance": req.text_distance,
                "quiet_zone": req.quiet_zone,
                "write_text": req.write_text,
                "background": "#ffffff",
                "foreground": "#000000",
                "dpi": 300,
            },
        )
    except Exception as exc:
        raise ToolError(
            ErrorCode.INVALID_INPUT, f"cannot encode {req.format} barcode: {exc}"
        ) from exc
    path = output.with_suffix(".png")
    if produced:
        candidate = output.with_suffix("").parent / str(produced)
        if candidate.exists():
            path = candidate
    if not path.exists():
        raise ToolError(ErrorCode.ENGINE_FAILED, "barcode writer produced no PNG")
    artifact = ctx.emit(path, filename=output.name, mime="image/png")
    return BarcodeOut(format=req.format, artifact=artifact)


class SvgRect(Input):
    kind: Literal["rect"]
    x: float
    y: float
    width: float
    height: float
    fill: str | None = "#000000"
    stroke: str | None = None
    stroke_width: float = 1
    rx: float = 0
    ry: float = 0
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgCircle(Input):
    kind: Literal["circle"]
    cx: float
    cy: float
    r: float
    fill: str | None = "#000000"
    stroke: str | None = None
    stroke_width: float = 1
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgEllipse(Input):
    kind: Literal["ellipse"]
    cx: float
    cy: float
    rx: float
    ry: float
    fill: str | None = "#000000"
    stroke: str | None = None
    stroke_width: float = 1
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgLine(Input):
    kind: Literal["line"]
    x1: float
    y1: float
    x2: float
    y2: float
    stroke: str = "#000000"
    stroke_width: float = 2
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgPolygon(Input):
    kind: Literal["polygon"]
    points: list[tuple[float, float]] = Field(min_length=3)
    fill: str | None = "#000000"
    stroke: str | None = None
    stroke_width: float = 1
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgText(Input):
    kind: Literal["text"]
    x: float
    y: float
    text: str = Field(min_length=1)
    size: float = Field(default=24, gt=0)
    font_family: str = "sans-serif"
    fill: str = "#000000"
    anchor: Literal["start", "middle", "end"] = "start"
    opacity: float = Field(default=1.0, ge=0, le=1)


class SvgPath(Input):
    kind: Literal["path"]
    d: str = Field(min_length=1)
    fill: str | None = "#000000"
    stroke: str | None = None
    stroke_width: float = 1
    opacity: float = Field(default=1.0, ge=0, le=1)


SvgNode = SvgRect | SvgCircle | SvgEllipse | SvgLine | SvgPolygon | SvgText | SvgPath
SvgElement = Annotated[SvgNode, Field(discriminator="kind")]


class SvgCreateIn(Input):
    width: int = Field(ge=1, le=20_000)
    height: int = Field(ge=1, le=20_000)
    background: str | None = None
    elements: list[SvgElement] = Field(min_length=1)
    output_filename: str | None = None


class SvgCreateOut(Input):
    width: int
    height: int
    element_count: int
    artifact: ArtifactRef


def _num(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _attrs(pairs: list[tuple[str, object | None]]) -> str:
    parts: list[str] = []
    for key, value in pairs:
        if value is None:
            continue
        text = _num(value) if isinstance(value, (int, float)) else str(value)
        parts.append(f" {key}={quoteattr(text)}")
    return "".join(parts)


def _element_svg(element: SvgNode) -> str:
    if isinstance(element, SvgRect):
        return "<rect" + _attrs(
            [
                ("x", element.x),
                ("y", element.y),
                ("width", element.width),
                ("height", element.height),
                ("rx", element.rx or None),
                ("ry", element.ry or None),
                ("fill", element.fill),
                ("stroke", element.stroke),
                ("stroke-width", element.stroke_width if element.stroke else None),
                ("opacity", element.opacity),
            ]
        ) + "/>"
    if isinstance(element, SvgCircle):
        return "<circle" + _attrs(
            [
                ("cx", element.cx),
                ("cy", element.cy),
                ("r", element.r),
                ("fill", element.fill),
                ("stroke", element.stroke),
                ("stroke-width", element.stroke_width if element.stroke else None),
                ("opacity", element.opacity),
            ]
        ) + "/>"
    if isinstance(element, SvgEllipse):
        return "<ellipse" + _attrs(
            [
                ("cx", element.cx),
                ("cy", element.cy),
                ("rx", element.rx),
                ("ry", element.ry),
                ("fill", element.fill),
                ("stroke", element.stroke),
                ("stroke-width", element.stroke_width if element.stroke else None),
                ("opacity", element.opacity),
            ]
        ) + "/>"
    if isinstance(element, SvgLine):
        return "<line" + _attrs(
            [
                ("x1", element.x1),
                ("y1", element.y1),
                ("x2", element.x2),
                ("y2", element.y2),
                ("stroke", element.stroke),
                ("stroke-width", element.stroke_width),
                ("opacity", element.opacity),
            ]
        ) + "/>"
    if isinstance(element, SvgPolygon):
        points = " ".join(f"{_num(x)},{_num(y)}" for x, y in element.points)
        return "<polygon" + _attrs(
            [
                ("points", points),
                ("fill", element.fill),
                ("stroke", element.stroke),
                ("stroke-width", element.stroke_width if element.stroke else None),
                ("opacity", element.opacity),
            ]
        ) + "/>"
    if isinstance(element, SvgText):
        return "<text" + _attrs(
            [
                ("x", element.x),
                ("y", element.y),
                ("font-size", element.size),
                ("font-family", element.font_family),
                ("text-anchor", element.anchor),
                ("fill", element.fill),
                ("opacity", element.opacity),
            ]
        ) + f">{escape(element.text)}</text>"
    if not isinstance(element, SvgPath):
        raise ToolError(ErrorCode.INVALID_INPUT, "unsupported SVG element")
    return "<path" + _attrs(
        [
            ("d", element.d),
            ("fill", element.fill),
            ("stroke", element.stroke),
            ("stroke-width", element.stroke_width if element.stroke else None),
            ("opacity", element.opacity),
        ]
    ) + "/>"


@tool(
    name="image.svg.create",
    summary="Author an SVG from rectangles, circles, ellipses, lines, polygons, text and paths.",
    inputs=SvgCreateIn,
    outputs=SvgCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    tags=("image", "generate", "svg"),
)
def svg_create(ctx: ToolContext, req: SvgCreateIn) -> SvgCreateOut:
    guard_size(ctx, req.width, req.height)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{req.width}" '
        f'height="{req.height}" viewBox="0 0 {req.width} {req.height}">',
    ]
    if req.background is not None:
        parts.append(
            "<rect" + _attrs(
                [
                    ("x", 0),
                    ("y", 0),
                    ("width", req.width),
                    ("height", req.height),
                    ("fill", req.background),
                ]
            ) + "/>"
        )
    parts.extend(_element_svg(element) for element in req.elements)
    parts.append("</svg>")
    artifact = ctx.emit(
        "\n".join(parts),
        filename=synthetic_name("drawing", "svg", req.output_filename),
        mime="image/svg+xml",
    )
    return SvgCreateOut(
        width=req.width,
        height=req.height,
        element_count=len(req.elements),
        artifact=artifact,
    )


class SvgRenderIn(Input):
    file: FileRef
    width: int | None = Field(default=None, ge=1, le=20_000)
    height: int | None = Field(default=None, ge=1, le=20_000)
    output_filename: str | None = None


class SvgRenderOut(Input):
    width: int
    height: int
    artifact: ArtifactRef


@tool(
    name="image.svg.render",
    summary="Rasterize an SVG to PNG with the resvg binary (optional engine).",
    inputs=SvgRenderIn,
    outputs=SvgRenderOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("resvg", "pillow"),
    tags=("image", "svg", "render"),
)
def svg_render(ctx: ToolContext, req: SvgRenderIn) -> SvgRenderOut:
    name = (req.file.filename or "").lower()
    if not name.endswith(".svg") and (req.file.mime or "").lower() != "image/svg+xml":
        raise ToolError(ErrorCode.UNSUPPORTED_FORMAT, "input must be an SVG file")
    binary = shutil.which("resvg")
    if binary is None:
        raise ToolError(
            ErrorCode.ENGINE_MISSING,
            "resvg is not available",
            hint="Install resvg and add it to PATH.",
        )
    source = ctx.materialize(req.file)
    output = ctx.temp_path(out_name(req.file, "render", "png", req.output_filename))
    argv = [binary, str(source), str(output)]
    if req.width is not None:
        argv.extend(["--width", str(req.width)])
    if req.height is not None:
        argv.extend(["--height", str(req.height)])
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=False, errors="replace"
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolError(ErrorCode.TIMEOUT, "resvg timed out") from exc
    except subprocess.SubprocessError as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"resvg failed: {exc}") from exc
    if proc.returncode != 0 or not output.exists():
        raise ToolError(
            ErrorCode.ENGINE_FAILED,
            "resvg did not produce a PNG",
            details={"returncode": proc.returncode, "output": (proc.stdout + proc.stderr)[:2000]},
        )
    with Image.open(output) as probe:
        width, height = probe.size
    guard_size(ctx, width, height)
    artifact = ctx.emit(output, filename=output.name, mime="image/png")
    return SvgRenderOut(width=width, height=height, artifact=artifact)


__all__ = [
    "BarcodeIn",
    "BarcodeOut",
    "GenerateIn",
    "GenerateOut",
    "QrCode",
    "QrDecodeIn",
    "QrDecodeOut",
    "QrIn",
    "QrOut",
    "SvgCircle",
    "SvgCreateIn",
    "SvgCreateOut",
    "SvgEllipse",
    "SvgLine",
    "SvgPath",
    "SvgPolygon",
    "SvgRect",
    "SvgRenderIn",
    "SvgRenderOut",
    "SvgText",
    "barcode_image",
    "generate_image",
    "qr_code",
    "qr_decode",
    "svg_create",
    "svg_render",
]
