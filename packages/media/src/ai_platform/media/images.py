"""Image loading, saving, and color helpers built on Pillow."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from PIL import Image, ImageColor

IMAGE_FORMATS: Final[dict[str, str]] = {
    "png": "PNG",
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "webp": "WEBP",
    "tiff": "TIFF",
    "tif": "TIFF",
    "bmp": "BMP",
    "gif": "GIF",
    "ico": "ICO",
}
IMAGE_MIME: Final[dict[str, str]] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "tif": "image/tiff",
    "bmp": "image/bmp",
    "gif": "image/gif",
    "ico": "image/x-icon",
    "svg": "image/svg+xml",
}

_WRITE_TARGETS = {"png", "jpg", "jpeg", "webp", "tiff", "tif", "bmp"}


def target_format(value: str) -> str:
    """Normalize a user-supplied extension to a writable format key."""

    key = value.lower().strip().lstrip(".")
    if key == "jpeg":
        key = "jpg"
    if key == "tif":
        key = "tiff"
    if key not in _WRITE_TARGETS:
        raise ValueError(f"unsupported image format: {value!r}")
    return "jpg" if key == "jpg" else key


def image_mime(fmt: str) -> str:
    key = fmt.lower().lstrip(".")
    if key in IMAGE_MIME:
        return IMAGE_MIME[key]
    return Image.MIME.get(fmt.upper(), "application/octet-stream")


def open_image(path: Path) -> tuple[Image.Image, str]:
    """Open and fully load an image; returns the image and its format."""

    image = Image.open(path)
    image.load()
    return image, (image.format or "PNG")


def flatten_alpha(image: Image.Image, color: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    """Alpha-composite an image onto a solid background."""

    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, color)
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def save_image(
    image: Image.Image,
    output: Path,
    target: str,
    *,
    quality: int = 90,
    progressive: bool = False,
) -> Path:
    """Save an image, adapting color modes for the requested format."""

    key = target_format(target)
    fmt = IMAGE_FORMATS[key]
    if fmt == "JPEG":
        image = flatten_alpha(image) if image.mode in {"RGBA", "LA", "P"} else image.convert("RGB")
    elif fmt in {"BMP", "WEBP"} and image.mode == "P":
        image = image.convert("RGBA" if fmt == "WEBP" else "RGB")
    params: dict[str, object] = {}
    if fmt in {"JPEG", "WEBP"}:
        params["quality"] = quality
    if fmt == "JPEG" and progressive:
        params["progressive"] = True
    if fmt == "PNG":
        params["optimize"] = True
    image.save(output, format=fmt, **params)
    return output


def _rgb(value: str) -> tuple[int, int, int]:
    channels = ImageColor.getrgb(value)
    return int(channels[0]), int(channels[1]), int(channels[2])


def parse_color(value: str, *, default_alpha: int = 255) -> tuple[int, int, int, int]:
    """Parse ``#rgb``/``#rrggbb``/``#rrggbbaa``/``#rgba`` or a CSS color name to RGBA."""

    raw = value.strip()
    if raw.startswith("#"):
        digits = raw[1:]
        if len(digits) == 4:
            red, green, blue = _rgb("#" + digits[:3])
            return red, green, blue, int(digits[3] * 2, 16)
        if len(digits) == 8:
            red, green, blue = _rgb("#" + digits[:6])
            return red, green, blue, int(digits[6:8], 16)
    red, green, blue = _rgb(raw)
    return red, green, blue, default_alpha


__all__ = [
    "IMAGE_FORMATS",
    "IMAGE_MIME",
    "flatten_alpha",
    "image_mime",
    "open_image",
    "parse_color",
    "save_image",
    "target_format",
]
