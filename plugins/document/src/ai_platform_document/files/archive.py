from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from typing import Literal

from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from ai_platform.core.engines.protocol import require_engine
from ai_platform.core.security.paths import ensure_within, safe_filename
from pydantic import Field

from .._shared.schemas import Input

ArchiveFormat = Literal["zip", "7z", "rar"]


def _archive_kind(ctx: ToolContext, ref: FileRef) -> str:
    suffix = Path(ref.filename or "").suffix.lower().lstrip(".")
    if suffix in {"zip", "7z", "rar"}:
        return suffix
    path = ctx.materialize(ref)
    if zipfile.is_zipfile(path):
        return "zip"
    raise ToolError(ErrorCode.UNSUPPORTED_FORMAT, "cannot determine archive format")


def _run(argv: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            errors="replace",
            cwd=str(cwd) if cwd else None,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(ErrorCode.ENGINE_FAILED, f"archive engine failed: {exc}") from exc


class ArchiveCreateIn(Input):
    files: list[FileRef] = Field(min_length=1)
    format: ArchiveFormat = "zip"
    output_filename: str | None = None


class ArchiveCreateOut(Input):
    entry_count: int
    format: str
    artifact: ArtifactRef


@tool(
    name="document.archive.create",
    summary="Bundle files into a ZIP, or 7z/RAR when the engine is installed.",
    inputs=ArchiveCreateIn,
    outputs=ArchiveCreateOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("archive", "compress"),
)
def create_archive(ctx: ToolContext, req: ArchiveCreateIn) -> ArchiveCreateOut:
    filename = req.output_filename or f"archive.{req.format}"
    output = ctx.temp_path(filename)
    extension = f".{req.format}"
    if output.suffix.lower() != extension:
        output = output.with_suffix(extension)

    if req.format == "zip":
        used: set[str] = set()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for ref in req.files:
                source = ctx.materialize(ref)
                name = _unique_name(
                    safe_filename(ref.filename or source.name, fallback="file"), used
                )
                archive.write(source, arcname=name)
    else:
        require_engine(req.format)
        staging = ctx.temp_path("archive-staging")
        staging.mkdir()
        used = set()
        names: list[str] = []
        for ref in req.files:
            source = ctx.materialize(ref)
            name = _unique_name(
                safe_filename(ref.filename or source.name, fallback="file"), used
            )
            shutil.copy2(source, staging / name)
            names.append(name)
        if req.format == "7z":
            argv = ["7z", "a", "-y", str(output), *names]
        else:
            argv = ["rar", "a", "-y", str(output), *names]
        proc = _run(argv, cwd=staging)
        if proc.returncode != 0 or not output.exists():
            raise ToolError(
                ErrorCode.ENGINE_FAILED,
                f"{req.format} did not produce an archive",
                details={"output": (proc.stdout + proc.stderr)[-2000:]},
            )
    mime = {
        "zip": "application/zip",
        "7z": "application/x-7z-compressed",
        "rar": "application/vnd.rar",
    }[req.format]
    artifact = ctx.emit(output, filename=output.name, mime=mime)
    return ArchiveCreateOut(
        entry_count=len(req.files), format=req.format, artifact=artifact
    )


def _unique_name(name: str, used: set[str]) -> str:
    candidate = name
    stem, suffix = Path(name).stem, Path(name).suffix
    counter = 1
    while candidate.lower() in used:
        candidate = f"{stem}-{counter}{suffix}"
        counter += 1
    used.add(candidate.lower())
    return candidate


class ArchiveEntry(Input):
    path: str
    size: int
    compressed_size: int | None = None
    is_dir: bool = False


class ArchiveListIn(Input):
    file: FileRef


class ArchiveListOut(Input):
    format: str
    entry_count: int
    total_bytes: int
    entries: list[ArchiveEntry]


@tool(
    name="document.archive.list",
    summary="List archive entries and sizes (ZIP always; 7z/RAR with the 7z engine).",
    inputs=ArchiveListIn,
    outputs=ArchiveListOut,
    engines=(),
    tags=("archive", "list"),
)
def list_archive(ctx: ToolContext, req: ArchiveListIn) -> ArchiveListOut:
    kind = _archive_kind(ctx, req.file)
    path = ctx.materialize(req.file)
    entries: list[ArchiveEntry] = []
    if kind == "zip":
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                entries.append(
                    ArchiveEntry(
                        path=info.filename,
                        size=info.file_size,
                        compressed_size=info.compress_size,
                        is_dir=info.is_dir(),
                    )
                )
    else:
        entries = _list_with_7z(path)
    total = sum(entry.size for entry in entries if not entry.is_dir)
    return ArchiveListOut(
        format=kind, entry_count=len(entries), total_bytes=total, entries=entries
    )


def _list_with_7z(path: Path) -> list[ArchiveEntry]:
    require_engine("7z")
    proc = _run(["7z", "l", "-slt", str(path)])
    if proc.returncode != 0:
        raise ToolError(
            ErrorCode.ENGINE_FAILED,
            "7z could not list the archive",
            details={"output": (proc.stdout + proc.stderr)[-2000:]},
        )
    entries: list[ArchiveEntry] = []
    for block in proc.stdout.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if " = " in line:
                key, value = line.split(" = ", 1)
                fields[key.strip()] = value.strip()
        name = fields.get("Path")
        if not name or name == str(path) or "Size" not in fields:
            continue
        try:
            size = int(fields.get("Size") or 0)
            packed = int(fields.get("Packed Size") or 0)
        except ValueError:
            continue
        entries.append(
            ArchiveEntry(
                path=name,
                size=size,
                compressed_size=packed or None,
                is_dir=fields.get("Folder") == "+",
            )
        )
    return entries


class ExtractedFile(Input):
    path: str
    size: int
    artifact: ArtifactRef


class ArchiveExtractIn(Input):
    file: FileRef
    members: list[str] | None = None
    max_entries: int = Field(default=1000, ge=1, le=10_000)
    max_total_mb: int = Field(default=512, ge=1, le=8192)


class ArchiveExtractOut(Input):
    extracted_count: int
    total_bytes: int
    files: list[ExtractedFile]


@tool(
    name="document.archive.extract",
    summary="Extract archive members into new artifacts with zip-slip and size guards.",
    inputs=ArchiveExtractIn,
    outputs=ArchiveExtractOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("archive", "extract"),
)
def extract_archive(ctx: ToolContext, req: ArchiveExtractIn) -> ArchiveExtractOut:
    kind = _archive_kind(ctx, req.file)
    path = ctx.materialize(req.file)
    base = ctx.temp_path("extracted")
    base.mkdir()

    if kind == "zip":
        _extract_zip(path, base, req.members, req.max_entries, req.max_total_mb)
    else:
        _extract_with_engine(kind, path, base)

    files: list[ExtractedFile] = []
    total = 0
    for file_path in sorted(base.rglob("*")):
        if not file_path.is_file():
            continue
        relative = file_path.relative_to(base)
        if req.members is not None and not _selected(relative, req.members):
            continue
        if len(files) >= req.max_entries:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"archive exceeds {req.max_entries} entries",
            )
        size = file_path.stat().st_size
        total += size
        if total > req.max_total_mb * 1024 * 1024:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"extracted content exceeds {req.max_total_mb} MB",
            )
        artifact = ctx.emit(file_path, filename=_flat_name(relative))
        files.append(
            ExtractedFile(path=relative.as_posix(), size=size, artifact=artifact)
        )
    if not files:
        ctx.warn("NO_MEMBERS", "no matching files were extracted")
    return ArchiveExtractOut(
        extracted_count=len(files), total_bytes=total, files=files
    )


