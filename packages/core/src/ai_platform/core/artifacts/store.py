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
_MAX_CATEGORY = 80
_MAX_TAG = 40
_MAX_TAGS = 32


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    id: str
    filename: str
    mime: str
    size: int
    path: Path
    content: str = ""
    category: str | None = None
    tags: tuple[str, ...] = ()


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
        existing = self._read_meta(digest)
        meta = {
            **existing,
            "id": digest,
            "content": digest,
            "filename": filename,
            "mime": mime,
            "size": size,
            "created_at": existing.get("created_at", datetime.now(UTC).isoformat()),
        }
        self._meta_path(digest).write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ArtifactRef(id=digest, filename=filename, mime=mime, size=size, sha256=digest)

    def _read_meta(self, entry_id: str) -> dict[str, object]:
        meta_path = self._meta_path(entry_id)
        if not meta_path.exists():
            return {}
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return loaded if isinstance(loaded, dict) else {}

    @staticmethod
    def _tags_of(meta: dict[str, object]) -> tuple[str, ...]:
        raw = meta.get("tags")
        if not isinstance(raw, list):
            return ()
        return tuple(item for item in raw if isinstance(item, str))

    def _stored(self, entry_id: str, meta: dict[str, object]) -> StoredArtifact:
        content = meta.get("content")
        digest = content if isinstance(content, str) and _ID_RE.fullmatch(content) else entry_id
        blob = self._blob_path(digest)
        if not blob.exists():
            raise ToolError(ErrorCode.NOT_FOUND, f"artifact not found: {entry_id}")
        category = meta.get("category")
        return StoredArtifact(
            id=entry_id,
            filename=str(meta.get("filename", entry_id)),
            mime=str(meta.get("mime", "application/octet-stream")),
            size=blob.stat().st_size,
            path=blob,
            content=digest,
            category=category if isinstance(category, str) else None,
            tags=self._tags_of(meta),
        )

    def resolve(self, file_id: str) -> StoredArtifact:
        entry_id = self._validate_id(file_id)
        meta = self._read_meta(entry_id)
        return self._stored(entry_id, meta)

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
            entry_id = meta_path.stem
            if not _ID_RE.fullmatch(entry_id):
                continue
            meta = self._read_meta(entry_id)
            content = meta.get("content")
            digest = content if isinstance(content, str) and _ID_RE.fullmatch(content) else entry_id
            if not self._blob_path(digest).exists():
                continue
            items.append(self._stored(entry_id, meta))
        return sorted(items, key=lambda item: (item.filename.lower(), item.id))

    def copy(self, file_id: str, filename: str) -> ArtifactRef:
        """Create a sibling entry over the same blob with a new display name."""
        stored = self.resolve(file_id)
        name = safe_filename(filename, fallback=stored.filename)
        entry_id = hashlib.sha256(f"{stored.content}\0{name}".encode()).hexdigest()
        meta_path = self._meta_path(entry_id)
        existing = self._read_meta(entry_id)
        if meta_path.exists() and (existing.get("content") or entry_id) == stored.content:
            return self._ref(entry_id, existing, stored.content)
        meta = {
            "id": entry_id,
            "content": stored.content,
            "filename": name,
            "mime": stored.mime,
            "size": stored.size,
            "created_at": datetime.now(UTC).isoformat(),
            "category": stored.category,
            "tags": list(stored.tags),
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ArtifactRef(
            id=entry_id,
            filename=name,
            mime=stored.mime,
            size=stored.size,
            sha256=stored.content,
        )

    def set_category(self, file_id: str, category: str | None) -> StoredArtifact:
        stored = self.resolve(file_id)
        value = None if category is None else self._category(category)
        self._write_entry(stored, category=value, tags=list(stored.tags))
        return self.resolve(file_id)

    def set_tags(self, file_id: str, tags: list[str]) -> StoredArtifact:
        stored = self.resolve(file_id)
        cleaned = self._tags(tags)
        self._write_entry(stored, category=stored.category, tags=cleaned)
        return self.resolve(file_id)

    def _write_entry(
        self,
        stored: StoredArtifact,
        *,
        category: str | None,
        tags: list[str],
    ) -> None:
        meta = self._read_meta(stored.id)
        meta.update(
            {
                "id": stored.id,
                "content": stored.content,
                "filename": stored.filename,
                "mime": stored.mime,
                "size": stored.size,
                "created_at": meta.get("created_at", datetime.now(UTC).isoformat()),
                "category": category,
                "tags": tags,
            }
        )
        self._meta_path(stored.id).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    @staticmethod
    def _category(value: str) -> str:
        name = safe_filename(value.strip(), fallback="")
        if not name:
            raise ToolError(ErrorCode.INVALID_INPUT, "category must not be empty")
        if len(name) > _MAX_CATEGORY:
            raise ToolError(
                ErrorCode.INVALID_INPUT, f"category exceeds {_MAX_CATEGORY} characters"
            )
        return name

    @staticmethod
    def _tags(values: list[str]) -> list[str]:
        tags: list[str] = []
        seen: set[str] = set()
        for raw in values:
            tag = raw.strip()
            if not tag:
                continue
            if len(tag) > _MAX_TAG:
                raise ToolError(
                    ErrorCode.INVALID_INPUT, f"tag exceeds {_MAX_TAG} characters: {tag[:20]}..."
                )
            key = tag.lower()
            if key in seen:
                continue
            seen.add(key)
            tags.append(tag)
        if len(tags) > _MAX_TAGS:
            raise ToolError(
                ErrorCode.INVALID_INPUT, f"an artifact may carry at most {_MAX_TAGS} tags"
            )
        return tags

    def rename(self, file_id: str, filename: str) -> ArtifactRef:
        stored = self.resolve(file_id)
        name = safe_filename(filename, fallback=stored.filename)
        meta = self._read_meta(stored.id)
        meta.update(
            {
                "id": stored.id,
                "content": stored.content,
                "filename": name,
                "mime": stored.mime,
                "size": stored.size,
                "created_at": meta.get("created_at", datetime.now(UTC).isoformat()),
                "category": stored.category,
                "tags": list(stored.tags),
            }
        )
        self._meta_path(stored.id).write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ArtifactRef(
            id=stored.id, filename=name, mime=stored.mime, size=stored.size, sha256=stored.content
        )

    def _ref(self, entry_id: str, meta: dict[str, object], content: str) -> ArtifactRef:
        blob = self._blob_path(content)
        return ArtifactRef(
            id=entry_id,
            filename=str(meta.get("filename", entry_id)),
            mime=str(meta.get("mime", "application/octet-stream")),
            size=blob.stat().st_size if blob.exists() else 0,
            sha256=content,
        )

    def _referenced(self, content: str) -> bool:
        for meta_path in self._meta.glob("*.json"):
            entry_id = meta_path.stem
            if not _ID_RE.fullmatch(entry_id):
                continue
            meta = self._read_meta(entry_id)
            if meta.get("content") == content:
                return True
            if entry_id == content and meta_path.exists():
                return True
        return False

    def delete(self, file_id: str) -> None:
        entry_id = self._validate_id(file_id)
        meta = self._read_meta(entry_id)
        content = meta.get("content")
        digest = content if isinstance(content, str) and _ID_RE.fullmatch(content) else entry_id
        blob = self._blob_path(digest)
        meta_path = self._meta_path(entry_id)
        if not blob.exists() and not meta_path.exists():
            raise ToolError(ErrorCode.NOT_FOUND, f"artifact not found: {file_id}")
        meta_path.unlink(missing_ok=True)
        if self._referenced(digest):
            return
        blob.unlink(missing_ok=True)
        for directory in (blob.parent, blob.parent.parent):
            try:
                directory.rmdir()
            except OSError:
                break
