from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..config import Settings
from ..contracts.errors import ErrorCode, ToolError
from ..contracts.models import ArtifactRef
from ..security.paths import safe_filename
from .sniff import sniff_mime, sniff_path

_ID_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    id: str
    filename: str
    mime: str
    size: int
    path: Path


class ArtifactStore:
    """Content-addressed, immutable blob store with JSON sidecars."""

    def __init__(self, root: Path, settings: Settings) -> None:
        self.root = root
        self.settings = settings
        self._blobs = root / "blobs"
        self._meta = root / "meta"
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._meta.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, digest: str) -> Path:
        return self._blobs / digest[:2] / digest[2:4] / digest

    def _meta_path(self, digest: str) -> Path:
        return self._meta / f"{digest}.json"

    def _validate_id(self, file_id: str) -> str:
        if not _ID_RE.fullmatch(file_id):
            raise ToolError(ErrorCode.NOT_FOUND, f"unknown file id: {file_id}")
        return file_id

    def ingest(self, path: Path, *, filename: str | None = None) -> ArtifactRef:
        size = path.stat().st_size
        limit = self.settings.max_input_mb * 1024 * 1024
        if size > limit:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"input is {size} bytes; limit is {self.settings.max_input_mb} MB",
            )
        digest = hashlib.sha256()
        with path.open("rb") as fh, tempfile.NamedTemporaryFile(delete=False, dir=self.root) as tmp:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
                tmp.write(chunk)
            tmp_path = Path(tmp.name)
        hexdigest = digest.hexdigest()
        destination = self._blob_path(hexdigest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            tmp_path.unlink(missing_ok=True)
        else:
            os.replace(tmp_path, destination)
        name = safe_filename(filename or path.name, fallback="input")
        mime = sniff_path(destination)
        return self._record(hexdigest, name, mime, size)

    def put_bytes(
        self, data: bytes, *, filename: str, mime: str | None = None
    ) -> ArtifactRef:
        limit = self.settings.max_output_mb * 1024 * 1024
        if len(data) > limit:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"output is {len(data)} bytes; limit is {self.settings.max_output_mb} MB",
            )
        digest = hashlib.sha256(data).hexdigest()
        destination = self._blob_path(digest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.write_bytes(data)
        name = safe_filename(filename, fallback="output")
        return self._record(digest, name, mime or sniff_mime(data[:64], name), len(data))

    def put_file(
        self, path: Path, *, filename: str, mime: str | None = None
    ) -> ArtifactRef:
        return self.ingest(path, filename=filename) if mime is None else self._put_file_with_mime(
            path, filename=filename, mime=mime
        )

    def _put_file_with_mime(self, path: Path, *, filename: str, mime: str) -> ArtifactRef:
        data = path.read_bytes()
        return self.put_bytes(data, filename=filename, mime=mime)

    def _record(self, digest: str, filename: str, mime: str, size: int) -> ArtifactRef:
        meta = {
            "id": digest,
            "filename": filename,
            "mime": mime,
            "size": size,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._meta_path(digest).write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ArtifactRef(id=digest, filename=filename, mime=mime, size=size, sha256=digest)

    def resolve(self, file_id: str) -> StoredArtifact:
        digest = self._validate_id(file_id)
        blob = self._blob_path(digest)
        meta_path = self._meta_path(digest)
        if not blob.exists():
            raise ToolError(ErrorCode.NOT_FOUND, f"artifact not found: {file_id}")
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        else:
            meta = {"filename": digest, "mime": "application/octet-stream"}
        return StoredArtifact(
            id=digest,
            filename=meta.get("filename", digest),
            mime=meta.get("mime", "application/octet-stream"),
            size=blob.stat().st_size,
            path=blob,
        )

    def path_for(self, file_id: str) -> Path:
        return self.resolve(file_id).path

    def copy_out(self, file_id: str, destination: Path) -> Path:
        stored = self.resolve(file_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stored.path, destination)
        return destination

    def listing(self) -> list[StoredArtifact]:
        items: list[StoredArtifact] = []
        for meta_path in self._meta.glob("*.json"):
            digest = meta_path.stem
            if not _ID_RE.fullmatch(digest):
                continue
            blob = self._blob_path(digest)
            if not blob.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            items.append(
                StoredArtifact(
                    id=digest,
                    filename=meta.get("filename", digest),
                    mime=meta.get("mime", "application/octet-stream"),
                    size=blob.stat().st_size,
                    path=blob,
                )
            )
        return sorted(items, key=lambda item: (item.filename.lower(), item.id))

    def rename(self, file_id: str, filename: str) -> ArtifactRef:
        stored = self.resolve(file_id)
        name = safe_filename(filename, fallback=stored.filename)
        meta_path = self._meta_path(stored.id)
        meta: dict[str, object] = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        meta.update(
            {
                "id": stored.id,
                "filename": name,
                "mime": stored.mime,
                "size": stored.size,
                "created_at": meta.get("created_at", datetime.now(UTC).isoformat()),
            }
        )
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ArtifactRef(
            id=stored.id, filename=name, mime=stored.mime, size=stored.size, sha256=stored.id
        )

    def delete(self, file_id: str) -> None:
        digest = self._validate_id(file_id)
        blob = self._blob_path(digest)
        if not blob.exists():
            raise ToolError(ErrorCode.NOT_FOUND, f"artifact not found: {file_id}")
        blob.unlink(missing_ok=True)
        self._meta_path(digest).unlink(missing_ok=True)
        for directory in (blob.parent, blob.parent.parent):
            try:
                directory.rmdir()
            except OSError:
                break
