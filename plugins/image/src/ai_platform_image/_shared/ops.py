from __future__ import annotations

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

RESAMPLING: dict[str, Image.Resampling] = {
    "lanczos": Image.Resampling.LANCZOS,
    "bicubic": Image.Resampling.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}

ANCHORS: dict[str, tuple[float, float]] = {
    "top-left": (0.0, 0.0),
    "top": (0.5, 0.0),
    "top-right": (1.0, 0.0),
    "left": (0.0, 0.5),
    "center": (0.5, 0.5),
    "right": (1.0, 0.5),
    "bottom-left": (0.0, 1.0),
    "bottom": (0.5, 1.0),
    "bottom-right": (1.0, 1.0),
}


def place(
    anchor: str,
    canvas: tuple[int, int],
    item: tuple[int, int],
    margin: int = 0,
) -> tuple[int, int]:
    fx, fy = ANCHORS.get(anchor, (0.5, 0.5))
    x = round(fx * (canvas[0] - item[0]))
    y = round(fy * (canvas[1] - item[1]))
    if margin:
        if fx == 0.0:
            x = margin
        elif fx == 1.0:
            x = canvas[0] - item[0] - margin
        if fy == 0.0:
            y = margin
        elif fy == 1.0:
            y = canvas[1] - item[1] - margin
    return x, y


def resample(name: str) -> Image.Resampling:
    return RESAMPLING.get(name, Image.Resampling.LANCZOS)


def fit_contain(
    image: Image.Image, size: tuple[int, int], background: tuple[int, int, int, int]
) -> Image.Image:
    canvas = Image.new("RGBA", size, background)
    copy = image.convert("RGBA").copy()
    copy.thumbnail(size, Image.Resampling.LANCZOS)
    x = (size[0] - copy.width) // 2
    y = (size[1] - copy.height) // 2
    canvas.alpha_composite(copy, (x, y))
    return canvas


def fit_cover(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    source = image.convert("RGBA")
    ratio = max(size[0] / source.width, size[1] / source.height)
    scaled = source.resize(
        (max(1, round(source.width * ratio)), max(1, round(source.height * ratio))),
        Image.Resampling.LANCZOS,
    )
    left = (scaled.width - size[0]) // 2
    top = (scaled.height - size[1]) // 2
    return scaled.crop((left, top, left + size[0], top + size[1]))


def fit(
    image: Image.Image,
    size: tuple[int, int],
    mode: str,
    background: tuple[int, int, int, int],
) -> Image.Image:
    if mode == "cover":
        return fit_cover(image, size)
    if mode == "stretch":
        return image.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
    return fit_contain(image, size, background)


def key_alpha(
    image: Image.Image, key: tuple[int, int, int, int], tolerance: int, feather: int
) -> Image.Image:
    rgba = image.convert("RGBA")
    pixels = np.asarray(rgba).astype(np.int32)
    key_rgb = np.array(key[:3], dtype=np.int32)
    distance = np.sqrt(((pixels[..., :3] - key_rgb) ** 2).sum(axis=2))
    if feather <= 0:
        alpha = np.where(distance <= tolerance, 0, 255)
    else:
        alpha = (np.clip((distance - tolerance) / float(feather), 0.0, 1.0) * 255).astype(
            np.int32
        )
    combined = np.minimum(pixels[..., 3], alpha).astype(np.uint8)
    result = pixels.astype(np.uint8)
    result[..., 3] = combined
    return Image.fromarray(result, "RGBA")


def flood_alpha(
    image: Image.Image, tolerance: int, feather: int
) -> tuple[Image.Image, bool]:
    """Make corner-connected background transparent via flood fill."""

    rgb = image.convert("RGB")
    width, height = rgb.size
    pixels = np.asarray(rgb)
    sentinel = np.array([255, 0, 255], dtype=np.uint8)
    for _ in range(32):
        if not np.any(np.all(pixels == sentinel, axis=2)):
            break
        sentinel = (sentinel.astype(np.int16) + 7 % 256).astype(np.uint8)
    marked = rgb.copy()
    fill = (int(sentinel[0]), int(sentinel[1]), int(sentinel[2]))
    for seed in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        ImageDraw.floodfill(marked, seed, fill, thresh=tolerance)
    changed = ImageChops.difference(rgb, marked).convert("L")
    mask = changed.point(lambda value: 255 if value > 0 else 0)
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(feather))
    alpha = ImageChops.invert(mask)
    result = image.convert("RGBA")
    result.putalpha(ImageChops.multiply(result.getchannel("A"), alpha))
    return result, changed.getbbox() is not None


def gradient_image(
    size: tuple[int, int],
    start: tuple[int, int, int, int],
    end: tuple[int, int, int, int],
    kind: str = "linear",
    angle: float = 0.0,
) -> Image.Image:
    width, height = size
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float64)
    if kind == "radial":
        distance = np.sqrt((xs - (width - 1) / 2) ** 2 + (ys - (height - 1) / 2) ** 2)
        span = float(distance.max()) or 1.0
        t = distance / span
    else:
        radians = np.deg2rad(angle)
        projection = xs * np.cos(radians) + ys * np.sin(radians)
        span = float(projection.max() - projection.min()) or 1.0
        t = (projection - projection.min()) / span
    first = np.array(start, dtype=np.float64)
    last = np.array(end, dtype=np.float64)
    values = first + (last - first) * t[..., None]
    return Image.fromarray(np.clip(values, 0, 255).astype(np.uint8), "RGBA")


def blend_layers(base: Image.Image, layer: Image.Image, mode: str) -> Image.Image:
    base_rgba = base.convert("RGBA")
    layer_rgba = layer.convert("RGBA")
    if mode == "normal":
        return Image.alpha_composite(base_rgba, layer_rgba)
    base_rgb = base_rgba.convert("RGB")
    layer_rgb = layer_rgba.convert("RGB")
    operations = {
        "multiply": ImageChops.multiply,
        "screen": ImageChops.screen,
        "overlay": ImageChops.overlay,
        "add": ImageChops.add,
        "subtract": ImageChops.subtract,
        "difference": ImageChops.difference,
        "darker": ImageChops.darker,
        "lighter": ImageChops.lighter,
    }
    operation = operations.get(mode)
    if operation is None:
        return Image.alpha_composite(base_rgba, layer_rgba)
    blended = operation(base_rgb, layer_rgb)
    combined = Image.merge("RGBA", (*blended.split(), layer_rgba.getchannel("A")))
    return Image.alpha_composite(base_rgba, combined)


__all__ = [
    "ANCHORS",
    "RESAMPLING",
    "blend_layers",
    "fit",
    "fit_contain",
    "fit_cover",
    "flood_alpha",
    "gradient_image",
    "key_alpha",
    "place",
    "resample",
]
