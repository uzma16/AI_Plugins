from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from ai_platform.core import ErrorCode, FileRef, ToolResult
from ai_platform.core.engines.protocol import status
from pptx import Presentation
from pptx.util import Inches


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


def test_word_create_read_edit_format_compare(runner) -> None:
    created = run_ok(
        runner,
        "document.word.create",
        {
            "title": "Report",
            "headings": [{"text": "Intro", "level": 1}],
            "paragraphs": ["Hello world", "SECRET-X"],
            "table": {"headers": ["Name", "Qty"], "rows": [["Widget", "3"]]},
        },
    ).data
    assert created["paragraph_count"] >= 3
    assert created["table_count"] == 1
    word = as_input(created["artifact"])

    text = run_ok(runner, "document.word.extract_text", {"file": word}).data
    assert "Hello world" in text["text"]
    assert "Widget" in text["text"]

    edited = run_ok(
        runner,
        "document.word.edit",
        {
            "file": word,
            "replacements": [{"find": "Hello", "replace": "Goodbye"}],
            "append_paragraphs": ["Appended"],
        },
    ).data
    assert edited["replacements_applied"] >= 1
    updated = run_ok(
        runner, "document.word.extract_text", {"file": as_input(edited["artifact"])}
    ).data["text"]
    assert "Goodbye world" in updated
    assert "Appended" in updated

    formatted = run_ok(
        runner, "document.word.format", {"file": word, "font_size": 14, "bold": True}
    ).data
    assert formatted["paragraphs_styled"] >= 1

    compared = run_ok(
        runner,
        "document.word.compare",
        {"a": word, "b": as_input(edited["artifact"])},
    ).data
    assert compared["identical"] is False
    assert compared["similarity"] < 1.0


def test_excel_create_read_edit_format_formulas_summary_chart_compare(runner) -> None:
    created = run_ok(
        runner,
        "document.excel.create",
        {
            "sheets": [
                {
                    "name": "Sales",
                    "headers": ["Region", "Product", "Units"],
                    "rows": [["North", "Widget", 3], ["South", "Gadget", 7]],
                }
            ]
        },
    ).data
    xlsx = as_input(created["artifact"])

    read = run_ok(runner, "document.excel.read", {"file": xlsx}).data
    assert read["sheets"][0]["headers"] == ["Region", "Product", "Units"]
    assert read["sheets"][0]["rows"][0] == ["North", "Widget", 3]

    exported = run_ok(runner, "document.excel.read", {"file": xlsx, "as_json": True}).data
    assert exported["artifact"]["mime"] == "application/json"

    edited = run_ok(
        runner,
        "document.excel.edit",
        {
            "file": xlsx,
            "set_cells": [{"cell": "C2", "value": 10}],
            "append_rows": [{"rows": [["North", "Gadget", 2]]}],
            "add_sheet": "Extra",
        },
    ).data
    assert edited["cells_set"] == 1
    assert edited["rows_appended"] == 1
    reread = run_ok(
        runner,
        "document.excel.read",
        {"file": as_input(edited["artifact"]), "sheet": "Sales"},
    ).data
    assert reread["sheets"][0]["rows"][0][2] == 10

    formatted = run_ok(
        runner, "document.excel.format", {"file": xlsx, "column_widths": {"A": 20}}
    ).data
    assert formatted["artifact"]["mime"].endswith("spreadsheetml.sheet")

    formulas = run_ok(
        runner,
        "document.excel.formulas",
        {"file": xlsx, "cells": [{"cell": "E1", "formula": "=SUM(C2:C3)"}]},
    )
    assert any(
        warning.code == "FORMULAS_NOT_EVALUATED" for warning in formulas.warnings
    )

    summary = run_ok(
        runner,
        "document.excel.summary",
        {
            "file": xlsx,
            "group_by": "Region",
            "value_column": "Units",
            "aggregations": ["sum", "count"],
        },
    ).data
    assert {group["key"] for group in summary["groups"]} == {"North", "South"}
    assert summary["groups"][0]["values"]["sum"] == 3.0

    chart = run_ok(
        runner,
        "document.excel.chart",
        {
            "file": xlsx,
            "chart_type": "bar",
            "category_column": 1,
            "value_columns": [3],
        },
    ).data
    assert chart["chart_type"] == "bar"

    compared = run_ok(
        runner,
        "document.excel.compare",
        {"a": xlsx, "b": as_input(edited["artifact"])},
    ).data
    assert compared["identical"] is False
    assert compared["differing_cells"] >= 1
    assert compared["sheets_missing_in_a"] == ["Extra"]
    assert compared["sheets_missing_in_b"] == []


