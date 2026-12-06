from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from ..contracts.models import FileRef
from ..security.paths import ensure_within, safe_filename
from .store import ArtifactStore


class RunWorkspace:
    """Ephemeral per-run directory. Inputs are copied in; outputs leave via the store."""

    def __init__(self, base: Path) -> None:
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="run-", dir=base))
        self.inputs = self.root / "inputs"
        self.tmp = self.root / "tmp"
        self.inputs.mkdir()
        self.tmp.mkdir()
        self._counter = 0

    def __enter__(self) -> RunWorkspace:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()

    def materialize(self, store: ArtifactStore, ref: FileRef) -> Path:
        stored = store.resolve(ref.file_id)
        name = safe_filename(ref.filename or stored.filename, fallback="input")
        destination = self._unique(self.inputs, name)
        shutil.copy2(stored.path, destination)
        return destination

    def new_path(self, filename: str) -> Path:
        name = safe_filename(filename, fallback="output")
        return ensure_within(self.tmp, self._unique(self.tmp, name))

    @staticmethod
    def _unique(directory: Path, name: str) -> Path:
        candidate = directory / name
        stem, suffix = candidate.stem, candidate.suffix
        counter = 1
        while candidate.exists():
            candidate = directory / f"{stem}-{counter}{suffix}"
            counter += 1
        return candidate

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
