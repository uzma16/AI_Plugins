from __future__ import annotations

from pathlib import Path

import pytest
from ai_platform.core import ErrorCode, FileRef, ToolResult
from ai_platform.core.engines.protocol import status
from pypdf import PdfReader

SECRET_PASSWORD = "secret"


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


def page_count(runner, artifact: dict) -> int:
    return len(PdfReader(str(runner.store.resolve(artifact["id"]).path)).pages)


def test_inspect_simple(runner, ref, fixtures) -> None:
    data = run_ok(runner, "document.pdf.inspect", {"file": ref(fixtures["simple"])}).data
    info = data["info"]
    assert info["page_count"] == 3
    assert info["encrypted"] is False
    assert info["metadata"]["title"] == "Fixture Document"


def test_inspect_encrypted_requires_password(runner, ref, fixtures) -> None:
    locked = ref(fixtures["encrypted"])
    missing = runner.run("document.pdf.inspect", {"file": locked})
    assert missing.error is not None
    assert missing.error.code == ErrorCode.PASSWORD_REQUIRED

    wrong = runner.run("document.pdf.inspect", {"file": locked, "password": "nope"})
    assert wrong.error is not None
    assert wrong.error.code == ErrorCode.WRONG_PASSWORD

    opened = run_ok(
        runner, "document.pdf.inspect", {"file": locked, "password": SECRET_PASSWORD}
    )
    assert opened.data["info"]["encrypted"] is True


def test_extract_text(runner, ref, fixtures) -> None:
    result = run_ok(
        runner,
        "document.pdf.extract_text",
        {"file": ref(fixtures["simple"]), "as_file": True},
    )
    assert "Alpha marker page 1" in result.data["text"]
    assert result.data["artifact"]["filename"].endswith(".txt")
    stored = runner.store.resolve(result.data["artifact"]["id"])
    assert "Alpha marker page 2" in stored.path.read_text(encoding="utf-8")


def test_extract_tables(runner, ref, fixtures) -> None:
    result = run_ok(runner, "document.pdf.extract_tables", {"file": ref(fixtures["table"])})
    assert result.data["table_count"] >= 1
    rows = result.data["tables"][0]["rows"]
    assert any("Widget" in cell for row in rows for cell in row)
    csv_path = runner.store.resolve(result.data["tables"][0]["artifact"]["id"]).path
    assert "Widget" in csv_path.read_text(encoding="utf-8")


def test_extract_images(runner, ref, fixtures) -> None:
    result = run_ok(runner, "document.pdf.extract_images", {"file": ref(fixtures["scanned"])})
    assert result.data["image_count"] >= 1
    artifact = result.data["images"][0]["artifact"]
    assert runner.store.resolve(artifact["id"]).path.read_bytes()[:4] == b"\x89PNG"


def test_merge_split_rotate_reorder_delete(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])

    merged = run_ok(runner, "document.pdf.merge", {"files": [simple, simple]}).data
    assert merged["page_count"] == 6
    assert page_count(runner, merged["artifact"]) == 6

    split = run_ok(
        runner, "document.pdf.split", {"file": simple, "mode": "every_n", "every_n": 2}
    ).data
    assert split["part_count"] == 2
    assert [part["page_count"] for part in split["parts"]] == [2, 1]

    rotated = run_ok(runner, "document.pdf.rotate", {"file": simple, "angle": 90}).data
    rotated_path = runner.store.resolve(rotated["artifact"]["id"]).path
    assert reader_rotation(rotated_path) == 90

    reordered = run_ok(
        runner,
        "document.pdf.reorder",
        {"file": simple, "order": "3,1,2"},
    ).data
    assert reordered["order"] == [3, 1, 2]
    assert page_count(runner, reordered["artifact"]) == 3

    deleted = run_ok(
        runner, "document.pdf.delete_pages", {"file": simple, "pages": "2"}
    ).data
    assert deleted["remaining_count"] == 2

    extracted = run_ok(
        runner, "document.pdf.extract_pages", {"file": simple, "pages": "2-3"}
    ).data
    assert extracted["page_count"] == 2


def reader_rotation(path: Path) -> int:
    page = PdfReader(str(path)).pages[0]
    return int(page.get("/Rotate", 0))


def test_watermark_annotate_edit_and_links(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])

    marked = run_ok(
        runner,
        "document.pdf.watermark",
        {"file": simple, "text": "DRAFT", "opacity": 0.3},
    ).data
    assert page_count(runner, marked["artifact"]) == 3

    annotated = run_ok(
        runner,
        "document.pdf.annotate",
        {
            "file": simple,
            "annotations": [
                {"page": 1, "type": "highlight", "rect": [72, 600, 320, 640]},
                {"page": 2, "type": "note", "rect": [72, 600, 90, 620], "text": "note"},
            ],
        },
    ).data
    assert annotated["annotation_count"] == 2

    edited = run_ok(
        runner,
        "document.pdf.edit",
        {
            "file": simple,
            "text_stamps": [
                {"page": 1, "text": "EDITED", "x": 100, "y": 100, "font_size": 24}
            ],
        },
    ).data
    assert edited["text_stamps"] == 1

    linked = run_ok(
        runner,
        "document.pdf.add_links",
        {
            "file": simple,
            "links": [{"page": 1, "url": "https://example.com", "rect": [72, 540, 300, 580]}],
        },
    ).data
    extracted = run_ok(
        runner, "document.pdf.extract_links", {"file": as_input(linked["artifact"])}
    )
    assert extracted.data["link_count"] == 1
    assert extracted.data["links"][0]["uri"] == "https://example.com"


