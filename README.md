# ai-platform

A local-first AI tool platform. Every capability is a typed, deterministic, artifact-based tool;
an AI/agent layer above composes them. No network calls, no arbitrary filesystem paths, no
hidden state.

**Status:** 2 of 11 master categories shipped — **100 tools** across two installable plugins.

| Category | Plugin | Tools | Coverage |
| --- | --- | --- | --- |
| 01 Document & File Management | `document` | 69 | PDF, Word, Excel, PowerPoint, CSV/text, archives, image-to-document, file store |
| 02 Image & Graphics | `image` | 31 | Editing, design composition, analysis, deterministic generation, SVG/QR/barcodes |
| 03 Audio & Speech | — | — | planned |
| 04 Video & Animation | — | — | planned |
| 05 Web & Internet | — | — | planned |
| 06 Data & Business Intelligence | — | — | planned |
| 07 Mathematics & Science | — | — | planned |
| 08 Programming & Development | — | — | planned |
| 09 Website & App Building | — | — | planned |
| 10 Writing & Content | — | — | planned |
| 11 Productivity & Office | — | — | planned |

---

## Design principles

- **Local-first.** No network. Plugins declare `"network": "deny"`.
- **Typed contracts.** Every tool has a Pydantic v2 input/output model with `extra="forbid"`.
  Callers see JSON Schema (`ai-platform describe <tool> --json`).
- **Artifacts, not paths.** Tools accept `FileRef` ids from a content-addressed store and emit
  new artifacts through `ctx.emit(...)`. Callers never pass filesystem paths.
- **Engine-gated.** Optional engines (Tesseract, LibreOffice, qpdf, resvg, ...) are probed before
  a tool runs; a missing engine returns `ENGINE_MISSING` with an install hint instead of failing
  mid-run.
- **Honest results.** `ToolResult` carries `ok`, `warnings`, `metrics`, and a structured
  `error {code, message, hint, details}`. Heuristic operations (e.g. corner-flood background
  removal) say so in `warnings`.
- **Permissive licensing.** Core stack is MIT-compatible (pypdf, pikepdf, pdfplumber, pypdfium2,
  reportlab, pyHanko, python-docx, openpyxl, python-pptx, Pillow, numpy, qrcode,
  python-barcode, pyzbar; resvg is MPL-2.0). No AGPL dependencies.
- **Safety by default.** Pixel limits (`max_pixels`, default 100M), output size caps, argv-only
  subprocesses with timeouts, and decryption only when `attest_authorized=true` is supplied.

## Repository layout

```
packages/
  core/       contracts, registry, runner, artifact store, workspaces, engine probes
  media/      shared Pillow image IO, color parsing, format/mime handling
  cli/        the `ai-platform` command
plugins/
  document/   Document & File Management plugin (69 tools)
  image/      Image & Graphics plugin (31 tools)
sdk/          manifest v2 JSON Schema, release builder, copyable plugin template
tests/        CLI and cross-plugin tests
```

Plugins are discovered through the `ai_platform.plugins` entry-point group, so installing a
plugin package is all it takes to add its tools.

## Requirements

