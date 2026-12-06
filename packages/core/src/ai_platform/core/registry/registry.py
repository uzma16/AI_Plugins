from __future__ import annotations

import importlib.metadata
import re
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from pydantic import BaseModel

from ..contracts.context import ToolContext
from ..contracts.tool import ToolFn, ToolSpec
from ..conversions.graph import ConversionGraph, Converter

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_PLUGIN_GROUP = "ai_platform.plugins"


class RegistryError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    spec: ToolSpec
    fn: ToolFn


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._registered_fns: set[int] = set()
        self.conversions = ConversionGraph()

    @property
    def names(self) -> list[str]:
        return sorted(self._tools)

    def register(self, fn: ToolFn) -> ToolFn:
        spec = getattr(fn, "__tool_spec__", None)
        if not isinstance(spec, ToolSpec):
            raise RegistryError(f"{fn!r} is not decorated with @tool")
        if not _NAME_RE.fullmatch(spec.name):
            raise RegistryError(f"invalid tool name: {spec.name}")
        if not (isinstance(spec.inputs, type) and issubclass(spec.inputs, BaseModel)):
            raise RegistryError(f"{spec.name}: inputs must be a pydantic model")
        if not (isinstance(spec.outputs, type) and issubclass(spec.outputs, BaseModel)):
            raise RegistryError(f"{spec.name}: outputs must be a pydantic model")
        if id(fn) in self._registered_fns:
            return fn
        if spec.name in self._tools:
            raise RegistryError(f"duplicate tool name: {spec.name}")
        self._tools[spec.name] = RegisteredTool(spec=spec, fn=fn)
        self._registered_fns.add(id(fn))
        return fn

    def add_module(self, module: ModuleType) -> None:
        for value in vars(module).values():
            if hasattr(value, "__tool_spec__"):
                self.register(value)

    def add_conversion(
        self, source: str, target: str, handler: Converter, *, engine: str = ""
    ) -> None:
        self.conversions.register(source, target, handler, engine=engine)

    def get(self, name: str) -> RegisteredTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise RegistryError(f"unknown tool: {name}") from exc

    def tools(self, domain: str | None = None) -> list[ToolSpec]:
        specs = [entry.spec for entry in self._tools.values()]
        if domain:
            prefix = f"{domain}."
            specs = [spec for spec in specs if spec.name.startswith(prefix)]
        return sorted(specs, key=lambda spec: spec.name)

    def domains(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for name in self._tools:
            domain = name.split(".", 1)[0]
            counts[domain] = counts.get(domain, 0) + 1
        return dict(sorted(counts.items()))

    def load_entry_points(self) -> list[str]:
        loaded: list[str] = []
        for entry in importlib.metadata.entry_points(group=_PLUGIN_GROUP):
            target = entry.load()
            target(self)
            loaded.append(entry.name)
        return loaded

    def describe(self, name: str) -> dict[str, Any]:
        spec = self.get(name).spec
        return {
            "name": spec.name,
            "summary": spec.summary,
            "side_effect": spec.side_effect.value,
            "engines": list(spec.engines),
            "tags": list(spec.tags),
            "examples": list(spec.examples),
            "input_schema": spec.inputs.model_json_schema(),
            "output_schema": spec.outputs.model_json_schema(),
        }

    def catalog(self) -> dict[str, Any]:
        return {
            "tools": [self.describe(name) for name in self.names],
            "domains": self.domains(),
            "conversions": self.conversions.catalog(),
        }

    def run(self, name: str, params: dict[str, Any], runner: Any) -> Any:
        """Convenience passthrough used by CLI and tests."""

        return runner.run(name, params)

    def bind(self, name: str) -> tuple[ToolSpec, ToolFn]:
        entry = self.get(name)
        return entry.spec, entry.fn


def ensure_context(ctx: object) -> ToolContext:
    if not isinstance(ctx, ToolContext):
        raise TypeError("first tool argument must be ToolContext")
    return ctx