def test_powerpoint_create_edit_merge_split_compare(runner) -> None:
    created = run_ok(
        runner,
        "document.pptx.create",
        {
            "title": "Deck",
            "slides": [{"title": "Agenda", "bullets": ["One", "Two"]}],
        },
    ).data
    assert created["slide_count"] == 2
    deck = as_input(created["artifact"])

    text = run_ok(
        runner, "document.pptx.extract_text", {"file": deck, "per_slide": True}
    ).data
    assert text["slide_count"] == 2
    assert "Agenda" in text["text"]
    assert "One" in text["text"]

    edited = run_ok(
        runner,
        "document.pptx.edit",
        {
            "file": deck,
            "replacements": [{"find": "One", "replace": "Uno"}],
            "append_slides": [{"title": "Extra", "bullets": ["Three"]}],
        },
    ).data
    assert edited["slides_added"] == 1
    assert edited["slide_count"] == 3

    compared = run_ok(
        runner,
        "document.pptx.compare",
        {"a": deck, "b": as_input(edited["artifact"])},
    ).data
    assert compared["identical"] is False

    merged = run_ok(
        runner,
        "document.pptx.merge",
        {"files": [deck, as_input(edited["artifact"])]},
    ).data
    assert merged["slide_count"] == 5

    split = run_ok(
        runner,
        "document.pptx.split",
        {"file": as_input(merged["artifact"]), "groups": "1-2,3-"},
    ).data
    assert split["part_count"] == 2
    assert [part["slide_count"] for part in split["parts"]] == [2, 3]


def test_powerpoint_format_and_redesign(runner) -> None:
    created = run_ok(
        runner,
        "document.pptx.create",
        {
            "slides": [
                {"title": "Title", "bullets": ["One", "Two"]},
                {"title": "Second", "bullets": ["Three"]},
            ]
        },
    ).data
    deck = as_input(created["artifact"])

    formatted = run_ok(
        runner,
        "document.pptx.format",
        {"file": deck, "font_size": 20, "color": "#112233"},
    ).data
    assert formatted["slides_styled"] == 2
    assert formatted["paragraphs_styled"] >= 4
    assert formatted["runs_styled"] >= 4

    titles_only = run_ok(
        runner,
        "document.pptx.format",
        {"file": deck, "slides": "1", "scope": "title", "bold": True},
    ).data
    assert titles_only["slides_styled"] == 1

    invalid_colour = runner.run(
        "document.pptx.format", {"file": deck, "color": "nothex"}
    )
    assert invalid_colour.error is not None
    assert invalid_colour.error.code == ErrorCode.INVALID_INPUT

    no_style = runner.run("document.pptx.format", {"file": deck})
    assert no_style.error is not None
    assert no_style.error.code == ErrorCode.INVALID_INPUT

    redesigned = run_ok(
        runner,
        "document.pptx.redesign",
        {
            "file": deck,
            "aspect": "4:3",
            "gradient": {"start": "FFFFFF", "end": "112233", "angle": 45},
            "title_font": "Georgia",
            "body_font": "Verdana",
            "body_size": 18,
        },
    ).data
    assert redesigned["slides_restyled"] == 2
    assert redesigned["backgrounds_applied"] == 2
    assert redesigned["aspect"] == "4:3"

    stored = runner.store.resolve(redesigned["artifact"]["id"]).path
    reopened = Presentation(str(stored))
    assert reopened.slide_width == Inches(10)
    assert reopened.slides[0].background.fill.type is not None

    conflict = runner.run(
        "document.pptx.redesign",
        {
            "file": deck,
            "background": "FFFFFF",
            "gradient": {"start": "000000", "end": "FFFFFF"},
        },
    )
    assert conflict.error is not None
    assert conflict.error.code == ErrorCode.INVALID_INPUT


