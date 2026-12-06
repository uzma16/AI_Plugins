"""`ai-platform` command line interface."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from ai_platform.core.artifacts.store import ArtifactStore
from ai_platform.core.config import Settings
from ai_platform.core.contracts.errors import ToolError
from ai_platform.core.contracts.models import FileRef
from ai_platform.core.contracts.result import ToolResult
from ai_platform.core.execution.runner import Runner
from ai_platform.core.registry.registry import Registry, RegistryError

_FILE_REF_SCHEMA = "#/$defs/FileRef"
_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class UsageError(Exception):
    """A problem with the command invocation, reported with exit code 2."""


# --------------------------------------------------------------------------- registry


def load_registry() -> Registry:
    registry = Registry()
    try:
        loaded = registry.load_entry_points()
    except Exception as exc:  # pragma: no cover - depends on installed metadata
        raise UsageError(f"failed to load plugins: {exc}") from exc
    if not loaded:
        # Source checkout without a fresh `uv sync`: fall back to the bundled plugin.
        try:
            from ai_platform_document.plugin import register as register_document
        except ImportError:
            pass
        else:
            register_document(registry)
    return registry


def _spec_schema(spec: Any) -> Any:
    return spec.inputs.model_json_schema()


def _file_fields(spec: Any) -> list[tuple[str, str]]:
    """Top-level file inputs as (name, "one" | "many"), in schema order."""

    schema = _spec_schema(spec)
    fields: list[tuple[str, str]] = []
    for name, prop in schema.get("properties", {}).items():
        if prop.get("$ref") == _FILE_REF_SCHEMA:
            fields.append((name, "one"))
        elif isinstance(prop.get("items"), dict) and prop["items"].get("$ref") == _FILE_REF_SCHEMA:
            fields.append((name, "many"))
    return fields


def _required_fields(spec: Any) -> set[str]:
    return set(_spec_schema(spec).get("required", []))


# --------------------------------------------------------------------------- params


def _parse_json_or_str(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _assign_path(target: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = target
    for part in parts[:-1]:
        existing = node.setdefault(part, {})
        if not isinstance(existing, dict):
            raise UsageError(f"--param {dotted}: '{part}' is not a nested object")
        node = existing
    node[parts[-1]] = value


def _collect_params(args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if args.params:
        raw = args.params
        if raw.startswith("@"):
            path = Path(raw[1:])
            if not path.is_file():
                raise UsageError(f"--params file not found: {path}")
            raw = path.read_text(encoding="utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise UsageError(f"--params is not valid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise UsageError("--params must be a JSON object")
        params.update(payload)
    for item in args.param:
        if "=" not in item:
            raise UsageError(f"--param expects KEY=VALUE, got: {item}")
        key, _, value = item.partition("=")
        _assign_path(params, key, _parse_json_or_str(value))
    return params


def _coerce_strings(params: dict[str, Any], spec: Any) -> dict[str, Any]:
    """Keep JSON-looking scalars as text for inputs declared as strings (page ranges)."""

    properties = _spec_schema(spec).get("properties", {})
    for key, value in params.items():
        if properties.get(key, {}).get("type") != "string" or isinstance(value, str):
            continue
        if isinstance(value, bool):
            params[key] = "true" if value else "false"
        elif isinstance(value, (int, float)):
            params[key] = str(value)
    return params


def _apply_password_envs(params: dict[str, Any], entries: list[str], spec: Any) -> None:
    available = set(_spec_schema(spec).get("properties", {}))
    for entry in entries:
        field, _, var = entry.rpartition("=")
        if not field:
            field, var = "password", entry
        if field not in available:
            raise UsageError(
                f"--password-env {entry}: tool has no '{field}' input "
                f"(available: {', '.join(sorted(available))})"
            )
        secret = os.environ.get(var)
        if secret is None:
            raise UsageError(f"--password-env: environment variable {var} is not set")
        params[field] = secret


def _split_field_arg(raw: str) -> tuple[str | None, Path]:
    field, sep, rest = raw.partition("=")
    if sep and _FIELD_RE.fullmatch(field):
        return field, Path(rest)
    return None, Path(raw)


def _ingest(store: ArtifactStore, path: Path) -> FileRef:
    if not path.is_file():
        raise UsageError(f"input file not found: {path}")
    ref = store.ingest(path)
    return FileRef(
        file_id=ref.id,
        filename=ref.filename,
        mime=ref.mime,
        size=ref.size,
    )


def _inject_files(
    store: ArtifactStore, spec: Any, file_args: list[str]
) -> dict[str, Any]:
    fields = _file_fields(spec)
    kinds = dict(fields)
    assigned: dict[str, list[Path]] = {}
    bare: list[Path] = []

    for raw in file_args:
        field, path = _split_field_arg(raw)
        if field is None:
            bare.append(path)
            continue
        if field not in kinds:
            hint = ", ".join(name for name, _ in fields) or "none"
            raise UsageError(
                f"--file {field}=: tool has no file input '{field}' (file inputs: {hint})"
            )
        assigned.setdefault(field, []).append(path)

    for field, paths in assigned.items():
        if kinds[field] == "one" and len(paths) > 1:
            raise UsageError(f"--file {field}=: input accepts a single file, got {len(paths)}")

    one_fields = [name for name, kind in fields if kind == "one"]
    many_fields = [name for name, kind in fields if kind == "many"]
    for name in one_fields:
        if bare and name not in assigned:
            assigned[name] = [bare.pop(0)]
    if bare:
        if not many_fields:
            raise UsageError(
                f"too many input files ({len(bare)} unassigned); "
                f"assign them explicitly with --file FIELD=PATH"
            )
        target = many_fields[0]
        assigned.setdefault(target, []).extend(bare)

    required = _required_fields(spec)
    missing = [
        name for name in one_fields + many_fields if name in required and name not in assigned
    ]
    if missing:
        raise UsageError(
            "missing required file input(s): "
            + ", ".join(missing)
            + " (use --file PATH for the first, or --file FIELD=PATH)"
        )

    payload: dict[str, Any] = {}
    for name, paths in assigned.items():
        refs = [_ingest(store, path) for path in paths]
        payload[name] = refs[0] if kinds[name] == "one" else refs
    return payload


# --------------------------------------------------------------------------- output


def _configure_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError):  # detached or already replaced stream
                reconfigure(encoding="utf-8", errors="replace")


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = [
        "  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)).rstrip(),
        "  ".join("-" * width for width in widths),
    ]
    for row in rows:
        lines.append(
            "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()
        )
    return "\n".join(lines)


def _copy_artifacts(store: ArtifactStore, result: ToolResult, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for artifact in result.artifacts:
        destination = out_dir / artifact.filename
        stem, suffix = Path(artifact.filename).stem, Path(artifact.filename).suffix
        counter = 1
        while destination.exists():
            destination = out_dir / f"{stem}-{counter}{suffix}"
            counter += 1
        store.copy_out(artifact.id, destination)
        written.append(destination)
    return written


def _render_result(
    result: ToolResult, name: str, out_dir: Path | None, store: ArtifactStore
) -> None:
    if not result.ok:
        error = result.error
        assert error is not None
        print(f"ERROR {error.code}: {error.message}", file=sys.stderr)
        if error.hint:
            print(f"hint: {error.hint}", file=sys.stderr)
        if error.details:
            print(json.dumps(error.details, indent=2, ensure_ascii=False), file=sys.stderr)
        return

    written: list[Path] = []
    if out_dir is not None:
        written = _copy_artifacts(store, result, out_dir)

    metrics = result.metrics
    engines = ", ".join(f"{key} {value}" for key, value in metrics.engine_versions.items())
    suffix = f", engines: {engines}" if engines else ""
    print(f"OK {name}  ({metrics.duration_ms} ms{suffix})")

    if result.data:
        print("data:")
        print(json.dumps(result.data, indent=2, ensure_ascii=False))

    if result.artifacts:
        print("artifacts:")
        rows = [
            [artifact.filename, artifact.mime, _human_size(artifact.size), artifact.id]
            for artifact in result.artifacts
        ]
        print(_table(["filename", "mime", "size", "id"], rows))
        for path in written:
            print(f"  -> {path}")

    for warning in result.warnings:
        print(f"warning [{warning.code}]: {warning.message}", file=sys.stderr)


# --------------------------------------------------------------------------- commands


def cmd_doctor(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    runner = Runner(registry, settings)
    report = runner.doctor()
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    rows = [
        [
            item["name"],
            item["kind"],
            "yes" if item["available"] else "no",
            item["version"] or "-",
            item["hint"] or "",
        ]
        for item in report
    ]
    print(_table(["engine", "kind", "available", "version", "hint"], rows))
    missing = [item["name"] for item in report if not item["available"]]
    if missing:
        print(f"\n{len(missing)} engine(s) unavailable: {', '.join(missing)}", file=sys.stderr)
    return 0


def cmd_list(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    specs = registry.tools()
    if args.search:
        needle = args.search.lower()
        specs = [
            spec
            for spec in specs
            if needle in spec.name.lower() or needle in spec.summary.lower()
        ]
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": spec.name,
                        "summary": spec.summary,
                        "side_effect": spec.side_effect.value,
                        "engines": list(spec.engines),
                        "tags": list(spec.tags),
                    }
                    for spec in specs
                ],
                indent=2,
            )
        )
        return 0
    rows = [[spec.name, spec.side_effect.value, spec.summary] for spec in specs]
    print(_table(["name", "side_effect", "summary"], rows))
    print(f"\n{len(specs)} tool(s)", file=sys.stderr)
    return 0


def cmd_describe(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    try:
        description = registry.describe(args.tool)
    except RegistryError as exc:
        raise UsageError(str(exc)) from exc
    if args.json:
        print(json.dumps(description, indent=2))
        return 0
    print(description["name"])
    print(f"  {description['summary']}")
    print(f"  side_effect: {description['side_effect']}")
    if description["engines"]:
        print(f"  engines: {', '.join(description['engines'])}")
    if description["tags"]:
        print(f"  tags: {', '.join(description['tags'])}")
    print("\ninput schema:")
    print(json.dumps(description["input_schema"], indent=2))
    print("\noutput schema:")
    print(json.dumps(description["output_schema"], indent=2))
    return 0


def cmd_catalog(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    catalog = registry.catalog()
    payload = json.dumps(catalog, indent=2)
    if args.out:
        destination = Path(args.out)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(payload + "\n", encoding="utf-8")
        print(f"wrote catalog: {destination} ({len(catalog['tools'])} tools)")
    else:
        print(payload)
    return 0


def cmd_ingest(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    store = ArtifactStore(settings.artifacts_dir, settings)
    records = []
    for raw in args.files:
        path = Path(raw)
        try:
            ref = store.ingest(path)
        except ToolError as exc:
            print(f"ERROR {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        records.append(
            {
                "file_id": ref.id,
                "filename": ref.filename,
                "mime": ref.mime,
                "size": ref.size,
            }
        )
    if args.json:
        print(json.dumps(records, indent=2))
    else:
        for record in records:
            print(f"{record['file_id']}  {record['filename']}  {record['mime']}  {record['size']}")
    return 0


def cmd_get(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    store = ArtifactStore(settings.artifacts_dir, settings)
    try:
        stored = store.resolve(args.file_id)
        destination = Path(args.out)
        store.copy_out(args.file_id, destination)
    except ToolError as exc:
        print(f"ERROR {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    print(f"{stored.filename} -> {destination} ({_human_size(stored.size)})")
    return 0


def cmd_run(args: argparse.Namespace, settings: Settings, registry: Registry) -> int:
    try:
        spec = registry.get(args.tool).spec
    except RegistryError as exc:
        raise UsageError(str(exc)) from exc

    runner = Runner(registry, settings)
    params = _coerce_strings(_collect_params(args), spec)
    _apply_password_envs(params, args.password_env, spec)
    try:
        params.update(_inject_files(runner.store, spec, args.file))
    except ToolError as exc:
        print(f"ERROR {exc.code}: {exc.message}", file=sys.stderr)
        return 1

    result = runner.run(args.tool, params)
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        out_dir = Path(args.out) if args.out else None
        _render_result(result, args.tool, out_dir, runner.store)
    return 0 if result.ok else 1


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-platform",
        description="Run typed, artifact-based AI tools locally.",
    )
    parser.add_argument("--version", action="version", version=_version())
    parser.add_argument("--home", metavar="DIR", help="state directory (default: ~/.ai-platform)")
    parser.add_argument("--debug", action="store_true", help="include internal details in errors")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="probe optional engine binaries")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    listing = sub.add_parser("list", help="list registered tools")
    listing.add_argument("--search", metavar="TEXT", help="filter by name or summary")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    describe = sub.add_parser("describe", help="show a tool contract")
    describe.add_argument("tool")
    describe.add_argument("--json", action="store_true")
    describe.set_defaults(func=cmd_describe)

    catalog = sub.add_parser("catalog", help="export the full tool catalog as JSON")
    catalog.add_argument("--out", metavar="FILE")
    catalog.set_defaults(func=cmd_catalog)

    ingest = sub.add_parser("ingest", help="store input files and print their ids")
    ingest.add_argument("files", nargs="+", metavar="FILE")
    ingest.add_argument("--json", action="store_true")
    ingest.set_defaults(func=cmd_ingest)

    get = sub.add_parser("get", help="copy a stored artifact to a path")
    get.add_argument("file_id")
    get.add_argument("--out", required=True, metavar="PATH")
    get.set_defaults(func=cmd_get)

    run = sub.add_parser("run", help="run a tool")
    run.add_argument("tool")
    run.add_argument(
        "--file",
        action="append",
        default=[],
        metavar="[FIELD=]PATH",
        help="input file; repeat for tools with several files",
    )
    run.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="input value; dotted keys build nested objects, JSON is parsed",
    )
    run.add_argument("--params", metavar="JSON|@FILE", help="whole input object as JSON")
    run.add_argument(
        "--password-env",
        action="append",
        default=[],
        metavar="[FIELD=]VAR",
        help="read a password from an environment variable (default field: password)",
    )
    run.add_argument("--out", metavar="DIR", help="copy output artifacts into DIR")
    run.add_argument("--json", action="store_true", help="print the full ToolResult as JSON")
    run.set_defaults(func=cmd_run)

    return parser


def _version() -> str:
    try:
        from importlib.metadata import version

        return f"ai-platform {version('ai-platform-cli')}"
    except Exception:  # pragma: no cover - metadata missing in bare checkouts
        return "ai-platform 0.1.0"


def main(argv: list[str] | None = None) -> int:
    _configure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.load(home=args.home, debug=True if args.debug else None)

    try:
        registry = load_registry()
        return int(args.func(args, settings, registry))
    except UsageError as exc:
        print(f"ai-platform: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("ai-platform: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
