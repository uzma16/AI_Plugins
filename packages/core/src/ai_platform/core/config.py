from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOME = Path.home() / ".ai-platform"


@dataclass(frozen=True, slots=True)
class Settings:
    home: Path = field(default_factory=lambda: DEFAULT_HOME)
    max_input_mb: int = 512
    max_output_mb: int = 512
    max_pages: int = 5_000
    max_pixels: int = 100_000_000
    debug: bool = False

    @classmethod
    def load(cls, home: str | Path | None = None, *, debug: bool | None = None) -> Settings:
        resolved = Path(home or os.environ.get("AI_PLATFORM_HOME") or DEFAULT_HOME).expanduser()
        return cls(
            home=resolved,
            debug=debug if debug is not None else os.environ.get("AI_PLATFORM_DEBUG") == "1",
        )

    @property
    def artifacts_dir(self) -> Path:
        return self.home / "artifacts"

    @property
    def workspace_dir(self) -> Path:
        return self.home / "runs"
