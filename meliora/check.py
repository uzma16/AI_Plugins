"""Strict local checks for a built Meliora plugin folder.

    python meliora/check.py dist/meliora/meliora-image
    python meliora/check.py dist/meliora/meliora-pdf --smoke

The real release checker lives in the Meliora repository (create-release.py).
This one encodes the same rules we can verify locally, including a source scan
for programs the sandbox would block, and an optional end-to-end smoke run.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCHEMAS = {"meliora-plugin/v1", "meliora-plugin/v2"}
CATEGORIES = {"automation", "data", "media", "utilities", "writing"}
ARG_TYPES = {"string", "integer", "number", "boolean", "path"}
READ_FOLDERS = {"downloads", "documents", "workspace"}
ID_RE = re.compile(r"^[a-z0-9]+(?:[.-][a-z0-9]+)+$")
COMMAND_RE = re.compile(r"^[a-z][a-z0-9-]*$")
FUNCTION_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
IGNORED_KEYS = ("$schema", "schema_version", "sdk", "entrypoint", "engines", "extras")


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check_manifest(plugin: Path, report: Report) -> dict[str, Any] | None:
    manifest_path = plugin / "manifest.json"
    if not manifest_path.is_file():
        report.error("manifest.json is missing")
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.error(f"manifest.json is not valid JSON: {exc}")
        return None
    if not isinstance(manifest, dict):
        report.error("manifest.json must hold an object")
        return None

    if manifest.get("schema") not in SCHEMAS:
        report.error('"schema" must be "meliora-plugin/v1" or "meliora-plugin/v2"')
    if not isinstance(manifest.get("id"), str) or not ID_RE.fullmatch(manifest["id"]):
        report.error('"id" must be lowercase reverse-domain text such as com.acme.pdf-tools')
    name = manifest.get("name")
    if not _text(name):
        report.error('"name" is required and must be non-empty text')
    summary = manifest.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        report.error('"summary" is required and must be non-empty text')
    elif len(summary) > 140:
        report.error('"summary" must be 140 characters or fewer')
    if not isinstance(manifest.get("version"), str) or not manifest["version"].strip():
        report.error('"version" is required')
    author = manifest.get("author")
    if not isinstance(author, dict) or not _text(author.get("name")):
        report.error('"author" must be an object with at least a name')
    if not _text(manifest.get("license")):
        report.error('"license" is required and must be non-empty text')

    categories = manifest.get("categories")
    if not isinstance(categories, list) or not categories:
        report.error('"categories" must list one or more categories')
    elif not all(isinstance(item, str) and item in CATEGORIES for item in categories):
        report.error(f'"categories" must be drawn from: {", ".join(sorted(CATEGORIES))}')

    python = manifest.get("python")
    if not isinstance(python, dict) or not str(python.get("requires", "")).startswith(">="):
        report.error('"python" must be an object: {"requires": ">=3.12"}')
    lockfile = python.get("lockfile") if isinstance(python, dict) else None
    if lockfile is not None and not _text(lockfile):
        report.error('"python.lockfile" must be a file name')

    commands = manifest.get("commands")
    if not isinstance(commands, list) or not commands:
        report.error('"commands" must list at least one command')
        commands = []
    elif len(commands) > 40:
        report.error(f'"commands" lists {len(commands)}; the limit is 40')

    seen_names: set[str] = set()
    seen_entries: set[tuple[str, str]] = set()
    for index, command in enumerate(commands):
        where = f"commands[{index}]"
        if not isinstance(command, dict):
            report.error(f"{where} must be an object")
            continue
        name = command.get("name")
        if not isinstance(name, str) or not COMMAND_RE.fullmatch(name):
            report.error(f"{where}.name must be lowercase words joined by dashes")
        elif name in seen_names:
            report.error(f"duplicate command name: {name}")
        else:
            seen_names.add(name)
            where = f"command {name}"
        if not _text(command.get("summary")):
            report.error(f"{where}: summary is required")
        entry = command.get("entry")
        module = entry.get("module") if isinstance(entry, dict) else None
        function = entry.get("function") if isinstance(entry, dict) else None
        if (
            not isinstance(module, str)
            or not module
            or not all(part.isidentifier() for part in module.split("."))
        ):
            report.error(f"{where}: entry.module must be a dotted module name")
        if not isinstance(function, str) or not FUNCTION_RE.fullmatch(function):
            report.error(f"{where}: entry.function must be a top-level function name")
        elif isinstance(module, str) and isinstance(function, str):
            pair = (module, function)
            if pair in seen_entries:
                report.error(f"{where}: entry {module}.{function} is used twice")
            seen_entries.add(pair)
        if command.get("output") != "json":
            report.error(f'{where}: output must be "json"')
        timeout = command.get("timeout_seconds")
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 3600:
            report.error(f"{where}: timeout_seconds must be 1 to 3600")
        args = command.get("args")
        if not isinstance(args, list):
            report.error(f"{where}: args must be a list")
            continue
        seen_args: set[str] = set()
        for position, arg in enumerate(args):
            label = f"{where}, args[{position}]"
            if not isinstance(arg, dict):
                report.error(f"{label} must be an object")
                continue
            arg_name = arg.get("name")
            if not isinstance(arg_name, str) or not COMMAND_RE.fullmatch(arg_name):
                report.error(f"{label}: name must be lowercase words joined by dashes")
            elif arg_name in seen_args:
                report.error(f"{label}: duplicate argument name {arg_name}")
            else:
                seen_args.add(arg_name)
            if arg.get("type") not in ARG_TYPES:
                report.error(f"{label}: type must be one of {', '.join(sorted(ARG_TYPES))}")
            if not _text(arg.get("help")):
                report.error(f"{label}: help is required")
            if "password" in str(arg_name).lower() or "secret" in str(arg_name).lower():
                report.error(f"{label}: passwords must not travel through arguments")
            if arg.get("type") == "boolean" and arg.get("required") is True:
                report.error(f"{label}: a boolean flag cannot be required")

    permissions = manifest.get("permissions")
    if not isinstance(permissions, dict):
        report.error('"permissions" must be an object')
        permissions = {}
    network = permissions.get("network")
    if not isinstance(network, (bool, dict)):
        report.error('"permissions.network" must be true, false or {"hosts": [...]}')
    elif isinstance(network, dict) and not isinstance(network.get("hosts"), list):
        report.error('"permissions.network.hosts" must be a list')
    filesystem = permissions.get("filesystem")
    if not isinstance(filesystem, dict):
        report.error('"permissions.filesystem" must be an object')
    else:
        for key in ("read", "write"):
            value = filesystem.get(key, [])
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                report.error(f'"permissions.filesystem.{key}" must be a list of folders')
        read = filesystem.get("read", [])
        if isinstance(read, list):
            unknown = [item for item in read if item not in READ_FOLDERS]
            if unknown:
                report.error(
                    "permissions.filesystem.read may only list downloads, documents, workspace"
                )
    if not isinstance(permissions.get("process"), bool):
        report.error('"permissions.process" must be true or false')

    compat = manifest.get("compat")
    if not isinstance(compat, dict):
        report.error('"compat" must be an object')
    else:
        platforms = compat.get("platforms")
        arch = compat.get("arch")
        if not isinstance(platforms, list) or not platforms:
            report.error('"compat.platforms" must be a non-empty list')
        if not isinstance(arch, list) or not arch:
            report.error('"compat.arch" must be a non-empty list')
    if not isinstance(manifest.get("entitlement"), dict):
        report.error('"entitlement" must be an object')

    for key in IGNORED_KEYS:
        if key in manifest:
            report.warn(f'"{key}" is ignored by Meliora')
    if "subprocess" in permissions:
        report.warn('"permissions.subprocess" is ignored; use "process"')
    return manifest


def _module_file(src: Path, module: str) -> Path | None:
    base = src.joinpath(*module.split("."))
    candidate = base.with_suffix(".py")
    if candidate.is_file():
        return candidate
    candidate = base / "__init__.py"
    return candidate if candidate.is_file() else None


def check_sources(plugin: Path, manifest: dict[str, Any], report: Report) -> None:
    src = plugin / "src"
    if not src.is_dir():
        report.error("src/ is missing")
        return
    permissions = manifest.get("permissions") or {}
    process = permissions.get("process") is True
    for path in sorted(src.rglob("*.py")):
        relative = path.relative_to(plugin).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            report.error(f"{relative}: cannot parse: {exc}")
            continue
        if not process:
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Import)
                    and any(alias.name.split(".")[0] == "subprocess" for alias in node.names)
                ) or (isinstance(node, ast.ImportFrom) and node.module == "subprocess"):
                    report.error(
                        f"{relative}: starts other programs (subprocess) but "
                        "'permissions.process' is not true"
                    )

    commands = manifest.get("commands") or []
    functions: dict[tuple[str, str], ast.AST] = {}
    for command in commands:
        entry = command.get("entry") or {}
        module = entry.get("module")
        function = entry.get("function")
        if not isinstance(module, str) or not isinstance(function, str):
            continue
        module_path = _module_file(src, module)
        if module_path is None:
            report.error(f"command {command.get('name')}: module {module} is not under src/")
            continue
        if (module, function) not in functions:
            tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
            top = {
                node.name: node
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            if function not in top:
                report.error(
                    f"command {command.get('name')}: {module}.{function} is not a "
                    "top-level function"
                )
                continue
            functions[(module, function)] = top[function]


def check_files(plugin: Path, manifest: dict[str, Any], report: Report) -> None:
    for name in ("README.md", "LICENSE"):
        path = plugin / name
        if not path.is_file() or not path.read_text(encoding="utf-8").strip():
            report.error(f"{name} is required and must not be empty")
    python = manifest.get("python") or {}
    lockfile = python.get("lockfile")
    if lockfile:
        lock = plugin / str(lockfile)
        if not lock.is_file():
            report.error(f"{lockfile} is missing")
        else:
            joined = lock.read_text(encoding="utf-8").replace("\\\n", " ")
            lines = [
                line.strip()
                for line in joined.splitlines()
                if line.strip() and not line.lstrip().startswith(("#", "-"))
            ]
            if not lines:
                report.error(f"{lockfile} lists no packages")
            missing = [line for line in lines if "--hash=sha256:" not in line]
            if missing:
                report.error(f"{lockfile} has {len(missing)} requirement(s) without a hash")


def _fixture(slug: str, folder: Path) -> Path:
    if slug == "image":
        from PIL import Image

        target = folder / "smoke.png"
        Image.new("RGB", (64, 48), "#3366cc").save(target)
        return target
    if slug == "pdf":
        from reportlab.pdfgen import canvas

        target = folder / "smoke.pdf"
        writer = canvas.Canvas(str(target))
        writer.drawString(72, 720, "Smoke test")
        writer.showPage()
        writer.save()
        return target
    from docx import Document

    target = folder / "smoke.docx"
    document = Document()
    document.add_paragraph("Smoke test")
    document.save(str(target))
    return target


SMOKE_COMMAND = {
    "image": ("resize", ["--width", "32", "--height", "32", "--output-filename", "smoke.png"]),
    "pdf": ("extract-text", ["--as-file"]),
    "office": ("word-extract-text", ["--as-file"]),
}


def check_smoke(plugin: Path, manifest: dict[str, Any], report: Report) -> None:
    slug = plugin.name.removeprefix("meliora-")
    if slug not in SMOKE_COMMAND:
        report.error(f"no smoke recipe for {slug}")
        return
    command_name, extra = SMOKE_COMMAND[slug]
    command = next(
        (item for item in manifest.get("commands", []) if item.get("name") == command_name),
        None,
    )
    if command is None:
        report.error(f"smoke command {command_name} is missing")
        return
    entry = command["entry"]
    src = plugin / "src"
    with tempfile.TemporaryDirectory(prefix="meliora-smoke-") as temp:
        folder = Path(temp)
        fixture = _fixture(slug, folder)
        data_root = folder / "data"
        data_root.mkdir()
        env = dict(os.environ)
        env["PYTHONPATH"] = str(src)
        env["MELIORA_PLUGIN_DATA"] = str(data_root)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        code = (
            f"import sys; from {entry['module']} import {entry['function']}; "
            f"sys.exit({entry['function']}(sys.argv[1:]))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code, "--path", str(fixture), *extra],
            cwd=str(plugin),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            report.error(
                f"smoke {command_name} exited {proc.returncode}: {proc.stderr.strip()[:2000]}"
            )
            return
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            report.error(f"smoke {command_name} did not print one JSON document: {exc}")
            return
        files = payload.get("files")
        if not isinstance(files, list) or not files:
            report.error(f"smoke {command_name} produced no files")
            return
        for item in files:
            path = Path(item)
            if not path.is_file() or data_root not in path.parents:
                report.error(f"smoke {command_name} output is outside the data folder: {item}")


def check(plugin: Path, *, smoke: bool = False) -> Report:
    report = Report()
    if not plugin.is_dir():
        report.error(f"{plugin} is not a folder")
        return report
    manifest = check_manifest(plugin, report)
    if manifest is not None:
        check_sources(plugin, manifest, report)
        check_files(plugin, manifest, report)
        if smoke:
            check_smoke(plugin, manifest, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="built plugin folder")
    parser.add_argument("--smoke", action="store_true", help="run one real command")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    args = parser.parse_args(argv)
    report = check(args.plugin.resolve(), smoke=args.smoke)
    for message in report.errors:
        print(f"error: {message}")
    for message in report.warnings:
        print(f"warning: {message}")
    failed = bool(report.errors) or (args.strict and bool(report.warnings))
    if failed:
        print(f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)")
        return 1
    print(f"ok: {len(report.warnings)} warning(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
