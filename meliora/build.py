"""Assemble Meliora plugin folders from the workspace packages and plugins.

Run from the repository root:

    python meliora/build.py               # all three plugins into dist/meliora
    python meliora/build.py --only image  # one plugin

Each folder is self-contained: Meliora puts only ``src/`` on the import path,
so the core and media packages are copied in and every command gets its own
top-level function in ``cli.py``.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent
CORE_SRC = ROOT / "packages" / "core" / "src" / "ai_platform"
MEDIA_SRC = ROOT / "packages" / "media" / "src" / "ai_platform" / "media"
IMAGE_SRC = ROOT / "plugins" / "image" / "src" / "ai_platform_image"
DOC_SRC = ROOT / "plugins" / "document" / "src" / "ai_platform_document"
ADAPTER_TEMPLATE = ROOT / "meliora" / "adapter.py"
LICENSE_FILE = ROOT / "LICENSE"

VERSION = "0.1.0"
AUTHOR = "uzma16"
LOCK_PACKAGE = {
    "image": "ai-platform-plugin-image",
    "pdf": "ai-platform-plugin-document",
    "office": "ai-platform-plugin-document",
}


@dataclass(frozen=True)
class Plan:
    slug: str
    name: str
    summary: str
    categories: tuple[str, ...]
    package: str
    prefix: str
    modules: tuple[str, ...]
    excluded: tuple[str, ...] = ()
    omissions: tuple[str, ...] = ()


PLANS: dict[str, Plan] = {
    "image": Plan(
        slug="image",
        name="Image & Graphics",
        summary="Inspect, transform, generate and analyse images on this computer.",
        categories=("media", "utilities"),
        package="ai_platform_image",
        prefix="image.",
        modules=("manage", "edit", "background", "analyze", "design", "generate"),
        excluded=("image.svg.render",),
        omissions=(
            "`image.svg.render` is omitted: rasterising SVG starts the external `resvg` program.",
        ),
    ),
    "pdf": Plan(
        slug="pdf",
        name="PDF Toolkit",
        summary="Read, edit, convert, secure and assemble PDF documents locally.",
        categories=("utilities",),
        package="ai_platform_document",
        prefix="document.pdf.",
        modules=(
            "pdf.compare",
            "pdf.convert",
            "pdf.create",
            "pdf.edit",
            "pdf.extract",
            "pdf.forms",
            "pdf.inspect",
            "pdf.links",
            "pdf.mark",
            "pdf.optimize",
            "pdf.pages",
            "pdf.security",
        ),
        excluded=(
            "document.pdf.validate",
            "document.pdf.ocr",
            "document.pdf.encrypt",
            "document.convert",
        ),
        omissions=(
            "`document.pdf.validate` is omitted: its qpdf check starts another program.",
            "`document.pdf.ocr` is omitted: it needs Tesseract outside the plugin PATH.",
            "`document.pdf.encrypt` is omitted: Meliora arguments are visible to other "
            "processes, so passwords are never accepted.",
            "Encrypted PDFs cannot be opened through this plugin; commands that accept an "
            "optional password work on unencrypted files only.",
        ),
    ),
    "office": Plan(
        slug="office",
        name="Office Documents",
        summary="Read and edit Word, Excel, PowerPoint, CSV, text and image files locally.",
        categories=("utilities",),
        package="ai_platform_document",
        prefix="document.",
        modules=(
            "office.word",
            "office.excel",
            "office.powerpoint",
            "office.metadata",
            "data.csv_text",
            "files.image",
        ),
        excluded=("document.image.ocr",),
        omissions=(
            "`document.convert` is omitted: office conversion needs LibreOffice.",
            "`document.archive.*` is omitted: archives need 7-Zip or UnRAR.",
            "`document.files.*` is omitted: they manage a persistent store this adapter "
            "does not keep.",
            "`document.image.ocr` is omitted: it needs Tesseract outside the plugin PATH.",
        ),
    ),
}

KIND_TO_TYPE = {
    "path": "path",
    "path_list": "string",
    "string": "string",
    "string_bool": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "json": "string",
}

CATALOG_SCRIPT = r"""
import enum
import importlib
import json
import sys
import types
import typing

