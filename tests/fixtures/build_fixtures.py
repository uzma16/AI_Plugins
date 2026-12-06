"""Generate deterministic PDF/image fixtures for tests and manual checks.

Usage:
    python tests/fixtures/build_fixtures.py [--force]
"""

from __future__ import annotations

import argparse
import io
import zipfile
from pathlib import Path

import pikepdf
from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw
from pptx import Presentation
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

PASSWORD = "secret"
FIXTURE_NAMES = (
    "simple",
    "table",
    "scanned",
    "encrypted",
    "form",
    "image",
    "report",
    "data",
    "deck",
    "people",
    "bundle",
    "photo",
)


def build(directory: Path, *, force: bool = False) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = {
        "simple": directory / "simple.pdf",
        "table": directory / "table.pdf",
        "scanned": directory / "scanned.pdf",
        "encrypted": directory / "encrypted.pdf",
        "form": directory / "form.pdf",
        "image": directory / "image.png",
        "report": directory / "report.docx",
        "data": directory / "data.xlsx",
        "deck": directory / "deck.pptx",
        "people": directory / "people.csv",
        "bundle": directory / "bundle.zip",
        "photo": directory / "photo.jpg",
    }
    if not force and all(path.exists() for path in paths.values()):
        return paths

    _simple_pdf(paths["simple"])
    _table_pdf(paths["table"])
    _image(paths["image"])
    _scanned_pdf(paths["scanned"], paths["image"])
    _encrypted_pdf(paths["simple"], paths["encrypted"])
    _form_pdf(paths["form"])
    _docx(paths["report"])
    _xlsx(paths["data"])
    _pptx(paths["deck"])
    _csv(paths["people"])
    _zip(paths["bundle"], paths["image"], paths["people"])
    _photo(paths["photo"])
    return paths


def _simple_pdf(path: Path) -> None:
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setTitle("Fixture Document")
    pdf.setAuthor("ai-platform tests")
    pdf.setSubject("Test fixture")
    for page in range(1, 4):
        pdf.setFont("Helvetica-Bold", 20)
        pdf.drawString(72, 760, f"Page {page}")
        pdf.setFont("Helvetica", 12)
        pdf.drawString(72, 730, f"Alpha marker page {page}")
        pdf.drawString(72, 710, "The quick brown fox jumps over the lazy dog.")
        pdf.drawString(72, 690, "SECRET-PARAGRAPH content for redaction checks.")
        pdf.showPage()
    pdf.save()


def _table_pdf(path: Path) -> None:
    rows = [
        ["Name", "Qty", "Price"],
        ["Widget", "3", "9.99"],
        ["Gadget", "7", "19.50"],
    ]
    table = Table(rows, colWidths=[120, 60, 80])
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]
        )
    )
    SimpleDocTemplate(str(path), pagesize=A4, title="Fixture Table").build([table])


def _image(path: Path) -> None:
    image = Image.new("RGB", (640, 480), "#eef2ff")
    draw = ImageDraw.Draw(image)
    draw.rectangle([60, 60, 580, 420], outline="#3355ff", width=6)
    draw.text((240, 220), "SAMPLE IMAGE", fill="#112266")
    image.save(path)


def _scanned_pdf(path: Path, image_path: Path) -> None:
    buffer = io.BytesIO()
    with Image.open(image_path) as image:
        image.save(buffer, format="PNG")
    buffer.seek(0)
    width, height = A4
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.drawImage(ImageReader(buffer), 0, 0, width=width, height=height)
    pdf.showPage()
    pdf.save()


def _encrypted_pdf(source: Path, path: Path) -> None:
    with pikepdf.open(source) as pdf:
        pdf.save(
            path,
            encryption=pikepdf.Encryption(user=PASSWORD, owner="owner-secret", R=6),
        )


def _form_pdf(path: Path) -> None:
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont("Helvetica", 12)
    pdf.drawString(72, 740, "Full name")
    pdf.acroForm.textfield(
        name="full_name",
        value="",
        x=72,
        y=700,
        width=250,
        height=22,
        fontSize=10,
        borderStyle="inset",
        forceBorder=True,
    )
    pdf.drawString(72, 670, "Agree")
    pdf.acroForm.checkbox(
        name="agree",
        checked=False,
        x=72,
        y=640,
        size=18,
        buttonStyle="check",
        borderStyle="solid",
        forceBorder=True,
    )
    pdf.showPage()
    pdf.save()


def _docx(path: Path) -> None:
    document = Document()
    document.add_heading("Quarterly Report", level=0)
    document.add_heading("Summary", level=1)
    document.add_paragraph("Alpha marker paragraph for extraction checks.")
    document.add_paragraph("SECRET-PARAGRAPH content for redaction checks.")
    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "Name"
    table.rows[0].cells[1].text = "Qty"
    row = table.add_row().cells
    row[0].text = "Widget"
    row[1].text = "3"
    document.core_properties.title = "Fixture Word"
    document.core_properties.author = "ai-platform tests"
    document.save(str(path))


def _xlsx(path: Path) -> None:
    workbook = Workbook()
    sales = workbook.active
    sales.title = "Sales"
    sales.append(["Region", "Product", "Units", "Price"])
    sales.append(["North", "Widget", 3, 9.99])
    sales.append(["South", "Gadget", 7, 19.5])
    sales.append(["North", "Gadget", 2, 19.5])
    notes = workbook.create_sheet("Notes")
    notes.append(["Note"])
    notes.append(["fixture workbook"])
    workbook.properties.title = "Fixture Excel"
    workbook.save(str(path))


def _pptx(path: Path) -> None:
    presentation = Presentation()
    cover = presentation.slides.add_slide(presentation.slide_layouts[0])
    cover.shapes.title.text = "Fixture Deck"
    cover.placeholders[1].text = "Subtitle text"
    agenda = presentation.slides.add_slide(presentation.slide_layouts[1])
    agenda.shapes.title.text = "Agenda"
    agenda.placeholders[1].text = "First topic\nSecond topic"
    presentation.core_properties.title = "Fixture PPTX"
    presentation.save(str(path))


def _csv(path: Path) -> None:
    path.write_text(
        "name,age,city\n"
        "Alice,30,Paris\n"
        "Bob, ,London\n"
        "Alice,30,Paris\n",
        encoding="utf-8",
    )


def _zip(path: Path, image_path: Path, csv_path: Path) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(image_path, arcname="image.png")
        archive.write(csv_path, arcname="people.csv")


def _photo(path: Path) -> None:
    image = Image.new("RGB", (64, 64), "#88aaff")
    exif = Image.Exif()
    exif[315] = "Fixture Artist"
    image.save(path, format="JPEG", exif=exif)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build test fixtures.")
    parser.add_argument("--out", default="tests/fixtures/generated", metavar="DIR")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    paths = build(Path(args.out), force=args.force)
    for name, path in paths.items():
        print(f"{name:10} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
