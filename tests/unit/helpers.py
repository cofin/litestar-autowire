"""Shared typed helpers for unit tests."""

import importlib
import sys
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Any, cast

import pytest
from litestar.config.app import AppConfig
from litestar.plugins import InitPlugin

__all__ = (
    "LOGGING_KWARGS",
    "FakeQueuePlugin",
    "create_domain_package",
    "install_fake_module",
    "install_recording_queues",
    "prepend_syspath",
    "run_startup_hooks",
    "write_file",
)


def _logging_kwargs() -> dict[str, Any]:
    """Return app kwargs that keep the root logger untouched where Litestar supports it."""
    try:
        logging_config = importlib.import_module("litestar.logging.config")
    except ImportError:
        return {}
    return {"logging_config": logging_config.LoggingConfig(configure_root_logger=False)}


LOGGING_KWARGS: dict[str, Any] = _logging_kwargs()


def write_file(path: Path, content: str = "") -> None:
    """Create parent directories and write dedented UTF-8 text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(content), encoding="utf-8")


def prepend_syspath(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Prepend ``path`` onto ``sys.path`` for the duration of a test."""
    cast("Any", monkeypatch).syspath_prepend(str(path))


def create_domain_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *features: str, root_name: str = "example_app"
) -> None:
    """Create a synthetic domain package tree on ``sys.path``."""
    write_file(tmp_path / root_name / "__init__.py")
    write_file(tmp_path / root_name / "features" / "__init__.py")
    feature_names = features or ("accounts",)
    for feature in feature_names:
        write_file(tmp_path / root_name / "features" / feature / "__init__.py")
    prepend_syspath(monkeypatch, tmp_path)


def install_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> ModuleType:
    """Register a synthetic module in ``sys.modules`` with typed attribute assignment."""
    module = ModuleType(name)
    for attr_name, value in attrs.items():
        setattr(module, attr_name, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def install_recording_queues(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, bool]]:
    """Install a recording ``litestar_queues`` stand-in and return its call log."""
    calls: list[tuple[str, str, bool]] = []

    def discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        calls.append((package, subpackage, force_reload))
        return ("accounts.send_email",)

    install_fake_module(monkeypatch, "litestar_queues", discover_tasks=discover_tasks)
    return calls


def run_startup_hooks(app_config: AppConfig) -> None:
    """Execute sync startup hooks registered on ``app_config``."""
    for hook in app_config.on_startup:
        cast("Any", hook)()


class FakeQueuePlugin(InitPlugin):
    """Minimal stand-in matching ``litestar_queues.plugin.QueuePlugin`` MRO metadata."""

    def on_app_init(self, app_config: AppConfig) -> AppConfig:
        return app_config


FakeQueuePlugin.__name__ = "QueuePlugin"
FakeQueuePlugin.__module__ = "litestar_queues.plugin"
