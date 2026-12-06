from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest
from ai_platform.core import ErrorCode, FileRef, ToolResult
from PIL import Image, ImageDraw


def run_ok(runner, name: str, params: dict) -> ToolResult:
    result = runner.run(name, params)
    assert result.ok, result.error
    return result


def as_input(artifact: dict) -> FileRef:
    return FileRef(
        file_id=artifact["id"],
        filename=artifact["filename"],
        mime=artifact["mime"],
        size=artifact["size"],
    )


def make_png(
    path: Path,
    size: tuple[int, int] = (64, 48),
    color: tuple[int, int, int, int] = (255, 0, 0, 255),
) -> Path:
    Image.new("RGBA", size, color).save(path)
    return path


def test_inspect_resize_crop_trim_rotate(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "base.png", (80, 60)))
    inspected = run_ok(runner, "image.inspect", {"file": source}).data
    assert inspected["width"] == 80
    assert inspected["has_alpha"] is True

    resized = run_ok(
        runner, "image.resize", {"file": source, "width": 40, "height": 30}
    ).data
    assert (resized["width"], resized["height"]) == (40, 30)

    contained = run_ok(
        runner,
        "image.resize",
        {"file": source, "width": 100, "height": 100, "fit": "contain"},
    ).data
    assert (contained["width"], contained["height"]) == (100, 100)

    cropped = run_ok(
        runner, "image.crop", {"file": source, "box": [5, 5, 25, 25]}
    ).data
    assert (cropped["width"], cropped["height"]) == (20, 20)

    canvas = Image.new("RGBA", (40, 40), (255, 255, 255, 255))
    ImageDraw.Draw(canvas).rectangle((10, 10, 29, 29), fill=(255, 0, 0, 255))
    marked = tmp_path / "marked.png"
    canvas.save(marked)
    trimmed = run_ok(runner, "image.trim", {"file": ref(marked)}).data
    assert trimmed["box"] == [10, 10, 30, 30]

    rotated = run_ok(runner, "image.rotate", {"file": source, "angle": 90}).data
    assert (rotated["width"], rotated["height"]) == (60, 80)


def test_adjust_filter_mask(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "edit.png", (60, 40)))
    adjusted = run_ok(
        runner,
        "image.adjust",
        {"file": source, "brightness": 1.5, "contrast": 1.2, "grayscale": True},
    ).data
    assert "brightness=1.5" in adjusted["applied"]
    assert "grayscale" in adjusted["applied"]

    filtered = run_ok(
        runner, "image.filter", {"file": source, "kind": "gaussian_blur", "radius": 1}
    ).data
    assert filtered["kind"] == "gaussian_blur"

    masked = run_ok(
        runner, "image.mask", {"file": source, "shape": "rounded", "radius": 8}
    ).data
    assert masked["artifact"]["mime"] == "image/png"


def test_composite_draw_watermark(runner, ref, tmp_path: Path) -> None:
    base = ref(make_png(tmp_path / "base.png", (80, 60), (10, 20, 30, 255)))
    overlay = ref(make_png(tmp_path / "overlay.png", (20, 20), (200, 100, 50, 255)))

    composited = run_ok(
        runner,
        "image.composite",
        {"base": base, "overlay": overlay, "position": "top-left", "blend": "multiply"},
    ).data
    assert (composited["x"], composited["y"]) == (0, 0)

    drawn = run_ok(
        runner,
        "image.draw",
        {
            "file": base,
            "shapes": [
                {"kind": "rectangle", "box": [5, 5, 30, 20], "fill": "#00ff00ff"},
                {"kind": "ellipse", "box": [35, 5, 55, 25], "fill": "#0000ffff"},
                {"kind": "line", "start": [0, 0], "end": [79, 59], "color": "#ffffffff"},
                {
                    "kind": "polygon",
                    "points": [[10, 40], [30, 35], [20, 55]],
                    "fill": "#ff00ffff",
                },
                {"kind": "text", "text": "Hi", "x": 5, "y": 45, "size": 12},
            ],
        },
    ).data
    assert drawn["shape_count"] == 5

    marked = run_ok(
        runner,
        "image.watermark",
        {"file": base, "text": "CONFIDENTIAL", "opacity": 0.4, "tile": True},
    )
    assert marked.data["tiled"] is True
    assert any(warning.code == "DEFAULT_FONT_USED" for warning in marked.warnings)


