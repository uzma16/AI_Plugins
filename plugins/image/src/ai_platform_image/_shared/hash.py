from __future__ import annotations

import numpy as np
from PIL import Image


def _to_hex(bits: np.ndarray) -> str:
    value = 0
    for bit in bits.flatten():
        value = (value << 1) | int(bool(bit))
    digits = max(1, bits.size // 4)
    return f"{value:0{digits}x}"


def average_hash(image: Image.Image, size: int = 8) -> str:
    gray = image.convert("L").resize((size, size), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.float64)
    return _to_hex(pixels > pixels.mean())


def difference_hash(image: Image.Image, size: int = 8) -> str:
    gray = image.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.float64)
    return _to_hex(pixels[:, 1:] > pixels[:, :-1])


def hamming(left: str, right: str) -> int:
    return bin(int(left, 16) ^ int(right, 16)).count("1")


__all__ = ["average_hash", "difference_hash", "hamming"]
