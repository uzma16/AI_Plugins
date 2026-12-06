from ai_platform.core.config import Settings
from ai_platform.core.execution.runner import Runner
from ai_platform.core.registry.registry import Registry
from hello_plugin.plugin import register


def test_greet(tmp_path):
    registry = Registry()
    register(registry)
    result = Runner(registry, Settings(home=tmp_path)).run("hello.greet", {"name": "Ada"})
    assert result.ok
    assert result.data["message"] == "Hello, Ada!"
