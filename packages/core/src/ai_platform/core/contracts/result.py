from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .models import ArtifactRef, Metrics, ToolErrorInfo, ToolWarning


class ToolResult(BaseModel):
    ok: bool
    data: Any = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    warnings: list[ToolWarning] = Field(default_factory=list)
    metrics: Metrics
    error: ToolErrorInfo | None = None

    @classmethod
    def failure(
        cls,
        *,
        code: str,
        message: str,
        duration_ms: int = 0,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ToolResult:
        return cls(
            ok=False,
            data=None,
            artifacts=[],
            warnings=[],
            metrics=Metrics(duration_ms=duration_ms),
            error=ToolErrorInfo(
                code=code, message=message, hint=hint, details=details
            ),
        )