def test_excel_pivot_cross_tab(runner) -> None:
    created = run_ok(
        runner,
        "document.excel.create",
        {
            "sheets": [
                {
                    "name": "Sales",
                    "headers": ["Region", "Product", "Units"],
                    "rows": [
                        ["North", "Widget", 3],
                        ["North", "Gadget", 4],
                        ["South", "Widget", 7],
                    ],
                }
            ]
        },
    ).data
    xlsx = as_input(created["artifact"])

    result = run_ok(
        runner,
        "document.excel.pivot",
        {
            "file": xlsx,
            "rows": ["Region"],
            "columns": ["Product"],
            "values": [{"column": "Units", "aggregation": "sum"}],
            "include_totals": True,
        },
    )
    assert any(warning.code == "COMPUTED_PIVOT" for warning in result.warnings)
    pivot = result.data
    assert pivot["row_fields"] == ["Region"]
    assert pivot["column_fields"] == ["Product"]
    assert pivot["headers"] == ["Gadget · sum(Units)", "Widget · sum(Units)"]
    assert pivot["group_count"] == 2
    groups = {group["key"]: group["values"] for group in pivot["groups"]}
    assert groups["North"]["Widget · sum(Units)"] == 3
    assert groups["North"]["Total · sum(Units)"] == 7
    assert groups["South"]["Gadget · sum(Units)"] is None
    assert pivot["totals"]["Widget · sum(Units)"] == 10
    assert pivot["totals"]["Total · sum(Units)"] == 14

    reread = run_ok(
        runner,
        "document.excel.read",
        {"file": as_input(pivot["artifact"]), "sheet": "pivot"},
    ).data
    assert reread["sheets"][0]["headers"][0] == "Region"


def test_word_compare_reports_sections(runner) -> None:
    base = as_input(
        run_ok(
            runner,
            "document.word.create",
            {
                "headings": [
                    {"text": "Intro", "level": 1},
                    {"text": "Methods", "level": 1},
                ],
                "paragraphs": ["alpha"],
            },
        ).data["artifact"]
    )
    other = as_input(
        run_ok(
            runner,
            "document.word.create",
            {
                "headings": [
                    {"text": "Intro", "level": 1},
                    {"text": "Results", "level": 1},
                ],
                "paragraphs": ["beta"],
            },
        ).data["artifact"]
    )

    compared = run_ok(runner, "document.word.compare", {"a": base, "b": other}).data
    assert compared["sections_a"] == 2
    assert compared["sections_b"] == 2
    assert compared["missing_in_a"] == ["Results"]
    assert compared["missing_in_b"] == ["Methods"]

    revised = as_input(
        run_ok(
            runner,
            "document.word.create",
            {
                "headings": [
                    {"text": "Intro", "level": 1},
                    {"text": "Methods", "level": 1},
                ],
                "paragraphs": ["gamma"],
            },
        ).data["artifact"]
    )
    changed = run_ok(runner, "document.word.compare", {"a": base, "b": revised}).data
    assert changed["missing_in_a"] == []
    assert changed["missing_in_b"] == []
    assert [item["section"] for item in changed["changed_sections"]] == ["Methods"]



def test_office_metadata_read_set_clear(runner, ref, fixtures) -> None:
    formats = {"report": "docx", "data": "xlsx", "deck": "pptx"}
    for key, expected in formats.items():
        read = run_ok(
            runner, "document.office.metadata", {"file": ref(fixtures[key])}
        ).data
        assert read["format"] == expected

    docx = ref(fixtures["report"])
    updated = run_ok(
        runner,
        "document.office.metadata",
        {"file": docx, "action": "set", "fields": {"title": "New", "author": "Tester"}},
    ).data
    assert updated["metadata"]["title"] == "New"
    assert updated["metadata"]["author"] == "Tester"

    cleared = run_ok(
        runner,
        "document.office.metadata",
        {"file": as_input(updated["artifact"]), "action": "clear"},
    ).data
    assert cleared["metadata"]["title"] in (None, "")


