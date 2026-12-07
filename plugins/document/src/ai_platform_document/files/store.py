from __future__ import annotations

from typing import Literal

from ai_platform.core import ErrorCode, SideEffect, ToolContext, ToolError, tool
from ai_platform.core.artifacts.store import StoredArtifact
from pydantic import Field

from .._shared.schemas import Input

SortKey = Literal["name", "size", "mime", "category", "id"]
Direction = Literal["asc", "desc"]


class FileInfo(Input):
    id: str
    filename: str
    mime: str
    size: int
    category: str | None = None
    tags: list[str] = Field(default_factory=list)


def _info(stored: StoredArtifact) -> FileInfo:
    return FileInfo(
        id=stored.id,
        filename=stored.filename,
        mime=stored.mime,
        size=stored.size,
        category=stored.category,
        tags=list(stored.tags),
    )


class FilesListIn(Input):
    query: str | None = None
    mime_prefix: str | None = None
    category: str | None = None
    tags: list[str] = Field(default_factory=list)
    sort: SortKey = "name"
    direction: Direction = "asc"
    limit: int = Field(default=100, ge=1, le=1000)


class FilesListOut(Input):
    count: int
    total: int
    files: list[FileInfo]


@tool(
    name="document.files.list",
    summary="List stored artifacts with search, category/tag filters and sorting.",
    inputs=FilesListIn,
    outputs=FilesListOut,
    engines=(),
    tags=("files", "organise", "search"),
)
def list_files(ctx: ToolContext, req: FilesListIn) -> FilesListOut:
    items = ctx.store.listing()
    if req.query:
        needle = req.query.lower()
        items = [
            item
            for item in items
            if needle in item.filename.lower()
            or needle in (item.category or "").lower()
            or any(needle in tag.lower() for tag in item.tags)
            or item.id.startswith(needle)
        ]
    if req.mime_prefix:
        items = [item for item in items if item.mime.startswith(req.mime_prefix)]
    if req.category is not None:
        wanted = req.category.lower()
        items = [item for item in items if (item.category or "").lower() == wanted]
    if req.tags:
        wanted_tags = {tag.lower() for tag in req.tags}
        items = [
            item
            for item in items
            if wanted_tags.issubset({tag.lower() for tag in item.tags})
        ]
    items = _sorted(items, req.sort, req.direction)
    total = len(items)
    selected = items[: req.limit]
    return FilesListOut(count=len(selected), total=total, files=[_info(item) for item in selected])


def _sort_key(item: StoredArtifact, sort: SortKey) -> str | int:
    if sort == "size":
        return item.size
    if sort == "mime":
        return item.mime
    if sort == "category":
        return (item.category or "").lower()
    if sort == "id":
        return item.id
    return item.filename.lower()


def _sorted(
    items: list[StoredArtifact], sort: SortKey, direction: Direction
) -> list[StoredArtifact]:
    return sorted(
        items, key=lambda item: _sort_key(item, sort), reverse=direction == "desc"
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
    return FilesGetOut(file=_info(ctx.store.resolve(req.file_id)))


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
    ctx.store.rename(req.file_id, req.filename)
    return FilesRenameOut(file=_info(ctx.store.resolve(req.file_id)))


class FilesCopyIn(Input):
    file_id: str
    filename: str = Field(min_length=1)


class FilesCopyOut(Input):
    source_id: str
    file: FileInfo


@tool(
    name="document.files.copy",
    summary="Duplicate an artifact entry under a new name, sharing the same stored content.",
    inputs=FilesCopyIn,
    outputs=FilesCopyOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("files", "organise", "copy"),
)
def copy_file(ctx: ToolContext, req: FilesCopyIn) -> FilesCopyOut:
    ref = ctx.store.copy(req.file_id, req.filename)
    return FilesCopyOut(source_id=req.file_id, file=_info(ctx.store.resolve(ref.id)))


class FilesMoveIn(Input):
    file_ids: list[str] = Field(min_length=1)
    category: str | None = None


class FilesMoveOut(Input):
    moved: int
    files: list[FileInfo]


@tool(
    name="document.files.move",
    summary="Move artifacts into a category (virtual folder); null moves them to the root.",
    inputs=FilesMoveIn,
    outputs=FilesMoveOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("files", "organise", "move"),
)
def move_files(ctx: ToolContext, req: FilesMoveIn) -> FilesMoveOut:
    updated = [ctx.store.set_category(file_id, req.category) for file_id in req.file_ids]
    return FilesMoveOut(moved=len(updated), files=[_info(item) for item in updated])


class FilesCategoriseIn(Input):
    file_ids: list[str] = Field(min_length=1)
    action: Literal["set", "add", "remove", "clear"] = "set"
    tags: list[str] = Field(default_factory=list)


class FilesCategoriseOut(Input):
    updated: int
    files: list[FileInfo]


@tool(
    name="document.files.categorise",
    summary="Set, add, remove or clear tags on stored artifacts.",
    inputs=FilesCategoriseIn,
    outputs=FilesCategoriseOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
    engines=(),
    tags=("files", "organise", "tags"),
)
def categorise_files(ctx: ToolContext, req: FilesCategoriseIn) -> FilesCategoriseOut:
    if req.action in {"set", "add", "remove"} and not req.tags:
        raise ToolError(ErrorCode.INVALID_INPUT, f"provide `tags` for action='{req.action}'")
    updated = [
        _retag(ctx, file_id, req.action, req.tags) for file_id in req.file_ids
    ]
    return FilesCategoriseOut(updated=len(updated), files=[_info(item) for item in updated])


def _retag(
    ctx: ToolContext, file_id: str, action: str, tags: list[str]
) -> StoredArtifact:
    existing = ctx.store.resolve(file_id)
    current = list(existing.tags)
    if action == "clear":
        return ctx.store.set_tags(file_id, [])
    if action == "set":
        return ctx.store.set_tags(file_id, tags)
    merged = {tag.lower(): tag for tag in current}
    for tag in tags:
        if action == "add":
            merged.setdefault(tag.lower(), tag)
        else:
            merged.pop(tag.lower(), None)
    return ctx.store.set_tags(file_id, list(merged.values()))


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
    "FilesCategoriseIn",
    "FilesCategoriseOut",
    "FilesCopyIn",
    "FilesCopyOut",
    "FilesDeleteIn",
    "FilesDeleteOut",
    "FilesGetIn",
    "FilesGetOut",
    "FilesListIn",
    "FilesListOut",
    "FilesMoveIn",
    "FilesMoveOut",
    "FilesRenameIn",
    "FilesRenameOut",
    "categorise_files",
    "copy_file",
    "delete_file",
    "get_file",
    "list_files",
    "move_files",
    "rename_file",
]
