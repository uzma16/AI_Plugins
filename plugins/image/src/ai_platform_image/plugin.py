from __future__ import annotations

from ai_platform.core.registry.registry import Registry

from . import analyze, background, design, edit, generate, manage

_MODULES = (manage, edit, background, analyze, design, generate)


def register(registry: Registry) -> None:
    for module in _MODULES:
        registry.add_module(module)
