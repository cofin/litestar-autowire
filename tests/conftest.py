"""Shared pytest configuration."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from litestar_autowire import clear_autowire_cache

SYNTHETIC_MODULE_PREFIXES = (
    "broken_app",
    "example_app",
    "example_loader",
    "missing_autowire_app",
    "namespace_app",
    "nested_app",
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Apply the unit marker to tests under ``tests/unit``."""
    for item in items:
        if "unit" in Path(item.path).parts:
            item.add_marker(pytest.mark.unit)


@pytest.fixture(autouse=True)
def _isolate_autowire_state() -> Iterator[None]:
    """Reset discovery caches and synthetic test modules around every test."""
    _purge_synthetic_modules()
    clear_autowire_cache()
    try:
        yield
    finally:
        clear_autowire_cache()
        _purge_synthetic_modules()


def _purge_synthetic_modules() -> None:
    for module_name in list(sys.modules):
        if any(module_name == prefix or module_name.startswith(f"{prefix}.") for prefix in SYNTHETIC_MODULE_PREFIXES):
            del sys.modules[module_name]
