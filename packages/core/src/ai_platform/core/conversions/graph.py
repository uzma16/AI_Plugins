from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Converter = Callable[[Any, Path, dict[str, Any]], Path]


@dataclass(frozen=True, slots=True)
class ConversionEdge:
    source: str
    target: str
    engine: str
    handler: Converter


class ConversionGraph:
    """Directed format graph resolved with BFS (shortest conversion path)."""

    def __init__(self) -> None:
        self._edges: dict[tuple[str, str], ConversionEdge] = {}

    def register(
        self, source: str, target: str, handler: Converter, *, engine: str = ""
    ) -> None:
        key = (source.lower(), target.lower())
        if key in self._edges:
            raise ValueError(f"conversion already registered: {source}->{target}")
        self._edges[key] = ConversionEdge(key[0], key[1], engine, handler)

    def resolve(self, source: str, target: str) -> list[ConversionEdge] | None:
        source, target = source.lower(), target.lower()
        if source == target:
            return []
        queue: deque[tuple[str, list[ConversionEdge]]] = deque([(source, [])])
        visited = {source}
        while queue:
            current, path = queue.popleft()
            if len(path) >= 4:
                continue
            for (src, dst), edge in self._edges.items():
                if src != current or dst in visited:
                    continue
                next_path = [*path, edge]
                if dst == target:
                    return next_path
                visited.add(dst)
                queue.append((dst, next_path))
        return None

    def targets(self, source: str) -> list[str]:
        return sorted({dst for (src, dst) in self._edges if src == source.lower()})

    def catalog(self) -> list[dict[str, str]]:
        return [
            {"source": e.source, "target": e.target, "engine": e.engine}
            for e in sorted(self._edges.values(), key=lambda e: (e.source, e.target))
        ]