from pydantic import SecretStr
from ai_platform.core.contracts.models import FileRef
from ai_platform.core.registry.registry import Registry

module = importlib.import_module(sys.argv[1] + ".plugin")
registry = Registry()
module.register(registry)


def unwrap(tp):
    origin = typing.get_origin(tp)
    if origin is typing.Union or origin is types.UnionType:
        args = [item for item in typing.get_args(tp) if item is not type(None)]
        if len(args) == 1:
            return args[0]
    return tp


def describe(tp):
    origin = typing.get_origin(tp)
    if origin in (list, tuple):
        return "list of " + ", ".join(describe(item) for item in typing.get_args(tp))
    if origin is dict:
        args = typing.get_args(tp)
        return "object" if not args else "object of " + describe(args[1])
    if isinstance(tp, type) and hasattr(tp, "model_fields"):
        return "object"
    return getattr(tp, "__name__", str(tp))


def choices_of(tp):
    origin = typing.get_origin(tp)
    if origin is typing.Literal:
        return [str(item) for item in typing.get_args(tp)]
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return [str(member.value) for member in tp]
    return []


def help_for(name, kind, info, tp):
    label = {"file": "input", "a": "first", "b": "second"}.get(name, name.replace("_", " "))
    if info.description:
        text = " ".join(info.description.split())
    elif kind == "path":
        text = "Full path of the %s file." % label
    elif kind == "path_list":
        text = "JSON array of full paths for %s, one per file." % label
    elif kind == "integer":
        text = "Whole number for %s." % label
    elif kind == "number":
        text = "Decimal number for %s." % label
    elif kind == "boolean":
        text = "Set %s (default false)." % label
    elif kind == "string_bool":
        text = "true or false for %s (default %s)." % (label, str(info.default).lower())
    elif kind == "json":
        text = "JSON %s for %s." % (describe(tp), label)
    else:
        text = "Text for %s." % label
    values = choices_of(tp)
    if values and kind == "string":
        text += " One of: " + ", ".join(values) + "."
    if kind in ("integer", "number"):
        bounds = []
        for meta in info.metadata:
            for attr, word in (("ge", "at least"), ("gt", "greater than"),
                               ("le", "at most"), ("lt", "less than")):
                value = getattr(meta, attr, None)
                if value is not None:
                    bounds.append("%s %s" % (word, value))
        if bounds:
            text += " Value must be " + " and ".join(dict.fromkeys(bounds)) + "."
    text = " ".join(text.split())
    if not text.endswith("."):
        text += "."
    return text


tools = []
for spec in registry.tools():
    fields = []
    for name, info in spec.inputs.model_fields.items():
        tp = unwrap(info.annotation)
        required = info.is_required()
        if tp is SecretStr:
            fields.append({"name": name, "kind": "secret", "required": required,
                           "help": "", "choices": [], "annotation": "password"})
            continue
        if tp is FileRef:
            kind = "path"
        elif (typing.get_origin(tp) is list and typing.get_args(tp)
              and unwrap(typing.get_args(tp)[0]) is FileRef):
            kind = "path_list"
        elif tp is bool:
            kind = "boolean" if info.default is False else "string_bool"
        elif tp is int:
            kind = "integer"
        elif tp is float:
            kind = "number"
        elif tp is str or typing.get_origin(tp) is typing.Literal:
            kind = "string"
        elif isinstance(tp, type) and issubclass(tp, enum.Enum):
            kind = "string"
        else:
            kind = "json"
        fields.append({
            "name": name,
            "kind": kind,
            "required": required,
            "help": help_for(name, kind, info, tp),
            "choices": choices_of(tp),
            "annotation": describe(tp),
        })
    tools.append({
        "name": spec.name,
        "summary": spec.summary,
        "timeout": spec.timeout_s,
        "fields": fields,
    })
