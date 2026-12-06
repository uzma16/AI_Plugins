# ai-platform Plugin SDK (v2)

A plugin is a Python package that registers typed tools on the `Registry`. The manifest
describes identity, discovery, engines, and permissions; the wheel ships the code.

```
sdk/
  manifest.schema.json   JSON Schema (2020-12) for manifest v2
  create-release.py      validate a manifest and build a release wheel
  template/              copyable starter plugin
```

## Manifest v2

| Field            | Required | Meaning                                                    |
| ---------------- | -------- | ---------------------------------------------------------- |
| `schema_version` | yes      | Must be `2`.                                               |
| `id`             | yes      | Namespace for tools, e.g. `document`.                      |
| `name`           | yes      | Human-readable plugin name.                                |
| `version`        | yes      | SemVer.                                                    |
| `entrypoint`     | yes      | `module:callable` receiving the `Registry`.                |
| `description`    | no       | One-line summary.                                          |
| `sdk`            | no       | Supported core range, e.g. `>=0.1.0,<1.0.0`.               |
| `engines`        | no       | Optional python/binary engines with probe commands.        |
| `permissions`    | no       | `filesystem`, `network`, `subprocess` declarations.        |
| `extras`         | no       | Optional dependency groups (e.g. `ocr`, `office`).         |

The entry point must also appear in `pyproject.toml` under `[project.entry-points."ai_platform.plugins"]`
with the manifest `id` as its key. `create-release.py` fails when the two disagree.

## Validate and build

```bash
uv run python sdk/create-release.py --plugin plugins/document --check
uv run python sdk/create-release.py --plugin plugins/document --out dist
```

The build writes `dist/<dist>-<version>-py3-none-any.whl` and
`dist/<id>-<version>.release.json` (manifest, wheel name, size, sha256, timestamp).

## Tool contract checklist

- Name tools `<namespace>.<verb>`; names need at least one dot.
- Inputs and outputs are Pydantic models with `extra="forbid"`.
- Return an output model; emit files through `ctx.emit(...)` so they land in the artifact store.
- Set `side_effect` honestly (`read`, `write_artifact`, `destructive`).
- Declare required engines; the runner returns `ENGINE_MISSING` before the tool runs.
- Raise `ToolError(ErrorCode.X, message, hint=...)` rather than generic exceptions.
- Never accept raw filesystem paths from callers; take `FileRef` ids from the store.

## Trying the template

```bash
cp -r sdk/template /tmp/hello && cd /tmp/hello
uv sync
uv run ai-platform list --search hello
```
