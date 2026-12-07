from __future__ import annotations

import json
from pathlib import Path

from ai_platform.cli.main import main


def test_list_json(capsys, tmp_path: Path) -> None:
    assert main(["--home", str(tmp_path), "list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    names = {tool["name"] for tool in payload}
    assert "document.pdf.merge" in names
    assert "document.pdf.inspect" in names
    assert "image.draw" in names
    assert "image.qr" in names
    assert "document.excel.pivot" in names
    assert "document.pptx.redesign" in names
    assert "document.files.categorise" in names
    assert len(names) == 106


def test_describe_json(capsys, tmp_path: Path) -> None:
    assert main(["--home", str(tmp_path), "describe", "document.pdf.split", "--json"]) == 0
    description = json.loads(capsys.readouterr().out)
    assert description["name"] == "document.pdf.split"
    assert description["input_schema"]["properties"]["mode"]["enum"] == [
        "single",
        "ranges",
        "every_n",
    ]


def test_run_inspect_json(capsys, tmp_path: Path, fixtures) -> None:
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.inspect",
            "--file",
            str(fixtures["simple"]),
            "--json",
        ]
    )
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["data"]["info"]["page_count"] == 3


def test_run_page_range_scalar_is_text(capsys, tmp_path: Path, fixtures) -> None:
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.extract_pages",
            "--file",
            str(fixtures["simple"]),
            "--param",
            "pages=2",
            "--json",
        ]
    )
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["page_count"] == 1


def test_run_password_required(capsys, tmp_path: Path, fixtures) -> None:
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.inspect",
            "--file",
            str(fixtures["encrypted"]),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "PASSWORD_REQUIRED" in captured.err


def test_run_password_env(capsys, tmp_path: Path, fixtures, monkeypatch) -> None:
    monkeypatch.setenv("PDF_PASS", "secret")
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.inspect",
            "--file",
            str(fixtures["encrypted"]),
            "--password-env",
            "PDF_PASS",
            "--json",
        ]
    )
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["info"]["encrypted"] is True


def test_missing_password_env(capsys, tmp_path: Path, fixtures, monkeypatch) -> None:
    monkeypatch.delenv("NOT_SET_PASS", raising=False)
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.decrypt",
            "--file",
            str(fixtures["encrypted"]),
            "--password-env",
            "NOT_SET_PASS",
        ]
    )
    assert code == 2
    assert "NOT_SET_PASS" in capsys.readouterr().err


def test_unknown_tool(capsys, tmp_path: Path) -> None:
    assert main(["--home", str(tmp_path), "run", "no.such_tool"]) == 2
    assert "unknown tool" in capsys.readouterr().err


def test_missing_input_file(capsys, tmp_path: Path) -> None:
    code = main(
        [
            "--home",
            str(tmp_path),
            "run",
            "document.pdf.inspect",
            "--file",
            str(tmp_path / "missing.pdf"),
        ]
    )
    assert code == 2
    assert "input file not found" in capsys.readouterr().err


def test_ingest_and_get_roundtrip(capsys, tmp_path: Path, fixtures) -> None:
    assert main(["--home", str(tmp_path), "ingest", str(fixtures["simple"]), "--json"]) == 0
    records = json.loads(capsys.readouterr().out)
    file_id = records[0]["file_id"]
    assert len(file_id) == 64

    destination = tmp_path / "copy.pdf"
    assert main(["--home", str(tmp_path), "get", file_id, "--out", str(destination)]) == 0
    assert destination.read_bytes() == fixtures["simple"].read_bytes()


def test_catalog_out(capsys, tmp_path: Path) -> None:
    catalog_path = tmp_path / "catalog.json"
    assert main(["--home", str(tmp_path), "catalog", "--out", str(catalog_path)]) == 0
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert len(catalog["tools"]) == 106
    edges = {(edge["source"], edge["target"]) for edge in catalog["conversions"]}
    assert ("pdf", "png") in edges
    assert ("png", "pdf") in edges


def test_doctor_json(capsys, tmp_path: Path) -> None:
    assert main(["--home", str(tmp_path), "doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    by_name = {item["name"]: item for item in report}
    assert by_name["pypdf"]["available"] is True
    assert by_name["pikepdf"]["available"] is True
