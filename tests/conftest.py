"""Shared pytest configuration."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

SYNTHETIC_MODULE_PREFIXES = (
    "broken_app",
    "example_app",
    "example_loader",
    "namespace_app",
    "nested_app",
    "svcs_app",
    "dishka_app",
    "provider_app",
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Apply the unit marker to tests under ``tests/unit``."""
    for item in items:
        if "unit" in Path(item.path).parts:
            item.add_marker(pytest.mark.unit)


@pytest.fixture(autouse=True)
def _isolate_synthetic_modules() -> Iterator[None]:
    """Purge synthetic test packages from ``sys.modules`` around every test."""
    _purge_synthetic_modules()
    try:
        yield
    finally:
        _purge_synthetic_modules()


def _purge_synthetic_modules() -> None:
    for module_name in list(sys.modules):
        if any(module_name == prefix or module_name.startswith(f"{prefix}.") for prefix in SYNTHETIC_MODULE_PREFIXES):
            del sys.modules[module_name]