def test_annotate_rejects_unsafe_link_scheme(runner, ref, fixtures) -> None:
    result = runner.run(
        "document.pdf.add_links",
        {
            "file": ref(fixtures["simple"]),
            "links": [{"page": 1, "url": "javascript:alert(1)", "rect": [1, 1, 20, 20]}],
        },
    )
    assert result.error is not None
    assert result.error.code == ErrorCode.INVALID_INPUT


def test_compare_identical_and_different(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])
    same = run_ok(runner, "document.pdf.compare", {"a": simple, "b": simple})
    assert same.data["identical"] is True
    assert same.data["average_similarity"] == 1.0
    assert same.data["pages_missing_in_a"] == []
    assert same.data["pages_missing_in_b"] == []

    different = run_ok(
        runner,
        "document.pdf.compare",
        {"a": simple, "b": ref(fixtures["table"])},
    )
    assert different.data["identical"] is False

    two_pages = run_ok(
        runner, "document.pdf.split", {"file": simple, "mode": "every_n", "every_n": 2}
    ).data["parts"][0]["artifact"]

    shorter = run_ok(
        runner,
        "document.pdf.compare",
        {"a": simple, "b": as_input(two_pages)},
    ).data
    assert shorter["pages_missing_in_a"] == []
    assert shorter["pages_missing_in_b"] == [3]

    longer = run_ok(
        runner,
        "document.pdf.compare",
        {"a": as_input(two_pages), "b": simple},
    ).data
    assert longer["pages_missing_in_a"] == [3]
    assert longer["pages_missing_in_b"] == []


def test_compress_lossless(runner, ref, fixtures) -> None:
    result = run_ok(runner, "document.pdf.compress", {"file": ref(fixtures["simple"])}).data
    assert result["mode"] == "lossless"
    assert result["output_bytes"] <= result["original_bytes"]
    assert page_count(runner, result["artifact"]) == 3


def test_render_pages(runner, ref, fixtures) -> None:
    result = run_ok(
        runner,
        "document.pdf.render_pages",
        {"file": ref(fixtures["simple"]), "pages": "1", "dpi": 72},
    ).data
    artifact = result["images"][0]["artifact"]
    assert artifact["mime"] == "image/png"
    assert runner.store.resolve(artifact["id"]).path.read_bytes()[:4] == b"\x89PNG"


def test_metadata_set_and_clear(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])
    set_result = run_ok(
        runner,
        "document.pdf.metadata",
        {"file": simple, "set": {"title": "Changed", "author": "Tester"}},
    ).data
    assert set_result["metadata"]["title"] == "Changed"

    cleared = run_ok(
        runner,
        "document.pdf.metadata",
        {"file": as_input(set_result["artifact"]), "clear_all": True},
    ).data
    assert cleared["metadata"]["title"] is None


def test_validate_and_bookmarks(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])
    validated = run_ok(runner, "document.pdf.validate", {"file": simple})
    assert validated.data["valid"] is True
    assert "pypdf" in validated.data["engines_used"]

    bookmarks = run_ok(runner, "document.pdf.bookmarks", {"file": simple})
    assert bookmarks.data["outline"] == []


def test_forms_create_fill_flatten(runner) -> None:
    created = run_ok(
        runner,
        "document.pdf.forms.create",
        {
            "fields": [
                {"name": "full_name", "page": 1, "x": 72, "y": 700, "width": 250},
                {"name": "agree", "type": "checkbox", "page": 1, "x": 72, "y": 660},
            ]
        },
    ).data
    assert created["field_count"] == 2
    form_file = as_input(created["artifact"])

    extracted = run_ok(runner, "document.pdf.forms.extract", {"file": form_file})
    assert {field["name"] for field in extracted.data["fields"]} == {"full_name", "agree"}

    filled = run_ok(
        runner,
        "document.pdf.forms.fill",
        {"file": form_file, "fields": {"full_name": "Jane Doe", "agree": True}, "flatten": False},
    ).data
    assert filled["flattened"] is False

    flattened = run_ok(
        runner, "document.pdf.forms.flatten", {"file": as_input(filled["artifact"])}
    ).data
    assert flattened["flattened"] is True

    after = run_ok(runner, "document.pdf.forms.extract", {"file": as_input(flattened["artifact"])})
    assert after.data["field_count"] == 0


