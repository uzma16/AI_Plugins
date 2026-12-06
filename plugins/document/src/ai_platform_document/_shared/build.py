from __future__ import annotations

from pathlib import Path

from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


def images_to_pdf(
    pages: list[tuple[Image.Image, tuple[float, float]]],
    output: Path,
    *,
    dpi: int = 150,
) -> Path:
    """Rebuild a PDF from rasterized pages, preserving each page's point size."""

    writer = canvas.Canvas(str(output), pageCompression=1)
    for image, (width_pt, height_pt) in pages:
        writer.setPageSize((width_pt, height_pt))
        writer.drawImage(
            ImageReader(image),
            0,
            0,
            width=width_pt,
            height=height_pt,
            preserveAspectRatio=False,
            anchor="c",
        )
        writer.showPage()
    writer.save()
    return output


def single_image_pdf(image: Image.Image, output: Path, *, dpi: int = 150) -> Path:
    width_pt = image.width * 72.0 / dpi
    height_pt = image.height * 72.0 / dpi
    return images_to_pdf([(image, (width_pt, height_pt))], output, dpi=dpi)