print(json.dumps(tools, default=str))
"""


@dataclass
class Arg:
    name: str
    field: str
    kind: str
    required: bool
    help: str

    @property
    def meliora_type(self) -> str:
        return KIND_TO_TYPE[self.kind]


@dataclass
class Command:
    tool: str
    name: str
    fn: str
    summary: str
    timeout: int
    args: list[Arg] = field(default_factory=list)


def _copy_tree(source: Path, target: Path) -> None:
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )


def _span(node: ast.AST) -> tuple[int, int]:
    item: Any = node
    start = int(item.lineno) - 1
    for decorator in getattr(item, "decorator_list", ()):
        start = min(start, int(decorator.lineno) - 1)
    end = getattr(item, "end_lineno", None)
    return start, int(end) if end is not None else int(item.lineno)


def _drop_lines(text: str, spans: list[tuple[int, int]]) -> str:
    lines = text.splitlines(keepends=True)
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    return "".join(lines)


def strip_definitions(text: str, names: set[str]) -> str:
    tree = ast.parse(text)
    spans = [
        _span(node)
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name in names
    ]
    return _drop_lines(text, spans)


def strip_imports(text: str, modules: set[str]) -> str:
    tree = ast.parse(text)
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] in modules for alias in node.names):
                spans.append(_span(node))
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.split(".")[0] in modules
        ):
            spans.append(_span(node))
    return _drop_lines(text, spans)


def replace_function(text: str, name: str, replacement: str) -> str:
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            start, end = _span(node)
            lines = text.splitlines(keepends=True)
            lines[start:end] = [replacement]
            return "".join(lines)
    raise SystemExit(f"function {name} not found")


def strip_register_loop(text: str, sources: tuple[str, ...]) -> str:
    tree = ast.parse(text)
    spans: list[tuple[int, int]] = []
    for node in tree.body:
        if not (isinstance(node, ast.FunctionDef) and node.name == "register_conversions"):
            continue
        for item in node.body:
            if (
                isinstance(item, ast.For)
                and isinstance(item.iter, ast.Tuple)
                and tuple(ast.literal_eval(item.iter)) == sources
            ):
                spans.append(_span(item))
    if not spans:
        raise SystemExit(f"loop {sources} not found in register_conversions")
    return _drop_lines(text, spans)


def patch_core(stage_src: Path) -> None:
    protocol = stage_src / "ai_platform" / "core" / "engines" / "protocol.py"
    text = protocol.read_text(encoding="utf-8")
    text = strip_imports(text, {"subprocess"})
    text = replace_function(
        text,
        "_probe_binary",
        "def _probe_binary(name: str, argv: tuple[str, ...], hint: str) -> EngineStatus:\n"
        "    found = shutil.which(argv[0]) is not None\n"
        '    return EngineStatus(name, "binary", found, None, hint)\n',
    )
    protocol.write_text(text, encoding="utf-8")


def patch_image(stage_package: Path) -> None:
    generate = stage_package / "generate.py"
    text = generate.read_text(encoding="utf-8")
    text = strip_imports(text, {"subprocess", "shutil"})
    text = strip_definitions(text, {"svg_render"})
    generate.write_text(text, encoding="utf-8")


def patch_pdf(stage_package: Path) -> None:
    inspect = stage_package / "pdf" / "inspect.py"
    text = inspect.read_text(encoding="utf-8")
    text = strip_imports(text, {"subprocess"})
    text = strip_definitions(text, {"validate"})
    inspect.write_text(text, encoding="utf-8")

    convert = stage_package / "pdf" / "convert.py"
    text = convert.read_text(encoding="utf-8")
    text = strip_imports(text, {"subprocess", "shutil"})
    text = strip_definitions(text, {"_office_to_pdf"})
    text = strip_register_loop(text, ("docx", "xlsx", "pptx"))
    convert.write_text(text, encoding="utf-8")


def patch_office(stage_package: Path) -> None:
    image = stage_package / "files" / "image.py"
    text = image.read_text(encoding="utf-8")
    text = strip_definitions(text, {"ocr_image"})
    image.write_text(text, encoding="utf-8")


def _module_import(path: str) -> str:
    parent, _, leaf = path.rpartition(".")
    return f"from .{parent} import {leaf}" if parent else f"from . import {leaf}"


def write_plugin_module(package_dir: Path, plan: Plan) -> None:
    lines = [
        "from __future__ import annotations",
        "",
        "from ai_platform.core.registry.registry import Registry",
        "",
    ]
    lines.extend(_module_import(module) for module in plan.modules)
    lines.append("")
    names = [module.rpartition(".")[2] for module in plan.modules]
    lines.append("_MODULES = (")
    lines.extend(f"    {name}," for name in names)
    lines.append(")")
    lines.extend(
        [
            "",
            "",
            "def register(registry: Registry) -> None:",
            "    for module in _MODULES:",
            "        registry.add_module(module)",
            "",
        ]
    )
    (package_dir / "plugin.py").write_text("\n".join(lines), encoding="utf-8")


def run_catalog(stage_src: Path, plan: Plan) -> list[dict[str, Any]]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(stage_src)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", CATALOG_SCRIPT, plan.package],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"catalog failed for {plan.slug}:\n{proc.stderr}")
    data = json.loads(proc.stdout)
    if not isinstance(data, list):
        raise SystemExit(f"catalog for {plan.slug} did not return a list")
    return cast(list[dict[str, Any]], data)


def build_commands(plan: Plan, catalog: list[dict[str, Any]]) -> list[Command]:
    commands: list[Command] = []
    used: set[str] = set()
    for tool in catalog:
        if tool["name"] in plan.excluded:
            continue
        if any(item["kind"] == "secret" and item["required"] for item in tool["fields"]):
            continue
        if not tool["name"].startswith(plan.prefix):
            raise SystemExit(f"{tool['name']} does not start with {plan.prefix}")
        short = tool["name"][len(plan.prefix) :]
        name = short.replace(".", "-").replace("_", "-")
        fn = name.replace("-", "_")
        if name in used:
            raise SystemExit(f"duplicate command {name} in {plan.slug}")
        used.add(name)
        args: list[Arg] = []
        seen: set[str] = set()
        for item in tool["fields"]:
            if item["kind"] == "secret":
                continue
            arg_name = "path" if item["kind"] == "path" and item["name"] == "file" else item["name"]
            arg_name = arg_name.replace("_", "-")
            if arg_name in seen:
                raise SystemExit(f"duplicate argument {arg_name} in {tool['name']}")
            seen.add(arg_name)
            args.append(
                Arg(
                    name=arg_name,
                    field=item["name"],
                    kind=item["kind"],
                    required=bool(item["required"]),
                    help=item["help"],
                )
            )
        commands.append(
            Command(
                tool=tool["name"],
                name=name,
                fn=fn,
                summary=" ".join(tool["summary"].split()),
                timeout=max(1, min(3600, int(tool["timeout"]))),
                args=args,
            )
        )
    commands.sort(key=lambda command: command.name)
    return commands


def _kwargs(command: Command) -> list[str]:
    paths = {
        "path" if arg.kind == "path" and arg.field == "file" else arg.name: arg.field
        for arg in command.args
        if arg.kind == "path"
    }
    path_lists = {a.name: a.field for a in command.args if a.kind == "path_list"}
    strings = tuple(a.name for a in command.args if a.kind == "string")
    integers = tuple(a.name for a in command.args if a.kind == "integer")
    numbers = tuple(a.name for a in command.args if a.kind == "number")
    booleans = tuple(a.name for a in command.args if a.kind == "boolean")
    string_bools = tuple(a.name for a in command.args if a.kind == "string_bool")
    jsons = tuple(a.name for a in command.args if a.kind == "json")
    required = tuple(a.name for a in command.args if a.required and a.kind != "boolean")
    parts: list[str] = []
    if paths:
        parts.append(f"        paths={json.dumps(paths, ensure_ascii=False)},")
    if path_lists:
        parts.append(f"        path_lists={json.dumps(path_lists, ensure_ascii=False)},")
    for label, values in (
        ("strings", strings),
        ("integers", integers),
        ("numbers", numbers),
        ("booleans", booleans),
        ("string_bools", string_bools),
        ("jsons", jsons),
        ("required", required),
    ):
        if values:
            parts.append(f"        {label}={values!r},")
    return parts


def render_cli(commands: list[Command], plan: Plan) -> str:
    lines = [
        '"""One top-level function per command: the release checker looks for them."""',
        "",
        "from __future__ import annotations",
        "",
        "from collections.abc import Sequence",
        "",
        "from .adapter import call",
    ]
    for command in commands:
        summary = command.summary.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
        lines.extend(
            [
                "",
                "",
                f"def {command.fn}(argv: Sequence[str] | None = None) -> int:",
                f'    """{summary}"""',
                "    return call(",
                f'        "{command.tool}",',
                "        argv,",
                *_kwargs(command),
                "    )",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def render_manifest(plan: Plan, commands: list[Command]) -> dict[str, Any]:
    entries = []
    for command in commands:
        args = []
        for arg in command.args:
            item: dict[str, Any] = {"name": arg.name, "type": arg.meliora_type}
            if arg.required:
                item["required"] = True
            item["help"] = arg.help
            args.append(item)
        entries.append(
            {
                "name": command.name,
                "summary": command.summary,
                "entry": {"module": f"meliora_{plan.slug}.cli", "function": command.fn},
                "output": "json",
                "timeout_seconds": command.timeout,
                "args": args,
            }
        )
    return {
        "schema": "meliora-plugin/v1",
        "id": f"io.github.uzma16.ai-platform-{plan.slug}",
        "name": plan.name,
        "version": VERSION,
        "summary": plan.summary,
        "author": {"name": AUTHOR},
        "license": "MIT",
        "categories": list(plan.categories),
        "python": {"requires": ">=3.12", "lockfile": "requirements.lock"},
        "commands": entries,
        "permissions": {
            "network": False,
            "filesystem": {
                "read": ["downloads", "documents", "workspace"],
                "write": [],
            },
            "process": False,
        },
        "compat": {"platforms": ["macos", "windows"], "arch": ["arm64", "x64"]},
        "entitlement": {"plan": "free"},
    }


def render_readme(plan: Plan, commands: list[Command]) -> str:
    lines = [
        f"# {plan.name}",
        "",
        plan.summary,
        "",
        "This plugin is built from the AI Platform tool set. Every command runs on this",
        "computer: nothing is uploaded, and no account or model is needed.",
        "",
        "## Commands",
        "",
    ]
    for command in commands:
        if command.args:
            args = ", ".join(f"`{arg.name}` ({arg.meliora_type})" for arg in command.args)
        else:
            args = "none"
        lines.append(f"- **`{command.name}`** — {command.summary} Arguments: {args}.")
    lines.extend(
        [
            "",
            "## Arguments",
            "",
            "Arguments are flat strings, numbers, booleans and paths. Lists, maps and",
            "nested objects travel as JSON text in a string argument. A path argument",
            "takes the full path of a file in Downloads, Documents or the chat or task",
            "folder; relative paths are resolved by Meliora before the command starts.",
            "",
            "## Files",
            "",
            "- Reads: Downloads, Documents and the chat or task folder.",
            "- Writes: only its private Meliora data folder. Each run copies its outputs",
            "  to `MELIORA_PLUGIN_DATA/outputs/`.",
            "- Keeps nothing else: the working store lives in a temporary folder that is",
            "  deleted after every run.",
            "",
            "## Left out",
            "",
        ]
    )
    lines.extend(f"- {note}" for note in plan.omissions)
    lines.extend(
        [
            "",
            "## Development",
            "",
            "Generated by `meliora/build.py` from the AI Platform workspace. The source",
            "in `src/` is a copy; change the workspace packages and rebuild rather than",
            "editing it here. `requirements.lock` is exported from `uv.lock` and pins",
            "every wheel with a hash.",
            "",
        ]
    )
    return "\n".join(lines)


def export_lock(plan: Plan, target: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is required to export requirements.lock")
    proc = subprocess.run(
        [
            uv,
            "export",
            "--frozen",
            "--no-dev",
            "--package",
            LOCK_PACKAGE[plan.slug],
            "--no-emit-workspace",
            "--format",
            "requirements-txt",
            "-o",
            str(target),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"uv export failed for {plan.slug}:\n{proc.stderr}")
    if not target.exists() or "--hash=sha256:" not in target.read_text(encoding="utf-8"):
        raise SystemExit(f"lock file for {plan.slug} has no hashes")


def build(plan: Plan, out_root: Path) -> Path:
    target = out_root / f"meliora-{plan.slug}"
    if target.exists():
        shutil.rmtree(target)
    src = target / "src"
    src.mkdir(parents=True)

    _copy_tree(CORE_SRC, src / "ai_platform")
    _copy_tree(MEDIA_SRC, src / "ai_platform" / "media")
    if plan.slug == "image":
        package_dir = src / plan.package
        _copy_tree(IMAGE_SRC, package_dir)
        patch_image(package_dir)
    else:
        package_dir = src / plan.package
        _copy_tree(DOC_SRC, package_dir)
        if plan.slug == "pdf":
            shutil.rmtree(package_dir / "office")
            shutil.rmtree(package_dir / "data")
            shutil.rmtree(package_dir / "files")
            (package_dir / "pdf" / "ocr.py").unlink()
            patch_pdf(package_dir)
        else:
            shutil.rmtree(package_dir / "pdf")
            (package_dir / "files" / "archive.py").unlink()
            (package_dir / "files" / "store.py").unlink()
            patch_office(package_dir)
        write_plugin_module(package_dir, plan)

    patch_core(src)

    adapter_dir = src / f"meliora_{plan.slug}"
    adapter_dir.mkdir()
    (adapter_dir / "__init__.py").write_text(
        f'"""Meliora entry points for the AI Platform {plan.slug} plugin."""\n',
        encoding="utf-8",
    )
    template = ADAPTER_TEMPLATE.read_text(encoding="utf-8")
    (adapter_dir / "adapter.py").write_text(
        template.replace("__PLUGIN_MODULE__", f"{plan.package}.plugin"),
        encoding="utf-8",
    )

    catalog = run_catalog(src, plan)
    commands = build_commands(plan, catalog)
    (adapter_dir / "cli.py").write_text(render_cli(commands, plan), encoding="utf-8")

    for cache in src.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)

    manifest = render_manifest(plan, commands)
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (target / "README.md").write_text(render_readme(plan, commands), encoding="utf-8")
    shutil.copy2(LICENSE_FILE, target / "LICENSE")
    export_lock(plan, target / "requirements.lock")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default=str(ROOT / "dist" / "meliora"),
        help="output directory (default: dist/meliora)",
    )
    parser.add_argument(
        "--only",
        choices=[*PLANS, "all"],
        default="all",
        help="build one plugin or all of them",
    )
    args = parser.parse_args(argv)
    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    selected = list(PLANS.values()) if args.only == "all" else [PLANS[args.only]]
    for plan in selected:
        target = build(plan, out_root)
        count = len(json.loads((target / "manifest.json").read_text(encoding="utf-8"))["commands"])
        print(f"built {target} ({count} commands)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
