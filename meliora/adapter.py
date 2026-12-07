"""Runs one ai-platform tool as one Meliora command."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from __PLUGIN_MODULE__ import register  # type: ignore[import-not-found]
from ai_platform.core.config import Settings
from ai_platform.core.contracts.errors import ToolError
from ai_platform.core.execution.runner import Runner
from ai_platform.core.registry.registry import Registry


def _bool_text(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True
    if lowered in {"false", "0", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _store_file(runner: Runner, raw: str) -> dict[str, Any]:
    source = Path(raw).expanduser()
    if not source.is_absolute() or not source.is_file():
        raise ValueError(f"Cannot read {raw}. Give the full path of a file.")
    ref = runner.store.ingest(source)
    return {
        "file_id": ref.id,
        "filename": ref.filename,
        "mime": ref.mime,
        "size": ref.size,
    }


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def call(
    tool: str,
    argv: Sequence[str] | None,
    *,
    paths: Mapping[str, str] | None = None,
    path_lists: Mapping[str, str] | None = None,
    strings: Sequence[str] = (),
    integers: Sequence[str] = (),
    numbers: Sequence[str] = (),
    booleans: Sequence[str] = (),
    string_bools: Sequence[str] = (),
    jsons: Sequence[str] = (),
    required: Sequence[str] = (),
) -> int:
    parser = argparse.ArgumentParser(prog=tool, allow_abbrev=False)
    paths = paths or {}
    path_lists = path_lists or {}
    needed = set(required)
    for name in paths:
        parser.add_argument(f"--{name}", required=name in needed, help=argparse.SUPPRESS)
    for name in path_lists:
        parser.add_argument(f"--{name}", required=name in needed, help=argparse.SUPPRESS)
    for name in strings:
        parser.add_argument(f"--{name}", required=name in needed, help=argparse.SUPPRESS)
    for name in integers:
        parser.add_argument(f"--{name}", type=int, required=name in needed, help=argparse.SUPPRESS)
    for name in numbers:
        parser.add_argument(
            f"--{name}", type=float, required=name in needed, help=argparse.SUPPRESS
        )
    for name in booleans:
        parser.add_argument(f"--{name}", action="store_true", default=None, help=argparse.SUPPRESS)
    for name in string_bools:
        parser.add_argument(
            f"--{name}", type=_bool_text, required=name in needed, help=argparse.SUPPRESS
        )
    for name in jsons:
        parser.add_argument(f"--{name}", required=name in needed, help=argparse.SUPPRESS)

    try:
        parsed = vars(parser.parse_args(list(argv or [])))
    except SystemExit as exc:
        return int(exc.code or 2)

    def take(name: str) -> Any:
        return parsed.pop(name.replace("-", "_"), None)

    home = Path(tempfile.mkdtemp(prefix="ai-platform-"))
    try:
        registry = Registry()
        register(registry)
        runner = Runner(registry, Settings.load(home=home / "home"))

        params: dict[str, Any] = {}
        for name, field in paths.items():
            raw = take(name)
            if raw is None:
                continue
            try:
                params[field] = _store_file(runner, raw)
            except (OSError, ToolError, ValueError) as exc:
                return _fail(f"Cannot read {raw}: {exc}")
        for name, field in path_lists.items():
            raw = take(name)
            if raw is None:
                continue
            try:
                items = json.loads(raw)
            except json.JSONDecodeError as exc:
                return _fail(f"Invalid JSON for --{name}: {exc}")
            if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
                return _fail(f"--{name} must be a JSON array of full paths")
            try:
                params[field] = [_store_file(runner, item) for item in items]
            except (OSError, ToolError, ValueError) as exc:
                return _fail(f"Cannot read a file for --{name}: {exc}")
        for name in [*strings, *integers, *numbers, *booleans, *string_bools]:
            value = take(name)
            if value is not None:
                params[name.replace("-", "_")] = value
        for name in jsons:
            raw = take(name)
            if raw is None:
                continue
            try:
                params[name.replace("-", "_")] = json.loads(raw)
            except json.JSONDecodeError as exc:
                return _fail(f"Invalid JSON for --{name}: {exc}")

        result = runner.run(tool, params)
        if not result.ok:
            error = result.error
            assert error is not None
            print(f"{error.code}: {error.message}", file=sys.stderr)
            if error.hint:
                print(error.hint, file=sys.stderr)
            if error.details:
                print(json.dumps(error.details, default=str), file=sys.stderr)
            return 1

        data_root = os.environ.get("MELIORA_PLUGIN_DATA")
        if not data_root:
            print("MELIORA_PLUGIN_DATA is not set; nowhere to store outputs.", file=sys.stderr)
            return 1
        outputs = Path(data_root) / "outputs" / uuid.uuid4().hex
        files: list[str] = []
        for index, artifact in enumerate(result.artifacts):
            folder = outputs / str(index)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / artifact.filename
            runner.store.copy_out(artifact.id, target)
            files.append(str(target))

        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        warnings = [{"code": item.code, "message": item.message} for item in result.warnings]
        print(
            json.dumps(
                {"data": result.data, "files": files, "warnings": warnings},
                ensure_ascii=False,
                default=str,
            )
        )
        return 0
    finally:
        shutil.rmtree(home, ignore_errors=True)
