from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "sdk" / "manifest.schema.json"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def validate(manifest: dict) -> None:
    Draft202012Validator(load(SCHEMA_PATH)).validate(manifest)


def entry_points(plugin_dir: Path) -> dict[str, str]:
    pyproject = tomllib.loads((plugin_dir / "pyproject.toml").read_text(encoding="utf-8"))
    return pyproject["project"]["entry-points"]["ai_platform.plugins"]


def test_document_manifest_matches_schema() -> None:
    plugin_dir = ROOT / "plugins" / "document"
    manifest = load(plugin_dir / "manifest.json")
    validate(manifest)
    assert manifest["schema_version"] == 2
    assert entry_points(plugin_dir)[manifest["id"]] == manifest["entrypoint"]
    assert (plugin_dir / manifest["$schema"]).resolve() == SCHEMA_PATH


def test_template_manifest_matches_schema() -> None:
    template = ROOT / "sdk" / "template"
    manifest = load(template / "manifest.json")
    validate(manifest)
    assert entry_points(template)[manifest["id"]] == manifest["entrypoint"]
    assert (template / manifest["$schema"]).resolve() == SCHEMA_PATH


def test_manifest_rejects_unknown_fields() -> None:
    manifest = load(ROOT / "sdk" / "template" / "manifest.json")
    manifest["surprise"] = True
    errors = list(Draft202012Validator(load(SCHEMA_PATH)).iter_errors(manifest))
    assert errors


def test_create_release_check() -> None:
    script = ROOT / "sdk" / "create-release.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--plugin", str(ROOT / "plugins" / "document"), "--check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "document 0.1.0" in completed.stdout
