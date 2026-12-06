from __future__ import annotations

from ai_platform.core import ErrorCode, ToolError
from ai_platform.core.page_range import (
    PageRangeError,
    parse_groups,
    parse_pages,
    parse_permutation,
)


def pages(spec: str, total: int) -> list[int]:
    try:
        return parse_pages(spec, total)
    except PageRangeError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, str(exc)) from exc


def groups(spec: str, total: int) -> list[list[int]]:
    try:
        return parse_groups(spec, total)
    except PageRangeError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, str(exc)) from exc


def permutation(spec: str, total: int) -> list[int]:
    try:
        return parse_permutation(spec, total)
    except PageRangeError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, str(exc)) from exc
