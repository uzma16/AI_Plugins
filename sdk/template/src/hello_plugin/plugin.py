from __future__ import annotations

from ai_platform.core import SideEffect, ToolContext, tool
from ai_platform.core.registry.registry import Registry
from pydantic import BaseModel, ConfigDict


class GreetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "world"


class GreetOut(BaseModel):
    message: str


@tool(
    name="hello.greet",
    summary="Return a greeting.",
    inputs=GreetIn,
    outputs=GreetOut,
    side_effect=SideEffect.READ,
    tags=("hello",),
)
def greet(ctx: ToolContext, req: GreetIn) -> GreetOut:
    ctx.progress(1.0, "greeting")
    return GreetOut(message=f"Hello, {req.name}!")


def register(registry: Registry) -> None:
    registry.register(greet)
