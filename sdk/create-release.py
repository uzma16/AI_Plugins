#!/usr/bin/env python3
"""Validate a plugin manifest and build a release wheel plus metadata.

Usage:
    python sdk/create-release.py --plugin plugins/document
    python sdk/create-release.py --plugin plugins/document --check
    python sdk/create-release.py --plugin plugins/document --out dist
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

SDK_ROOT = Path(__file__).resolve().parent
SCHEMA_PATH = SDK_ROOT / "manifest.schema.json"
ENTRY_GROUP = "ai_platform.plugins"


class ReleaseError(Exception):
    pass


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReleaseError(f"manifest not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"{path}: invalid JSON: {exc}") from exc


def validate_manifest(manifest: Any, schema: Any) -> None:
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(manifest), key=lambda error: list(error.path))
    if not errors:
        return
    lines = []
    for error in errors:
        location = "/".join(str(part) for part in error.path) or "(root)"
        lines.append(f"  {location}: {error.message}")
    raise ReleaseError("manifest does not match the v2 schema:\n" + "\n".join(lines))


def check_entrypoint(plugin_dir: Path, manifest: dict[str, Any]) -> None:
    pyproject = plugin_dir / "pyproject.toml"
    if not pyproject.is_file():
        raise ReleaseError(f"missing pyproject.toml: {pyproject}")
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    group = project.get("entry-points", {}).get(ENTRY_GROUP, {})
    declared = group.get(manifest["id"])
    if declared is None:
        raise ReleaseError(
            f"pyproject.toml has no [{ENTRY_GROUP}] entry named '{manifest['id']}'"
        )
    if declared != manifest["entrypoint"]:
        raise ReleaseError(
            f"entry point mismatch: manifest says '{manifest['entrypoint']}', "
            f"pyproject says '{declared}'"
        )


def check_schema_reference(plugin_dir: Path, manifest: dict[str, Any]) -> None:
    reference = manifest.get("$schema")
    if not reference or reference.startswith(("http://", "https://")):
        return
    resolved = (plugin_dir / reference).resolve()
    if resolved != SCHEMA_PATH.resolve() and not resolved.is_file():
        raise ReleaseError(f"$schema points to a missing file: {resolved}")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_wheel(plugin_dir: Path, out_dir: Path) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        raise ReleaseError("`uv` is required to build the wheel but was not found on PATH")
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ai-platform-build-") as tmp:
        command = [uv, "build", "--wheel", "--out-dir", tmp, str(plugin_dir)]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ReleaseError(
                "wheel build failed:\n" + (completed.stderr or completed.stdout).strip()
            )
        wheels = sorted(Path(tmp).glob("*.whl"))
        if len(wheels) != 1:
            raise ReleaseError(f"expected one wheel, found {len(wheels)}")
        destination = out_dir / wheels[0].name
        shutil.copy2(wheels[0], destination)
    return destination


def write_release(manifest: dict[str, Any], wheel: Path, out_dir: Path) -> Path:
    payload = {
        "id": manifest["id"],
        "name": manifest["name"],
        "version": manifest["version"],
        "built_at": datetime.now(UTC).isoformat(),
        "wheel": wheel.name,
        "sha256": sha256_of(wheel),
        "size": wheel.stat().st_size,
        "manifest": manifest,
    }
    destination = out_dir / f"{manifest['id']}-{manifest['version']}.release.json"
    destination.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a validated plugin release.")
    parser.add_argument("--plugin", required=True, metavar="DIR", help="plugin project directory")
    parser.add_argument("--out", default="dist", metavar="DIR", help="release output directory")
    parser.add_argument("--check", action="store_true", help="validate only, do not build")
    args = parser.parse_args(argv)

    plugin_dir = Path(args.plugin)
    try:
        schema = load_json(SCHEMA_PATH)
        manifest = load_json(plugin_dir / "manifest.json")
        validate_manifest(manifest, schema)
        check_schema_reference(plugin_dir, manifest)
        check_entrypoint(plugin_dir, manifest)
        print(f"ok {manifest['id']} {manifest['version']} (manifest v2)")
        if args.check:
            return 0
        out_dir = Path(args.out)
        wheel = build_wheel(plugin_dir, out_dir)
        release = write_release(manifest, wheel, out_dir)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wheel:   {wheel}")
    print(f"sha256:  {sha256_of(wheel)}")
    print(f"release: {release}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