def test_encrypt_decrypt_flow(runner, ref, fixtures) -> None:
    encrypted = run_ok(
        runner,
        "document.pdf.encrypt",
        {"file": ref(fixtures["simple"]), "user_password": "topsecret"},
    ).data
    assert encrypted["encrypted"] is True
    assert encrypted["permissions"]["modify"] is False
    locked = as_input(encrypted["artifact"])

    assert runner.run("document.pdf.inspect", {"file": locked}).error.code == (
        ErrorCode.PASSWORD_REQUIRED
    )

    unattested = runner.run(
        "document.pdf.decrypt", {"file": locked, "password": "topsecret"}
    )
    assert unattested.error.code == ErrorCode.POLICY_DENIED

    wrong = runner.run(
        "document.pdf.decrypt",
        {"file": locked, "password": "nope", "attest_authorized": True},
    )
    assert wrong.error.code == ErrorCode.WRONG_PASSWORD

    decrypted = run_ok(
        runner,
        "document.pdf.decrypt",
        {"file": locked, "password": "topsecret", "attest_authorized": True},
    )
    assert decrypted.data["was_encrypted"] is True
    clear = run_ok(
        runner, "document.pdf.inspect", {"file": as_input(decrypted.data["artifact"])}
    )
    assert clear.data["info"]["encrypted"] is False


def test_permissions_encrypted(runner, ref, fixtures) -> None:
    encrypted = run_ok(
        runner,
        "document.pdf.encrypt",
        {"file": ref(fixtures["simple"]), "user_password": "topsecret"},
    ).data
    report = run_ok(
        runner,
        "document.pdf.permissions",
        {"file": as_input(encrypted["artifact"]), "password": "topsecret"},
    ).data
    assert report["encrypted"] is True
    assert report["permissions"]["modify_other"] is False


def test_redact_rasterize_removes_text(runner, ref, fixtures) -> None:
    result = run_ok(
        runner,
        "document.pdf.redact",
        {
            "file": ref(fixtures["simple"]),
            "areas": [{"page": 1, "x": 60, "y": 680, "width": 460, "height": 30}],
        },
    )
    assert result.data["mode"] == "rasterize"
    assert any(warning.code == "PAGES_RASTERIZED" for warning in result.warnings)

    text = run_ok(
        runner, "document.pdf.extract_text", {"file": as_input(result.data["artifact"])}
    ).data["text"]
    assert "SECRET-PARAGRAPH" not in text


def test_redact_visual_keeps_text_but_warns(runner, ref, fixtures) -> None:
    result = run_ok(
        runner,
        "document.pdf.redact",
        {
            "file": ref(fixtures["simple"]),
            "mode": "visual",
            "areas": [{"page": 1, "x": 60, "y": 680, "width": 460, "height": 30}],
        },
    )
    assert any(warning.code == "VISUAL_ONLY" for warning in result.warnings)

    text = run_ok(
        runner, "document.pdf.extract_text", {"file": as_input(result.data["artifact"])}
    ).data["text"]
    assert "SECRET-PARAGRAPH" in text


def test_convert_pdf_to_txt_and_docx(runner, ref, fixtures) -> None:
    simple = ref(fixtures["simple"])
    converted = run_ok(runner, "document.convert", {"file": simple, "target": "txt"})
    assert converted.data["target_format"] == "txt"
    assert converted.data["artifact"]["mime"].startswith("text/plain")

    rebuilt = run_ok(runner, "document.convert", {"file": simple, "target": "docx"})
    assert rebuilt.data["target_format"] == "docx"
    assert any(warning.code == "PDF_TO_DOCX_REFLOW" for warning in rebuilt.warnings)
    text = run_ok(
        runner, "document.word.extract_text", {"file": as_input(rebuilt.data["artifact"])}
    ).data["text"]
    assert "Alpha marker page 1" in text


def test_convert_image_to_pdf_and_from_images(runner, ref, fixtures) -> None:
    image = ref(fixtures["image"])
    converted = run_ok(runner, "document.convert", {"file": image, "target": "pdf"})
    assert converted.data["source_format"] == "png"

    built = run_ok(runner, "document.pdf.from_images", {"files": [image]}).data
    assert built["page_count"] == 1
    assert built["artifact"]["filename"].endswith("-images.pdf")


def test_create_pdf_from_text_and_images(runner, ref, fixtures) -> None:
    created = run_ok(
        runner,
        "document.pdf.create",
        {"title": "Report", "text": "Body", "images": [ref(fixtures["image"])]},
    ).data
    assert created["page_count"] == 2
    assert created["artifact"]["filename"] == "report.pdf"


def test_ocr_reports_missing_engine(runner, ref, fixtures) -> None:
    if status("tesseract").available:
        pytest.skip("tesseract is installed; OCR would run")
    result = runner.run("document.pdf.ocr", {"file": ref(fixtures["scanned"])})
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING
