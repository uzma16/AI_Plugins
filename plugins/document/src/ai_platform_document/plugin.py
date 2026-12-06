from __future__ import annotations

from ai_platform.core.registry.registry import Registry

from .data import csv_text
from .files import archive as file_archive
from .files import image as file_image
from .files import store as file_store
from .office import excel, metadata, powerpoint, word
from .pdf import (
    compare,
    convert,
    create,
    edit,
    extract,
    forms,
    inspect,
    links,
    mark,
    ocr,
    optimize,
    pages,
    security,
)

_MODULES = (
    inspect,
    create,
    pages,
    edit,
    extract,
    ocr,
    optimize,
    security,
    mark,
    forms,
    links,
    compare,
    convert,
    word,
    excel,
    powerpoint,
    metadata,
    csv_text,
    file_archive,
    file_store,
    file_image,
)


def register(registry: Registry) -> None:
    for module in _MODULES:
        registry.add_module(module)
    convert.register_conversions(registry)
