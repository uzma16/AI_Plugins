# Hello Plugin

Minimal ai-platform plugin template. Copy this directory, rename the package and ids, then:

```bash
uv sync
uv run ai-platform list --search hello
uv run ai-platform run hello.greet --param name=Ada
uv run pytest
```

## Files

- `manifest.json` — plugin metadata, validated against `sdk/manifest.schema.json`.
- `pyproject.toml` — package metadata and the `ai_platform.plugins` entry point.
- `src/hello_plugin/plugin.py` — typed tool contract and `register(registry)`.
- `tests/test_plugin.py` — registry plus runner test.

Tools are discovered from the entry point named in `manifest.json`; the entry point key must
match the manifest `id`. A tool name is `<namespace>.<name>` and must contain at least one dot.
