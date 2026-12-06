from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from ai_platform.core import FileRef
from pydantic import BaseModel, ConfigDict, SecretStr


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PdfInput(Input):
    file: FileRef
    password: SecretStr | None = None


def password_of(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


def stem_of(ref: FileRef, fallback: str = "document") -> str:
    name = Path(ref.filename or fallback).stem
    return name or fallback


def pdf_name(ref: FileRef, suffix: str) -> str:
    return f"{stem_of(ref)}-{suffix}.pdf"


def slug_of(text: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]
    return slug or fallback


def jsonable(value: Any) -> Any:
    """Coerce spreadsheet / metadata values into JSON-safe primitives."""

    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value
