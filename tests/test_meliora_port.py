from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    path = ROOT / "meliora" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"meliora_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    build = _load("build")
    out = tmp_path_factory.mktemp("meliora")
    return {plan.slug: build.build(plan, out) for plan in build.PLANS.values()}


@pytest.fixture(scope="session")
def reports(built: dict[str, Path]):
    check = _load("check")
    return {slug: check.check(path, smoke=True) for slug, path in built.items()}


def test_plugin_counts(built: dict[str, Path]) -> None:
    expected = {"image": 30, "pdf": 29, "office": 31}
    for slug, folder in built.items():
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        commands = manifest["commands"]
        assert len(commands) == expected[slug]
        assert len(commands) <= 40
        assert len({command["name"] for command in commands}) == len(commands)


def test_plugin_manifest_shape(built: dict[str, Path]) -> None:
    for slug, folder in built.items():
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema"] == "meliora-plugin/v1"
        assert manifest["id"] == f"io.github.uzma16.ai-platform-{slug}"
        assert manifest["license"] == "MIT"
        assert manifest["permissions"]["network"] is False
        assert manifest["permissions"]["process"] is False
        assert manifest["python"]["lockfile"] == "requirements.lock"
        assert (folder / "README.md").is_file()
        assert (folder / "LICENSE").is_file()
        assert "--hash=sha256:" in (folder / "requirements.lock").read_text(encoding="utf-8")
        for command in manifest["commands"]:
            assert command["output"] == "json"
            assert 1 <= command["timeout_seconds"] <= 3600
            for arg in command["args"]:
                assert arg["type"] in {"string", "integer", "number", "boolean", "path"}
                assert arg["help"].strip()
                assert "password" not in arg["name"]


def test_no_program_starts_in_sources(built: dict[str, Path]) -> None:
    for folder in built.values():
        for path in (folder / "src").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "import subprocess" not in text
            assert "from subprocess" not in text


def test_checker_reports_no_errors(reports) -> None:
    for slug, report in reports.items():
        assert report.errors == [], slug
        assert report.warnings == [], slug


def test_omitted_tools(built: dict[str, Path]) -> None:
    image = {
        command["name"]
        for command in json.loads(
            (built["image"] / "manifest.json").read_text(encoding="utf-8")
        )["commands"]
    }
    assert "svg-render" not in image
    pdf = {
        command["name"]
        for command in json.loads(
            (built["pdf"] / "manifest.json").read_text(encoding="utf-8")
        )["commands"]
    }
    assert not {"validate", "ocr", "encrypt"} & pdf
    office = {
        command["name"]
        for command in json.loads(
            (built["office"] / "manifest.json").read_text(encoding="utf-8")
        )["commands"]
    }
    assert not {"convert", "archive-create", "files-list", "ocr"} & office


def _run(
    folder: Path, module: str, function: str, args: list[str]
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(folder / "src")
    env["MELIORA_PLUGIN_DATA"] = str(folder / "data")
    code = f"import sys; from {module} import {function}; sys.exit({function}(sys.argv[1:]))"
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=str(folder),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def test_adapter_rejects_bad_arguments(built: dict[str, Path]) -> None:
    folder = built["image"]
    proc = _run(
        folder,
        "meliora_image.cli",
        "resize",
        ["--path", str(folder / "missing.png"), "--percent", "half"],
    )
    assert proc.returncode == 2
    assert proc.stdout == ""

    proc = _run(
        folder,
        "meliora_image.cli",
        "resize",
        ["--path", str(folder / "missing.png"), "--bogus", "1"],
    )
    assert proc.returncode == 2

    proc = _run(folder, "meliora_image.cli", "resize", ["--percent", "50"])
    assert proc.returncode == 2
    assert proc.stdout == ""
