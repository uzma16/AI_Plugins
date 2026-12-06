from __future__ import annotations

from ai_platform.core import ErrorCode, SideEffect, ToolContext, ToolError, tool
from pydantic import Field

from .._shared.schemas import Input


class FileInfo(Input):
    id: str
    filename: str
    mime: str
    size: int


class FilesListIn(Input):
    query: str | None = None
    mime_prefix: str | None = None
    limit: int = Field(default=100, ge=1, le=1000)


class FilesListOut(Input):
    count: int
    total: int
    files: list[FileInfo]


@tool(
    name="document.files.list",
    summary="List stored artifacts, optionally filtered by filename or MIME type.",
    inputs=FilesListIn,
    outputs=FilesListOut,
    engines=(),
    tags=("files", "organise"),
)
def list_files(ctx: ToolContext, req: FilesListIn) -> FilesListOut:
    items = ctx.store.listing()
    if req.query:
        needle = req.query.lower()
        items = [item for item in items if needle in item.filename.lower()]
    if req.mime_prefix:
        items = [item for item in items if item.mime.startswith(req.mime_prefix)]
    total = len(items)
    selected = items[: req.limit]
    return FilesListOut(
        count=len(selected),
        total=total,
        files=[
            FileInfo(id=item.id, filename=item.filename, mime=item.mime, size=item.size)
            for item in selected
        ],
    )


class FilesGetIn(Input):
    file_id: str


class FilesGetOut(Input):
    file: FileInfo


@tool(
    name="document.files.get",
    summary="Look up a stored artifact's metadata by id.",
    inputs=FilesGetIn,
    outputs=FilesGetOut,
    engines=(),
    tags=("files", "organise"),
)
def get_file(ctx: ToolContext, req: FilesGetIn) -> FilesGetOut:
    stored = ctx.store.resolve(req.file_id)
    return FilesGetOut(
        file=FileInfo(
            id=stored.id,
            filename=stored.filename,
            mime=stored.mime,
            size=stored.size,
        )
    )


class FilesRenameIn(Input):
    file_id: str
    filename: str = Field(min_length=1)


class FilesRenameOut(Input):
    file: FileInfo


@tool(
    name="document.files.rename",
    summary="Rename an artifact's display filename without changing its content id.",
    inputs=FilesRenameIn,
    outputs=FilesRenameOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("files", "organise"),
)
def rename_file(ctx: ToolContext, req: FilesRenameIn) -> FilesRenameOut:
    ref = ctx.store.rename(req.file_id, req.filename)
    return FilesRenameOut(
        file=FileInfo(id=ref.id, filename=ref.filename, mime=ref.mime, size=ref.size)
    )


class FilesDeleteIn(Input):
    file_id: str
    confirm: bool = False


class FilesDeleteOut(Input):
    deleted: str


@tool(
    name="document.files.delete",
    summary="Permanently delete an artifact from the store (requires confirm=true).",
    inputs=FilesDeleteIn,
    outputs=FilesDeleteOut,
    side_effect=SideEffect.DESTRUCTIVE,
    engines=(),
    tags=("files", "organise"),
)
def delete_file(ctx: ToolContext, req: FilesDeleteIn) -> FilesDeleteOut:
    if not req.confirm:
        raise ToolError(
            ErrorCode.POLICY_DENIED,
            "deleting an artifact is permanent; pass confirm=true to proceed",
        )
    ctx.store.delete(req.file_id)
    return FilesDeleteOut(deleted=req.file_id)


__all__ = [
    "FileInfo",
    "FilesDeleteIn",
    "FilesDeleteOut",
    "FilesGetIn",
    "FilesGetOut",
    "FilesListIn",
    "FilesListOut",
    "FilesRenameIn",
    "FilesRenameOut",
    "delete_file",
    "get_file",
    "list_files",
    "rename_file",
]