- Python 3.12
- [uv](https://docs.astral.sh/uv/)

Optional `PATH` binaries enable extra tools (all degradations are explicit):

| Engine | Unlocks |
| --- | --- |
| Tesseract | `document.image.ocr`, `document.pdf.ocr` |
| LibreOffice (`soffice`) | Office format conversion |
| qpdf | PDF validation / repair helpers |
| 7-Zip / unrar | archive extraction beyond zip/tar |
| resvg | `image.svg.render` |
| pyzbar (extra `qr-read`) | `image.qr_decode` |

## Quickstart

```bash
uv sync
uv run ai-platform doctor          # which engines are available
uv run ai-platform list            # all registered tools
uv run ai-platform describe document.pdf.split --json
```

Run a tool on local files (the CLI ingests them into the artifact store for you):

```bash
uv run ai-platform run document.pdf.inspect --file report.pdf
uv run ai-platform run document.pdf.split --file report.pdf --param mode=ranges \
  --param ranges="1-3,5" --out ./out
```

Store a file explicitly and retrieve an artifact by id:

```bash
uv run ai-platform ingest report.pdf            # prints a 64-char file id
uv run ai-platform get <file-id> --out copy.pdf
```

Image tools work the same way:

```bash
uv run ai-platform run image.inspect --file photo.jpg --json
uv run ai-platform run image.resize --file photo.jpg --param width=800 \
  --param fit=contain --out ./out
uv run ai-platform run image.qr --param content="https://example.com" --out ./out
```

Add `--json` to any `run` for the full `ToolResult`, or `--params @input.json` for a whole input
object. Passwords never go on the command line: use `--password-env FIELD=ENV_VAR`.

## Tool catalog

### Document & File Management (`document`, 69)

| Group | Tools |
| --- | --- |
| `document.pdf` (28) | inspect, merge, split, extract_text, extract_tables, extract_images, extract_pages, extract_links, render_pages, create, from_images, edit, rotate, reorder, delete_pages, compress, metadata, encrypt, decrypt, permissions, redact, watermark, annotate, bookmarks, add_links, compare, validate, ocr |
| `document.pdf.forms` (4) | create, extract, fill, flatten |
| `document.word` (5) | create, extract_text, edit, format, compare |
| `document.excel` (8) | create, read, edit, format, formulas, chart, compare, summary |
| `document.pptx` (6) | create, extract_text, edit, merge, split, compare |
| `document.csv` (5) | create, read, edit, clean, convert |
| `document.text` (1) | transform |
| `document.archive` (3) | create, extract, list |
| `document.files` (4) | list, get, rename, delete |
| `document.image` (3) | convert, metadata, ocr |
| `document.office` (1) | metadata |
| `document.convert` (1) | convert (conversion graph) |

### Image & Graphics (`image`, 31)

| Group | Tools |
| --- | --- |
| Manage (6) | inspect, resize, crop, trim, rotate, optimize |
| Edit (6) | adjust, filter, composite, draw, watermark, mask |
| Background (3) | chroma_key, remove_background, replace_background |
| Analyze (4) | analyze, palette, compare, hash |
| Design (6) | canvas, collage, sprite_sheet, social, thumbnail, favicon |
| Generate (6) | generate, qr, qr_decode, barcode, svg.create, svg.render |

Every tool name is listed by `uv run ai-platform list`. `catalog --out file.json` exports the full
set with schemas and the format-conversion graph.

## Writing a plugin

The SDK lives in [`sdk/`](sdk/README.md): a manifest v2 JSON Schema, a release builder, and a
starter template.

```bash
cp -r sdk/template /tmp/hello
# edit pyproject.toml + manifest.json, then:
uv run python sdk/create-release.py --plugin /tmp/hello --check
uv run python sdk/create-release.py --plugin plugins/image --out dist
```

A plugin is a Python package that exposes `module:callable` receiving the `Registry`, plus a
`manifest.json` declaring engines and permissions. Tools raise `ToolError(ErrorCode.X, ...)`
and return output models; the runner validates inputs, checks engines, and wraps results.

## Development

```bash
uv sync
uv run pytest
uv run ruff check packages plugins tests sdk conftest.py

# mypy needs the source roots on MYPYPATH (namespace packages)
MYPYPATH="packages/core/src;packages/cli/src;packages/media/src;plugins/document/src;plugins/image/src" \
  uv run mypy --explicit-package-bases packages plugins
```

Test suite: 81 tests. Engine-dependent tests skip when the binary is absent; tools themselves
return `ENGINE_MISSING` and are covered by tests that assert that behavior.

## License

MIT — see [`sdk/template/LICENSE`](sdk/template/LICENSE).
