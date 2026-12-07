from __future__ import annotations

import importlib.metadata
import importlib.util
import shutil
import subprocess
from dataclasses import dataclass

from ..contracts.errors import ErrorCode, ToolError


@dataclass(frozen=True, slots=True)
class EngineStatus:
    name: str
    kind: str
    available: bool
    version: str | None
    hint: str


_BINARY_ENGINES: dict[str, tuple[tuple[str, ...], str]] = {
    "tesseract": (
        ("tesseract", "--version"),
        "Install Tesseract OCR and add it to PATH (Windows: UB Mannheim build).",
    ),
    "soffice": (
        ("soffice", "--version"),
        "Install LibreOffice and add soffice to PATH.",
    ),
    "qpdf": (
        ("qpdf", "--version"),
        "Install qpdf and add it to PATH.",
    ),
    "7z": (
        ("7z",),
        "Install 7-Zip and add 7z to PATH for 7z/RAR archives.",
    ),
    "unrar": (
        ("unrar",),
        "Install unrar and add it to PATH for RAR archives.",
    ),
    "rar": (
        ("rar",),
        "Install the WinRAR rar CLI and add it to PATH to create RAR archives.",
    ),
    "resvg": (
        ("resvg", "--version"),
        "Install resvg (github.com/linebender/resvg) and add it to PATH for SVG rasterization.",
    ),
}

_PYTHON_ENGINES: dict[str, tuple[str, str]] = {
    "pypdf": ("pypdf", "pypdf"),
    "pikepdf": ("pikepdf", "pikepdf"),
    "pdfplumber": ("pdfplumber", "pdfplumber"),
    "pypdfium2": ("pypdfium2", "pypdfium2"),
    "reportlab": ("reportlab", "reportlab"),
    "pillow": ("PIL", "Pillow"),
    "pytesseract": ("pytesseract", "pytesseract"),
    "docx": ("docx", "python-docx"),
    "openpyxl": ("openpyxl", "openpyxl"),
    "pptx": ("pptx", "python-pptx"),
    "numpy": ("numpy", "numpy"),
    "qrcode": ("qrcode", "qrcode"),
    "barcode": ("barcode", "python-barcode"),
}

_HINTS = {
    "pypdf": "Install the document plugin: pip install ai-platform-plugin-document",
    "pikepdf": "Install the document plugin: pip install ai-platform-plugin-document",
    "pdfplumber": "Install the document plugin: pip install ai-platform-plugin-document",
    "pypdfium2": "Install the document plugin: pip install ai-platform-plugin-document",
    "reportlab": "Install the document plugin: pip install ai-platform-plugin-document",
    "pillow": "Install Pillow (`pip install Pillow`) or a plugin that depends on it.",
    "pytesseract": "pip install 'ai-platform-plugin-document[ocr]'",
    "docx": "Install the document plugin: pip install ai-platform-plugin-document",
    "openpyxl": "Install the document plugin: pip install ai-platform-plugin-document",
    "pptx": "Install the document plugin: pip install ai-platform-plugin-document",
    "numpy": "Install the image plugin: pip install ai-platform-plugin-image",
    "qrcode": "Install the image plugin: pip install ai-platform-plugin-image",
    "barcode": "Install the image plugin: pip install ai-platform-plugin-image",
    "resvg": "Install resvg and add it to PATH for SVG rasterization.",
}

_cache: dict[str, EngineStatus] = {}


def _probe_binary(name: str, argv: tuple[str, ...], hint: str) -> EngineStatus:
    binary = shutil.which(argv[0])
    if not binary:
        return EngineStatus(name, "binary", False, None, hint)
    try:
        proc = subprocess.run(
            [binary, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            errors="replace",
        )
        first = (proc.stdout or proc.stderr).strip().splitlines()
        return EngineStatus(name, "binary", True, first[0] if first else None, hint)
    except (OSError, subprocess.SubprocessError):
        return EngineStatus(name, "binary", False, None, hint)


def _probe_python(name: str, module: str, dist: str) -> EngineStatus:
    if importlib.util.find_spec(module) is None:
        return EngineStatus(name, "python", False, None, _HINTS.get(name, ""))
    try:
        version = importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        version = None
    return EngineStatus(name, "python", True, version, _HINTS.get(name, ""))


def status(name: str) -> EngineStatus:
    if name in _cache:
        return _cache[name]
    if name in _BINARY_ENGINES:
        argv, hint = _BINARY_ENGINES[name]
        result = _probe_binary(name, argv, hint)
    elif name in _PYTHON_ENGINES:
        module, dist = _PYTHON_ENGINES[name]
        result = _probe_python(name, module, dist)
    else:
        result = EngineStatus(name, "unknown", False, None, "Unknown engine.")
    _cache[name] = result
    return result


def require_engine(name: str) -> EngineStatus:
    probe = status(name)
    if not probe.available:
        raise ToolError(
            ErrorCode.ENGINE_MISSING,
            f"required engine '{name}' is not available",
            hint=probe.hint or "Install the engine and try again.",
        )
    return probe


def doctor() -> list[EngineStatus]:
    names = [*_PYTHON_ENGINES, *_BINARY_ENGINES]
    return [status(name) for name in names]
