from __future__ import annotations

import re
from pathlib import Path

_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name: str, *, fallback: str = "file", max_length: int = 120) -> str:
    """Turn an untrusted filename into a single safe path component."""

    candidate = Path(name or "").name
    candidate = _ILLEGAL.sub("_", candidate).strip().strip(".").strip()
    if not candidate:
        candidate = fallback
    stem, suffix = Path(candidate).stem, Path(candidate).suffix
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    if len(stem) + len(suffix) > max_length:
        stem = stem[: max(1, max_length - len(suffix))]
    return f"{stem}{suffix}" or fallback


def ensure_within(root: Path, path: Path) -> Path:
    """Resolve ``path`` and reject anything escaping ``root``."""

    root_resolved = root.resolve()
    candidate = path.resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ValueError(f"path escapes workspace: {path}")
    return candidate
