from __future__ import annotations

from pathlib import Path

import pytest
from ai_platform.core import (
    ArtifactRef,
    ErrorCode,
    FileRef,
    SideEffect,
    ToolContext,
    ToolError,
    tool,
)
from ai_platform.core.contracts.models import ToolErrorInfo
from ai_platform.core.page_range import PageRangeError, parse_groups, parse_pages
from ai_platform.core.registry.registry import Registry, RegistryError
from ai_platform.core.security.paths import safe_filename
from pydantic import BaseModel, ValidationError


def test_parse_pages_forms() -> None:
    assert parse_pages("all", 5) == [0, 1, 2, 3, 4]
    assert parse_pages("1-3,5", 5) == [0, 1, 2, 4]
    assert parse_pages("4-", 5) == [3, 4]
    assert parse_pages("-2", 5) == [0, 1]
    assert parse_pages("2", 5) == [1]
    assert parse_groups("1-2,5", 6) == [[0, 1], [4]]


@pytest.mark.parametrize("spec", ["0", "6", "3-2", "x"])
def test_parse_pages_rejects_invalid(spec: str) -> None:
    with pytest.raises(PageRangeError):
        parse_pages(spec, 5)


def test_parse_pages_rejects_duplicates() -> None:
    with pytest.raises(PageRangeError):
        parse_pages("1,1", 5, require_unique=True)


def test_safe_filename() -> None:
    assert safe_filename("a:b?.pdf") == "b_.pdf"
    assert safe_filename("CON") == "_CON"
    assert safe_filename("...") == "file"
    assert safe_filename("my file.pdf") == "my file.pdf"


def test_store_deduplicates(tmp_path: Path, runner, fixtures) -> None:
    first = runner.store.ingest(fixtures["simple"])
    second = runner.store.ingest(fixtures["simple"])
    assert first.id == second.id
    stored = runner.store.resolve(first.id)
    assert stored.path.exists()
    assert stored.filename == "simple.pdf"


def test_store_rejects_bad_ids(runner) -> None:
    with pytest.raises(ToolError) as caught:
        runner.store.resolve("not-a-digest")
    assert caught.value.code == ErrorCode.NOT_FOUND


def test_registry_rejects_unnamespaced_tool() -> None:
    class In(BaseModel):
        pass

    class Out(BaseModel):
        pass

    @tool(name="nodot", summary="bad", inputs=In, outputs=Out)
    def bad(ctx: ToolContext, req: In) -> Out:  # pragma: no cover - never called
        return Out()

    with pytest.raises(RegistryError):
        Registry().register(bad)


class EchoIn(BaseModel):
    text: str


class EchoOut(BaseModel):
    length: int
    artifact: ArtifactRef


@tool(
    name="test.echo",
    summary="Echo text into an artifact.",
    inputs=EchoIn,
    outputs=EchoOut,
    side_effect=SideEffect.WRITE_ARTIFACT,
)
def echo(ctx: ToolContext, req: EchoIn) -> EchoOut:
    artifact = ctx.emit_text(req.text, filename="echo.txt")
    return EchoOut(length=len(req.text), artifact=artifact)


def test_runner_emits_artifacts(settings) -> None:
    from ai_platform.core.execution.runner import Runner

    registry = Registry()
    registry.register(echo)
    runner = Runner(registry, settings)
    result = runner.run("test.echo", {"text": "hello artifacts"})
    assert result.ok, result.error
    assert result.data["length"] == 15
    artifact_ref = result.artifacts[0]
    stored = runner.store.resolve(artifact_ref.id)
    assert stored.path.read_text(encoding="utf-8") == "hello artifacts"


def test_runner_unknown_tool(runner) -> None:
    result = runner.run("does.not_exist", {})
    assert not result.ok
    assert result.error is not None
    assert result.error.code == ErrorCode.NOT_FOUND


def test_runner_invalid_input(runner) -> None:
    result = runner.run("document.pdf.inspect", {})
    assert not result.ok
    assert result.error is not None
    assert result.error.code == ErrorCode.INVALID_INPUT
    assert result.error.details


def test_tool_error_envelope_is_serializable() -> None:
    info = ToolErrorInfo(code=ErrorCode.LIMIT_EXCEEDED, message="too big", hint="shrink it")
    assert info.model_dump()["code"] == "LIMIT_EXCEEDED"


def test_file_ref_is_frozen() -> None:
    file_ref = FileRef(file_id="a" * 64, filename="x.pdf")
    with pytest.raises(ValidationError):
        file_ref.filename = "y.pdf"  # type: ignore[misc]