def test_csv_read_create_edit_clean_convert(runner, ref, fixtures) -> None:
    people = ref(fixtures["people"])

    read = run_ok(runner, "document.csv.read", {"file": people}).data
    assert read["headers"] == ["name", "age", "city"]
    assert read["row_count"] == 3

    created = run_ok(
        runner,
        "document.csv.create",
        {"headers": ["a", "b"], "rows": [["1", "2"]]},
    ).data
    assert created["row_count"] == 1

    edited = run_ok(
        runner,
        "document.csv.edit",
        {
            "file": people,
            "rename_columns": {"age": "years"},
            "drop_columns": ["city"],
            "add_column": {"name": "active", "value": "yes"},
            "replace_find": "Alice",
            "replace_with": "Alicia",
            "append_rows": [["Zoe", "40", "yes"]],
        },
    ).data
    assert edited["dropped_columns"] == ["city"]
    assert edited["added_column"] == "active"
    assert edited["replacements_applied"] == 2

    cleaned = run_ok(
        runner,
        "document.csv.clean",
        {"file": people, "dedupe": True, "fill_missing": "0"},
    ).data
    assert cleaned["rows_in"] == 3
    assert cleaned["rows_out"] == 2

    as_json = run_ok(
        runner, "document.csv.convert", {"file": people, "to": "json"}
    ).data
    payload = json.loads(
        runner.store.resolve(as_json["artifact"]["id"]).path.read_text(encoding="utf-8")
    )
    assert isinstance(payload, list)
    assert payload[0]["name"] == "Alice"

    as_tsv = run_ok(
        runner, "document.csv.convert", {"file": people, "to": "tsv"}
    ).data
    assert as_tsv["artifact"]["mime"] == "text/tab-separated-values"


def test_text_transform(runner) -> None:
    result = run_ok(
        runner,
        "document.text.transform",
        {
            "text": "b\na\nb\n",
            "operations": [
                {"op": "dedupe_lines"},
                {"op": "sort_lines"},
                {"op": "upper"},
            ],
        },
    ).data
    assert result["text"] == "A\nB"


def test_archive_create_list_extract(runner, ref, fixtures) -> None:
    bundle = ref(fixtures["bundle"])

    listing = run_ok(runner, "document.archive.list", {"file": bundle}).data
    assert listing["format"] == "zip"
    assert listing["entry_count"] == 2

    extracted = run_ok(runner, "document.archive.extract", {"file": bundle}).data
    assert extracted["extracted_count"] == 2
    assert {item["path"] for item in extracted["files"]} == {"image.png", "people.csv"}

    created = run_ok(
        runner,
        "document.archive.create",
        {"files": [ref(fixtures["people"]), ref(fixtures["image"])]},
    ).data
    assert created["format"] == "zip"
    assert created["entry_count"] == 2


def test_archive_rejects_zip_slip(runner, ref, tmp_path: Path) -> None:
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../escape.txt", "escaped")
    result = runner.run("document.archive.extract", {"file": ref(evil)})
    assert result.error is not None
    assert result.error.code == ErrorCode.POLICY_DENIED


def test_files_list_rename_delete(runner, ref, fixtures) -> None:
    ref(fixtures["people"])

    listed = run_ok(runner, "document.files.list", {}).data
    assert listed["count"] >= 1
    first = listed["files"][0]

    fetched = run_ok(runner, "document.files.get", {"file_id": first["id"]}).data
    assert fetched["file"]["id"] == first["id"]

    renamed = run_ok(
        runner,
        "document.files.rename",
        {"file_id": first["id"], "filename": "renamed.bin"},
    ).data
    assert renamed["file"]["filename"] == "renamed.bin"

    denied = runner.run("document.files.delete", {"file_id": first["id"]})
    assert denied.error is not None
    assert denied.error.code == ErrorCode.POLICY_DENIED

    deleted = run_ok(
        runner, "document.files.delete", {"file_id": first["id"], "confirm": True}
    ).data
    assert deleted["deleted"] == first["id"]

    missing = runner.run("document.files.get", {"file_id": first["id"]})
    assert missing.error is not None
    assert missing.error.code == ErrorCode.NOT_FOUND


