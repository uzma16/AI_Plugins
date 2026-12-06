from __future__ import annotations

import secrets
from typing import Literal

import pikepdf
from ai_platform.core import ArtifactRef, ErrorCode, SideEffect, ToolContext, ToolError, tool
from PIL import Image, ImageColor, ImageDraw
from pydantic import Field, SecretStr
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas

from .._shared.build import images_to_pdf
from .._shared.pdfio import open_pikepdf as open_pdf
from .._shared.pdfio import render_pages
from .._shared.schemas import Input, PdfInput, password_of, pdf_name

_PERMISSION_FIELDS = (
    "accessibility",
    "extract",
    "modify_annotation",
    "modify_assembly",
    "modify_form",
    "modify_other",
    "print_lowres",
    "print_highres",
)


class EncryptIn(PdfInput):
    user_password: SecretStr
    owner_password: SecretStr | None = None
    allow_print: bool = True
    allow_extract: bool = True
    allow_modify: bool = False
    allow_annotate: bool = False
    allow_fill_forms: bool = True
    allow_accessibility: bool = True
    output_filename: str | None = None


class EncryptOut(Input):
    encrypted: bool
    permissions: dict[str, bool]
    artifact: ArtifactRef


@tool(
    name="document.pdf.encrypt",
    summary="Encrypt a PDF with AES-256 and set permissions.",
    inputs=EncryptIn,
    outputs=EncryptOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "security"),
)
def encrypt(ctx: ToolContext, req: EncryptIn) -> EncryptOut:
    user = req.user_password.get_secret_value()
    if not user:
        raise ToolError(ErrorCode.INVALID_INPUT, "user_password must not be empty")
    owner = (
        req.owner_password.get_secret_value()
        if req.owner_password is not None
        else secrets.token_urlsafe(24)
    )
    permissions = pikepdf.Permissions(
        accessibility=req.allow_accessibility,
        extract=req.allow_extract,
        modify_annotation=req.allow_annotate,
        modify_assembly=req.allow_modify,
        modify_form=req.allow_fill_forms,
        modify_other=req.allow_modify,
        print_lowres=req.allow_print,
        print_highres=req.allow_print,
    )
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "encrypted"))
    with open_pdf(ctx, req.file, password_of(req.password)) as pdf:
        pdf.save(
            output,
            encryption=pikepdf.Encryption(owner=owner, user=user, R=6, allow=permissions),
        )
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return EncryptOut(
        encrypted=True,
        permissions={
            "accessibility": req.allow_accessibility,
            "extract": req.allow_extract,
            "modify": req.allow_modify,
            "annotate": req.allow_annotate,
            "fill_forms": req.allow_fill_forms,
            "print": req.allow_print,
        },
        artifact=artifact,
    )


class DecryptIn(PdfInput):
    attest_authorized: bool = False
    output_filename: str | None = None


class DecryptOut(Input):
    was_encrypted: bool
    artifact: ArtifactRef


@tool(
    name="document.pdf.decrypt",
    summary="Remove password protection using a supplied password (authorised use only).",
    inputs=DecryptIn,
    outputs=DecryptOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pikepdf",),
    tags=("pdf", "security"),
)
def decrypt(ctx: ToolContext, req: DecryptIn) -> DecryptOut:
    if not req.attest_authorized:
        raise ToolError(
            ErrorCode.POLICY_DENIED,
            "decryption requires attest_authorized=true",
            hint="Only decrypt documents you are authorised to access.",
        )
    password = password_of(req.password)
    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "decrypted"))
    with open_pdf(ctx, req.file, password) as pdf:
        encrypted = pdf.trailer.get("/Encrypt") is not None
        if not encrypted:
            ctx.warn("NOT_ENCRYPTED", "input PDF was not password protected.")
        pdf.save(output)
    ctx.warn("UNPROTECTED_OUTPUT", "the decrypted copy has no password protection.")
    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return DecryptOut(was_encrypted=encrypted, artifact=artifact)


class PermissionsIn(PdfInput):
    pass


class PermissionsOut(Input):
    encrypted: bool
    permissions: dict[str, bool]


@tool(
    name="document.pdf.permissions",
    summary="Read PDF permission flags.",
    inputs=PermissionsIn,
    outputs=PermissionsOut,
    engines=("pikepdf",),
    tags=("pdf", "security"),
)
def permissions(ctx: ToolContext, req: PermissionsIn) -> PermissionsOut:
    with open_pdf(ctx, req.file, password_of(req.password)) as pdf:
        encrypted = pdf.trailer.get("/Encrypt") is not None
        allow = pdf.allow
        flags = {name: bool(getattr(allow, name)) for name in _PERMISSION_FIELDS}
    return PermissionsOut(encrypted=encrypted, permissions=flags)


class RedactArea(Input):
    page: int = Field(ge=1)
    x: float = Field(ge=0)
    y: float = Field(ge=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    fill: str = "#000000"


class RedactIn(PdfInput):
    areas: list[RedactArea] = Field(min_length=1)
    mode: Literal["rasterize", "visual"] = "rasterize"
    dpi: int = Field(default=200, ge=72, le=600)
    strip_metadata: bool = True
    output_filename: str | None = None


class RedactOut(Input):
    mode: str
    areas_applied: int
    pages_redacted: list[int]
    artifact: ArtifactRef


@tool(
    name="document.pdf.redact",
    summary="Redact regions. Rasterize mode removes underlying text; visual mode does not.",
    inputs=RedactIn,
    outputs=RedactOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=("pypdfium2", "pillow", "reportlab", "pikepdf"),
    tags=("pdf", "security", "redaction"),
)
def redact(ctx: ToolContext, req: RedactIn) -> RedactOut:
    password = password_of(req.password)
    path = ctx.materialize(req.file)
    by_page: dict[int, list[RedactArea]] = {}
    for area in req.areas:
        by_page.setdefault(area.page, []).append(area)

    with open_pdf(ctx, req.file, password) as pdf:
        total = len(pdf.pages)
        sizes = [
            (float(page.mediabox[2]), float(page.mediabox[3])) for page in pdf.pages
        ]
    for page_number, areas in by_page.items():
        if page_number > total:
            raise ToolError(ErrorCode.INVALID_INPUT, f"page {page_number} is outside 1-{total}")
        width_pt, height_pt = sizes[page_number - 1]
        for area in areas:
            if area.x + area.width > width_pt + 0.5 or area.y + area.height > height_pt + 0.5:
                raise ToolError(
                    ErrorCode.INVALID_INPUT,
                    f"redaction area on page {page_number} exceeds the page box",
                )
            _parse_color(area.fill)

    output = ctx.temp_path(req.output_filename or pdf_name(req.file, "redacted"))
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")

    if req.mode == "rasterize":
        pages: list[tuple[Image.Image, tuple[float, float]]] = []
        for index, image, size in render_pages(
            ctx, path, list(range(total)), dpi=req.dpi, password=password
        ):
            draw = ImageDraw.Draw(image)
            width_pt, height_pt = size
            scale = req.dpi / 72.0
            for area in by_page.get(index + 1, []):
                left = area.x * scale
                right = (area.x + area.width) * scale
                top = (height_pt - (area.y + area.height)) * scale
                bottom = (height_pt - area.y) * scale
                draw.rectangle(
                    [left, top, right, bottom], fill=_parse_color(area.fill)
                )
            pages.append((image, size))
        images_to_pdf(pages, output, dpi=req.dpi)
        ctx.warn(
            "PAGES_RASTERIZED",
            "all pages were rasterized; the original text layer is gone.",
        )
    else:
        overlay_path = ctx.temp_path("redaction-overlay.pdf")
        writer = canvas.Canvas(str(overlay_path), pageCompression=1)
        for index in range(total):
            writer.setPageSize(sizes[index])
            for area in by_page.get(index + 1, []):
                writer.setFillColor(HexColor(area.fill))
                writer.rect(area.x, area.y, area.width, area.height, stroke=0, fill=1)
            writer.showPage()
        writer.save()
        with open_pdf(ctx, req.file, password) as pdf, pikepdf.open(overlay_path) as overlay:
            for index, page in enumerate(pdf.pages):
                page.add_overlay(overlay.pages[index], None)
            if req.strip_metadata:
                for key in ("/Title", "/Author", "/Subject", "/Keywords", "/Creator"):
                    if key in pdf.docinfo:
                        del pdf.docinfo[key]
            pdf.save(output)
        ctx.warn(
            "VISUAL_ONLY",
            "visual redaction covers content but leaves the original text extractable.",
        )

    artifact = ctx.emit(output, filename=output.name, mime="application/pdf")
    return RedactOut(
        mode=req.mode,
        areas_applied=len(req.areas),
        pages_redacted=sorted(by_page),
        artifact=artifact,
    )


def _parse_color(value: str) -> tuple[int, ...]:
    try:
        return ImageColor.getrgb(value)
    except Exception as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid fill color: {value}") from exc


__all__ = [
    "DecryptIn",
    "DecryptOut",
    "EncryptIn",
    "EncryptOut",
    "PermissionsIn",
    "PermissionsOut",
    "RedactArea",
    "RedactIn",
    "RedactOut",
    "decrypt",
    "encrypt",
    "permissions",
    "redact",
]
