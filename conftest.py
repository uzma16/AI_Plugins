from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
GENERATED = ROOT / "tests" / "fixtures" / "generated"


def _fixture_builder():
    path = ROOT / "tests" / "fixtures" / "build_fixtures.py"
    spec = importlib.util.spec_from_file_location("ai_platform_build_fixtures", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def fixtures() -> dict[str, Path]:
    return _fixture_builder().build(GENERATED)


@pytest.fixture()
def settings(tmp_path: Path):
    from ai_platform.core.config import Settings

    return Settings(home=tmp_path / "home")


@pytest.fixture()
def registry():
    from ai_platform.core.registry.registry import Registry
    from ai_platform_document.plugin import register as register_document
    from ai_platform_image.plugin import register as register_image

    registry = Registry()
    register_document(registry)
    register_image(registry)
    return registry


@pytest.fixture()
def runner(registry, settings):
    from ai_platform.core.execution.runner import Runner

    return Runner(registry, settings)


@pytest.fixture()
def ref(runner):
    from ai_platform.core import FileRef

    def _ref(path: Path) -> FileRef:
        artifact = runner.store.ingest(path)
        return FileRef(
            file_id=artifact.id,
            filename=artifact.filename,
            mime=artifact.mime,
            size=artifact.size,
        )

    return _ref