def test_files_copy_move_categorise_and_search(runner, ref, fixtures) -> None:
    people = ref(fixtures["people"])
    image = ref(fixtures["image"])

    copied = run_ok(
        runner,
        "document.files.copy",
        {"file_id": people.file_id, "filename": "people-copy.csv"},
    ).data
    assert copied["file"]["filename"] == "people-copy.csv"
    assert copied["file"]["id"] != people.file_id
    assert (
        runner.store.resolve(copied["file"]["id"]).path.read_bytes()
        == fixtures["people"].read_bytes()
    )

    moved = run_ok(
        runner,
        "document.files.move",
        {"file_ids": [copied["file"]["id"]], "category": "contact-lists"},
    ).data
    assert moved["files"][0]["category"] == "contact-lists"

    tagged = run_ok(
        runner,
        "document.files.categorise",
        {"file_ids": [image.file_id], "action": "add", "tags": ["photo", "raw"]},
    ).data
    assert set(tagged["files"][0]["tags"]) == {"photo", "raw"}

    extended = run_ok(
        runner,
        "document.files.categorise",
        {"file_ids": [image.file_id], "action": "add", "tags": ["photo", "portrait"]},
    ).data
    assert set(extended["files"][0]["tags"]) == {"photo", "raw", "portrait"}

    removed = run_ok(
        runner,
        "document.files.categorise",
        {"file_ids": [image.file_id], "action": "remove", "tags": ["raw"]},
    ).data
    assert set(removed["files"][0]["tags"]) == {"photo", "portrait"}

    found = run_ok(
        runner,
        "document.files.list",
        {"query": "contact", "category": "contact-lists"},
    ).data
    assert found["total"] == 1
    assert found["files"][0]["filename"] == "people-copy.csv"

    by_tag = run_ok(runner, "document.files.list", {"tags": ["portrait"]}).data
    assert {item["id"] for item in by_tag["files"]} == {image.file_id}

    sorted_desc = run_ok(
        runner, "document.files.list", {"sort": "size", "direction": "desc"}
    ).data
    sizes = [item["size"] for item in sorted_desc["files"]]
    assert sizes == sorted(sizes, reverse=True)

    missing_tags = runner.run(
        "document.files.categorise", {"file_ids": [image.file_id], "action": "set"}
    )
    assert missing_tags.error is not None
    assert missing_tags.error.code == ErrorCode.INVALID_INPUT


def test_archive_rar_reports_missing_engine(runner, ref, fixtures) -> None:
    if status("rar").available:
        pytest.skip("rar is installed; RAR creation would run")
    result = runner.run(
        "document.archive.create",
        {"files": [ref(fixtures["people"])], "format": "rar"},
    )
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING


def test_image_convert_and_metadata(runner, ref, fixtures) -> None:
    image = ref(fixtures["image"])

    jpg = run_ok(
        runner, "document.image.convert", {"file": image, "target": "jpg"}
    ).data
    assert jpg["target_format"] == "jpg"
    assert jpg["artifact"]["mime"] == "image/jpeg"

    bmp = run_ok(
        runner, "document.image.convert", {"file": image, "target": "bmp"}
    ).data
    assert bmp["artifact"]["mime"] == "image/bmp"

    photo = ref(fixtures["photo"])
    metadata = run_ok(runner, "document.image.metadata", {"file": photo}).data
    assert metadata["exif"].get("Artist") == "Fixture Artist"

    updated = run_ok(
        runner,
        "document.image.metadata",
        {"file": photo, "action": "set", "fields": {"Artist": "New Artist"}},
    ).data
    assert updated["exif"].get("Artist") == "New Artist"

    cleared = run_ok(
        runner,
        "document.image.metadata",
        {"file": as_input(updated["artifact"]), "action": "clear"},
    ).data
    assert "Artist" not in cleared["exif"]


def test_image_ocr_reports_missing_engine(runner, ref, fixtures) -> None:
    if status("tesseract").available:
        pytest.skip("tesseract is installed; OCR would run")
    result = runner.run("document.image.ocr", {"file": ref(fixtures["image"])})
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING


def test_convert_office_and_image_formats(runner, ref, fixtures) -> None:
    docx = run_ok(
        runner, "document.convert", {"file": ref(fixtures["report"]), "target": "txt"}
    ).data
    assert docx["target_format"] == "txt"
    assert "Alpha marker paragraph" in (
        runner.store.resolve(docx["artifact"]["id"]).path.read_text(encoding="utf-8")
    )

    xlsx = run_ok(
        runner, "document.convert", {"file": ref(fixtures["data"]), "target": "csv"}
    ).data
    assert xlsx["artifact"]["mime"] == "text/csv"

    pptx = run_ok(
        runner, "document.convert", {"file": ref(fixtures["deck"]), "target": "txt"}
    ).data
    assert pptx["target_format"] == "txt"

    image = run_ok(
        runner, "document.convert", {"file": ref(fixtures["image"]), "target": "jpg"}
    ).data
    assert image["target_format"] == "jpg"


def test_office_to_pdf_reports_missing_engine(runner, ref, fixtures) -> None:
    if status("soffice").available:
        pytest.skip("LibreOffice is installed; conversion would run")
    result = runner.run(
        "document.convert", {"file": ref(fixtures["report"]), "target": "pdf"}
    )
    assert result.error is not None
    assert result.error.code == ErrorCode.ENGINE_MISSING
