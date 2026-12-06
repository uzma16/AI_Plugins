from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ParamSpec, TypeVar

from pydantic import BaseModel


class SideEffect(StrEnum):
    READ = "read"
    WRITE_ARTIFACT = "write_artifact"
    DESTRUCTIVE = "destructive"


ToolFn = Callable[..., Any]
P = ParamSpec("P")
R = TypeVar("R")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    summary: str
    inputs: type[BaseModel]
    outputs: type[BaseModel]
    side_effect: SideEffect = SideEffect.READ
    engines: tuple[str, ...] = ()
    timeout_s: int = 120
    tags: tuple[str, ...] = ()
    examples: tuple[dict[str, Any], ...] = ()
    fn: ToolFn = field(default=None, compare=False, repr=False)  # type: ignore[assignment]


def tool(
    *,
    name: str,
    summary: str,
    inputs: type[BaseModel],
    outputs: type[BaseModel],
    side_effect: SideEffect = SideEffect.READ,
    engines: tuple[str, ...] = (),
    timeout_s: int = 120,
    tags: tuple[str, ...] = (),
    examples: tuple[dict[str, Any], ...] = (),
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Declare a tool. The registry discovers the attached spec."""

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        spec = ToolSpec(
            name=name,
            summary=summary,
            inputs=inputs,
            outputs=outputs,
            side_effect=side_effect,
            engines=engines,
            timeout_s=timeout_s,
            tags=tags,
            examples=examples,
            fn=fn,
        )
        fn.__tool_spec__ = spec  # type: ignore[attr-defined]
        return fn

    return decorate
