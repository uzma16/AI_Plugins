from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from ..artifacts.store import ArtifactStore
from ..artifacts.workspace import RunWorkspace
from ..config import Settings
from ..contracts.context import ToolContext
from ..contracts.errors import ErrorCode, ToolError
from ..contracts.models import Metrics
from ..contracts.result import ToolResult
from ..engines.protocol import require_engine, status
from ..registry.registry import Registry

logger = logging.getLogger("ai_platform.runner")


class Runner:
    def __init__(self, registry: Registry, settings: Settings) -> None:
        self.registry = registry
        self.settings = settings
        self.store = ArtifactStore(settings.artifacts_dir, settings)

    def run(self, name: str, params: Mapping[str, Any] | None = None) -> ToolResult:
        started = time.perf_counter()
        try:
            spec, fn = self.registry.bind(name)
        except Exception as exc:
            return ToolResult.failure(code=ErrorCode.NOT_FOUND, message=str(exc))

        try:
            request = spec.inputs.model_validate(dict(params or {}))
        except ValidationError as exc:
            return ToolResult.failure(
                code=ErrorCode.INVALID_INPUT,
                message="invalid arguments",
                duration_ms=_elapsed_ms(started),
                details={"errors": exc.errors(include_url=False)},
            )

        engine_versions: dict[str, str] = {}
        try:
            for engine in spec.engines:
                probe = require_engine(engine)
                engine_versions[engine] = probe.version or "unknown"
        except ToolError as exc:
            return ToolResult.failure(
                code=exc.code,
                message=exc.message,
                hint=exc.hint,
                duration_ms=_elapsed_ms(started),
            )

        run_id = uuid.uuid4().hex
        try:
            with RunWorkspace(self.settings.workspace_dir) as workspace:
                ctx = ToolContext(
                    run_id=run_id,
                    store=self.store,
                    workspace=workspace,
                    settings=self.settings,
                    conversions=self.registry.conversions,
                    logger=logging.getLogger(f"ai_platform.tool.{spec.name}"),
                )
                raw = fn(ctx, request)
                output = (
                    raw
                    if isinstance(raw, spec.outputs)
                    else spec.outputs.model_validate(
                        raw.model_dump() if isinstance(raw, BaseModel) else raw
                    )
                )
                return ToolResult(
                    ok=True,
                    data=output.model_dump(mode="json"),
                    artifacts=list(ctx.artifacts),
                    warnings=list(ctx.warnings),
                    metrics=Metrics(
                        duration_ms=_elapsed_ms(started),
                        engine_versions=engine_versions,
                    ),
                )
        except ToolError as exc:
            return ToolResult.failure(
                code=exc.code,
                message=exc.message,
                hint=exc.hint,
                details=exc.details,
                duration_ms=_elapsed_ms(started),
            )
        except ValidationError as exc:
            logger.exception("tool %s returned an invalid output", name)
            return ToolResult.failure(
                code=ErrorCode.INTERNAL,
                message="tool returned an invalid output",
                duration_ms=_elapsed_ms(started),
                details={"errors": exc.errors(include_url=False)},
            )
        except Exception as exc:
            logger.exception("tool %s crashed", name)
            message = (
                f"{type(exc).__name__}: {exc}" if self.settings.debug else "internal tool failure"
            )
            return ToolResult.failure(
                code=ErrorCode.INTERNAL,
                message=message,
                duration_ms=_elapsed_ms(started),
                details={"type": type(exc).__name__} if self.settings.debug else None,
            )

    def doctor(self) -> list[dict[str, Any]]:
        from ..engines.protocol import doctor

        return [
            {
                "name": item.name,
                "kind": item.kind,
                "available": item.available,
                "version": item.version,
                "hint": item.hint if not item.available else "",
            }
            for item in doctor()
        ]

    def engine_status(self, name: str) -> dict[str, Any]:
        probe = status(name)
        return {
            "name": probe.name,
            "available": probe.available,
            "version": probe.version,
            "hint": probe.hint,
        }


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
