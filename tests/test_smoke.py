import importlib

import prism

SUBPACKAGES = [
    "prism.core",
    "prism.gateway",
    "prism.adapters",
    "prism.adapters.claude_code",
    "prism.adapters.pi",
    "prism.adapters.mcp_generic",
    "prism.modules",
    "prism.planner",
    "prism.bench",
    "prism.bench.tasks",
]


def test_version():
    assert prism.__version__


def test_subpackages_import():
    for name in SUBPACKAGES:
        importlib.import_module(name)
