from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from ..artifacts.store import ArtifactStore
from ..artifacts.workspace import RunWorkspace
from ..config import Settings
from ..contracts.errors import ErrorCode, ToolError
from ..contracts.models import ArtifactRef, FileRef, ToolWarning

if TYPE_CHECKING:
    from ..conversions.graph import ConversionGraph


@dataclass
class ToolContext:
    run_id: str
    store: ArtifactStore
    workspace: RunWorkspace
    settings: Settings
    conversions: ConversionGraph
    logger: logging.Logger
    artifacts: list[ArtifactRef] = field(default_factory=list)
    warnings: list[ToolWarning] = field(default_factory=list)

    def materialize(self, ref: FileRef) -> Path:
        return self.workspace.materialize(self.store, ref)

    def emit(
        self, data: bytes | str | Path, *, filename: str, mime: str | None = None
    ) -> ArtifactRef:
        if isinstance(data, str):
            payload = data.encode("utf-8")
            artifact = self.store.put_bytes(payload, filename=filename, mime=mime)
        elif isinstance(data, Path):
            artifact = self.store.put_file(data, filename=filename, mime=mime)
        else:
            artifact = self.store.put_bytes(data, filename=filename, mime=mime)
        self.artifacts.append(artifact)
        return artifact

    def emit_text(self, text: str, *, filename: str) -> ArtifactRef:
        return self.emit(text, filename=filename, mime="text/plain; charset=utf-8")

    def warn(self, code: str, message: str) -> None:
        self.warnings.append(ToolWarning(code=code, message=message))

    def progress(self, fraction: float, message: str) -> None:
        self.logger.info("progress %.0f%% %s", max(0.0, min(1.0, fraction)) * 100, message)

    def temp_path(self, filename: str) -> Path:
        return self.workspace.new_path(filename)

    def require_pages(self, page_count: int) -> None:
        if page_count > self.settings.max_pages:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"document has {page_count} pages; limit is {self.settings.max_pages}",
            )
