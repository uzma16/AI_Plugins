from __future__ import annotations


class PageRangeError(ValueError):
    """Raised when a page specification is malformed or out of bounds."""


def _total(total: int) -> int:
    if total < 1:
        raise PageRangeError("document has no pages")
    return total


def parse_pages(spec: str, total: int, *, require_unique: bool = False) -> list[int]:
    """Parse a 1-based page spec into 0-based indices.

    Accepts: ``all``, ``3``, ``1-5``, ``4-``, ``-3`` and comma-separated combinations.
    """

    total = _total(total)
    raw = (spec or "all").strip().lower()
    if raw in {"", "all", "*"}:
        pages = list(range(total))
    else:
        pages = []
        for part in raw.split(","):
            chunk = part.strip()
            if not chunk:
                continue
            try:
                if chunk.startswith("-"):
                    start, end = 1, int(chunk[1:])
                elif chunk.endswith("-"):
                    start, end = int(chunk[:-1]), total
                elif "-" in chunk:
                    left, right = chunk.split("-", 1)
                    start, end = int(left), int(right)
                else:
                    start = end = int(chunk)
            except ValueError as exc:
                raise PageRangeError(f"invalid page specification: '{chunk}'") from exc
            if start < 1 or end > total or start > end:
                raise PageRangeError(
                    f"page range '{chunk}' is outside 1-{total}"
                )
            pages.extend(range(start - 1, end))
        if not pages:
            raise PageRangeError("page specification produced no pages")

    if require_unique and len(set(pages)) != len(pages):
        raise PageRangeError("pages must not repeat")
    return pages


def parse_groups(spec: str, total: int) -> list[list[int]]:
    """Split a spec into independent groups, e.g. ``1-2,5,7-`` -> three outputs."""

    total = _total(total)
    raw = (spec or "").strip()
    if not raw:
        return [[i] for i in range(total)]
    return [parse_pages(part, total) for part in raw.split(",") if part.strip()]


def parse_permutation(order: str, total: int) -> list[int]:
    pages = parse_pages(order, total, require_unique=True)
    if sorted(pages) != list(range(total)):
        raise PageRangeError(f"order must list every page from 1 to {total} exactly once")
    return pages