def test_background_tools(runner, ref, tmp_path: Path) -> None:
    green = Image.new("RGBA", (50, 50), (0, 255, 0, 255))
    ImageDraw.Draw(green).rectangle((15, 15, 34, 34), fill=(200, 20, 20, 255))
    green_path = tmp_path / "green.png"
    green.save(green_path)
    source = ref(green_path)

    keyed = run_ok(
        runner, "image.chroma_key", {"file": source, "color": "#00ff00"}
    ).data
    assert keyed["width"] == 50

    cutout = run_ok(
        runner, "image.remove_background", {"file": source, "tolerance": 20}
    ).data
    assert cutout["changed"] is True

    replaced = run_ok(
        runner,
        "image.replace_background",
        {"file": source, "key_color": "#00ff00", "background_color": "#0000ff"},
    ).data
    assert replaced["artifact"]["mime"] == "image/png"


def test_analyze_palette_hash(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "red.png", (32, 32), (255, 0, 0, 255)))
    stats = run_ok(runner, "image.analyze", {"file": source}).data
    assert stats["average_color"] == "#ff0000"
    assert stats["dominant_colors"][0] == "#ff0000"
    assert stats["transparent_ratio"] == 0.0

    palette = run_ok(runner, "image.palette", {"file": source, "colors": 4}).data
    assert palette["colors"][0] == "#ff0000"
    assert palette["artifact"]["mime"] == "image/png"

    hashes = run_ok(runner, "image.hash", {"file": source}).data["hashes"]
    assert set(hashes) == {"average", "difference"}


def test_compare(runner, ref, tmp_path: Path) -> None:
    original = ref(make_png(tmp_path / "original.png", (40, 40), (100, 100, 100, 255)))
    same = ref(make_png(tmp_path / "same.png", (40, 40), (100, 100, 100, 255)))
    different = ref(make_png(tmp_path / "diff.png", (40, 40), (100, 100, 240, 255)))

    identical = run_ok(
        runner, "image.compare", {"a": original, "b": same}
    ).data
    assert identical["rmse"] == 0.0
    assert identical["psnr"] is None
    assert identical["hash_distance"] == 0

    changed = run_ok(
        runner, "image.compare", {"a": original, "b": different}
    ).data
    assert changed["differing_ratio"] == 1.0
    assert changed["heatmap"]["mime"] == "image/png"


def test_canvas_collage_sprite(runner, ref, tmp_path: Path) -> None:
    canvas = run_ok(runner, "image.canvas", {"preset": "og"}).data
    assert (canvas["width"], canvas["height"]) == (1200, 630)

    gradient = run_ok(
        runner,
        "image.canvas",
        {"width": 64, "height": 32, "gradient": "linear", "angle": 45},
    ).data
    assert gradient["artifact"]["mime"] == "image/png"

    first = ref(make_png(tmp_path / "a.png", (16, 16), (255, 0, 0, 255)))
    second = ref(make_png(tmp_path / "b.png", (24, 8), (0, 0, 255, 255)))

    collage = run_ok(
        runner,
        "image.collage",
        {"files": [first, second], "columns": 2, "spacing": 4},
    ).data
    assert (collage["columns"], collage["rows"]) == (2, 1)
    assert collage["width"] == 24 * 2 + 4

    sprite = run_ok(
        runner, "image.sprite_sheet", {"files": [first, second]}
    ).data
    assert sprite["sheet"]["mime"] == "image/png"
    assert sprite["coordinates"]["mime"].startswith("text/plain")


