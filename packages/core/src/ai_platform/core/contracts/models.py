from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FileRef(BaseModel):
    """A reference to an immutable artifact in the store. Never a filesystem path."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file_id: str = Field(description="Artifact id returned by `ai-platform ingest` or an upload.")
    filename: str | None = Field(
        default=None, description="Original filename, used for naming outputs."
    )
    mime: str | None = Field(
        default=None, description="MIME type hint; detected from content when absent."
    )
    size: int | None = Field(default=None, ge=0, description="Size in bytes, if known.")


class ArtifactRef(BaseModel):
    """An immutable output blob produced by a tool."""

    model_config = ConfigDict(frozen=True)

    id: str
    filename: str
    mime: str
    size: int = Field(ge=0)
    sha256: str


class ToolWarning(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    message: str


class ToolErrorInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    hint: str | None = None
    details: dict[str, Any] | None = None


class Metrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    duration_ms: int = Field(ge=0)
    engine_versions: dict[str, str] = Field(default_factory=dict)