def _selected(relative: Path, members: list[str]) -> bool:
    as_posix = relative.as_posix()
    return any(
        as_posix == member or relative.name == member for member in members
    )


def _flat_name(relative: Path) -> str:
    return safe_filename("_".join(relative.parts), fallback="file")


def _safe_relative(name: str) -> Path:
    normalized = name.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        raise ToolError(
            ErrorCode.POLICY_DENIED, f"archive member escapes the target: {name}"
        )
    parts = [safe_filename(part, fallback="_") for part in pure.parts if part not in {"", "."}]
    if not parts:
        raise ToolError(ErrorCode.INVALID_INPUT, f"invalid archive member: {name}")
    return Path(*parts)


def _extract_zip(
    path: Path,
    base: Path,
    members: list[str] | None,
    max_entries: int,
    max_total_mb: int,
) -> None:
    with zipfile.ZipFile(path) as archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if members is not None:
            infos = [
                info
                for info in infos
                if info.filename in members
                or Path(info.filename).name in members
            ]
        if len(infos) > max_entries:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"archive has {len(infos)} entries; limit is {max_entries}",
            )
        declared = sum(info.file_size for info in infos)
        if declared > max_total_mb * 1024 * 1024:
            raise ToolError(
                ErrorCode.LIMIT_EXCEEDED,
                f"archive expands to {declared} bytes; limit is {max_total_mb} MB",
            )
        for info in infos:
            relative = _safe_relative(info.filename)
            destination = ensure_within(base, base / relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("wb") as target:
                shutil.copyfileobj(source, target)


def _extract_with_engine(kind: str, path: Path, base: Path) -> None:
    if kind == "7z":
        require_engine("7z")
        proc = _run(["7z", "x", "-y", f"-o{base}", str(path)])
    else:
        from ai_platform.core.engines.protocol import status

        if status("7z").available:
            proc = _run(["7z", "x", "-y", f"-o{base}", str(path)])
        else:
            require_engine("unrar")
            proc = _run(["unrar", "x", "-o+", str(path), str(base)])
    if proc.returncode != 0:
        raise ToolError(
            ErrorCode.ENGINE_FAILED,
            f"could not extract {kind} archive",
            details={"output": (proc.stdout + proc.stderr)[-2000:]},
        )


__all__ = [
    "ArchiveCreateIn",
    "ArchiveCreateOut",
    "ArchiveEntry",
    "ArchiveExtractIn",
    "ArchiveExtractOut",
    "ArchiveListIn",
    "ArchiveListOut",
    "ExtractedFile",
    "create_archive",
    "extract_archive",
    "list_archive",
]
