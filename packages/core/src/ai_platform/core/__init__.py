"""AI Platform kernel."""

from .contracts.context import ToolContext
from .contracts.errors import ErrorCode, ToolError
from .contracts.models import ArtifactRef, FileRef, ToolWarning
from .contracts.result import ToolResult
from .contracts.tool import SideEffect, ToolSpec, tool
from .page_range import PageRangeError, parse_groups, parse_pages, parse_permutation

__version__ = "0.1.0"

__all__ = [
    "ArtifactRef",
    "ErrorCode",
    "FileRef",
    "PageRangeError",
    "SideEffect",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "ToolWarning",
    "parse_groups",
    "parse_pages",
    "parse_permutation",
    "tool",
]