def test_social_thumbnail_favicon(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "wide.png", (300, 100), (20, 120, 220, 255)))
    social = run_ok(runner, "image.social", {"file": source, "preset": "x"}).data
    assert (social["width"], social["height"]) == (1600, 900)
    assert social["artifact"]["mime"] == "image/jpeg"

    thumbs = run_ok(
        runner, "image.thumbnail", {"file": source, "sizes": [64, 128]}
    ).data["thumbs"]
    assert [thumb["size"] for thumb in thumbs] == [64, 128]
    assert all(thumb["width"] <= 64 or thumb["size"] == 128 for thumb in thumbs)

    favicon = run_ok(
        runner, "image.favicon", {"file": source, "sizes": [16, 32]}
    ).data
    assert favicon["artifact"]["mime"] == "image/x-icon"


def test_generate_is_deterministic(runner) -> None:
    params = {"kind": "plasma", "width": 48, "height": 32, "seed": 7, "cell": 8}
    first = run_ok(runner, "image.generate", params).data
    second = run_ok(runner, "image.generate", params).data
    assert first["artifact"]["sha256"] == second["artifact"]["sha256"]

    noise = run_ok(
        runner,
        "image.generate",
        {"kind": "noise", "width": 32, "height": 32, "seed": 3},
    ).data
    assert noise["artifact"]["mime"] == "image/png"


def test_optimize(runner, ref, tmp_path: Path) -> None:
    path = tmp_path / "large.png"
    Image.new("RGB", (400, 300), (120, 80, 200)).save(path)
    source = ref(path)
    optimized = run_ok(
        runner,
        "image.optimize",
        {"file": source, "max_dimension": 100, "target": "webp", "quality": 70},
    ).data
    assert optimized["target_format"] == "webp"
    assert max(optimized["width"], optimized["height"]) == 100


def test_qr_and_barcode(runner) -> None:
    qr = run_ok(
        runner,
        "image.qr",
        {"content": "https://example.com/hello", "box_size": 4, "border": 1},
    ).data
    assert qr["artifact"]["mime"] == "image/png"
    assert qr["size"] > 0

    barcode_result = run_ok(
        runner, "image.barcode", {"data": "ABC-12345", "format": "code128"}
    ).data
    assert barcode_result["format"] == "code128"
    assert barcode_result["artifact"]["mime"] == "image/png"


def test_svg_create(runner) -> None:
    created = run_ok(
        runner,
        "image.svg.create",
        {
            "width": 200,
            "height": 120,
            "background": "#ffffff",
            "elements": [
                {"kind": "rect", "x": 10, "y": 10, "width": 80, "height": 50, "fill": "#ff0000"},
                {"kind": "circle", "cx": 150, "cy": 60, "r": 30, "fill": "#0000ff"},
                {"kind": "text", "x": 20, "y": 100, "text": "SVG & <xml>", "size": 16},
            ],
        },
    ).data
    assert created["element_count"] == 3
    assert created["artifact"]["mime"] == "image/svg+xml"


@pytest.mark.skipif(shutil.which("resvg") is not None, reason="resvg is installed")
def test_svg_render_missing_engine(runner, ref, tmp_path: Path) -> None:
    svg = tmp_path / "shape.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    result = runner.run("image.svg.render", {"file": ref(svg)})
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING


@pytest.mark.skipif(
    importlib.util.find_spec("pyzbar") is not None, reason="pyzbar is installed"
)
def test_qr_decode_missing_engine(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "blank.png", (32, 32), (255, 255, 255, 255)))
    result = runner.run("image.qr_decode", {"file": source})
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING


def test_validation_errors(runner, ref, tmp_path: Path) -> None:
    source = ref(make_png(tmp_path / "source.png", (20, 20)))

    resize = runner.run("image.resize", {"file": source})
    assert resize.error is not None and resize.error.code == ErrorCode.INVALID_INPUT

    crop = runner.run("image.crop", {"file": source, "box": [0, 0, 100, 100]})
    assert crop.error is not None and crop.error.code == ErrorCode.INVALID_INPUT

    watermark = runner.run("image.watermark", {"file": source})
    assert watermark.error is not None and watermark.error.code == ErrorCode.INVALID_INPUT

    other = ref(make_png(tmp_path / "other.png", (30, 30)))
    compare = runner.run("image.compare", {"a": source, "b": other})
    assert compare.error is not None and compare.error.code == ErrorCode.INVALID_INPUT
