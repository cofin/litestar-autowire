"""Tests for :class:`litestar_autowire.AutowireConfig`."""

import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from litestar import Request, Router

from litestar_autowire import AutowireConfig, AutowireContext, AutowireIntegration, QueuesIntegration
from tests.unit.helpers import create_domain_package, install_recording_queues, write_file


def test_autowire_config_normalizes_and_validates_integrations() -> None:
    config = AutowireConfig(integrations="queues")

    assert tuple(integration.name for integration in config.integrations) == ("queues",)
    assert config.integration_enabled("queues")
    assert not config.integration_enabled("custom")

    with pytest.raises(ValueError, match="Unsupported Autowire integration"):
        AutowireConfig(integrations=["not-installed-by-default"])

    with pytest.raises(ValueError, match="Duplicate Autowire integration name"):
        AutowireConfig(integrations=["queues", "queues"])

    with pytest.raises(TypeError, match="feature_filter must be a callable"):
        AutowireConfig(feature_filter=cast("Any", "accounts"))


def test_autowire_config_accepts_custom_integration_objects() -> None:
    class CustomIntegration:
        name = "custom"

        def on_autowire(self, context: AutowireContext) -> None:
            assert isinstance(context.config, AutowireConfig)

    integration: AutowireIntegration = CustomIntegration()
    config = AutowireConfig(integrations=integration)

    assert config.integrations == (integration,)
    assert config.integration_enabled("custom")


@pytest.mark.parametrize("bad_integrations", [[object()], 123])
def test_autowire_config_rejects_invalid_integration_inputs(bad_integrations: Any) -> None:
    with pytest.raises(TypeError):
        AutowireConfig(integrations=bad_integrations)


def test_autowire_config_rejects_whitespace_custom_integration_name() -> None:
    class BlankIntegration:
        name = "   "

        def on_autowire(self, context: AutowireContext) -> None:
            assert isinstance(context.config, AutowireConfig)

    with pytest.raises(TypeError, match="Autowire integration objects"):
        AutowireConfig(integrations=[BlankIntegration()])


def test_autowire_config_rejects_custom_integration_builtin_name_collisions() -> None:
    class QueuesExtension:
        name = "queues"

        def on_autowire(self, context: AutowireContext) -> None:
            assert isinstance(context.config, AutowireConfig)

    with pytest.raises(ValueError, match="conflict with built-in integration"):
        AutowireConfig(integrations=[QueuesExtension()])

    config = AutowireConfig(integrations=[QueuesIntegration()])
    assert config.integration_enabled("queues")


def test_autowire_config_accepts_typed_router_and_hooks() -> None:
    def before_hook(request: Request[Any, Any, Any]) -> None:
        assert request is not None

    async def after_hook(request: Request[Any, Any, Any]) -> None:
        assert request is not None

    config = AutowireConfig(
        domain_packages="example_app.features",
        router_class=Router,
        before_request=before_hook,
        after_response=after_hook,
        provider_modules="providers",
    )

    assert config.domain_packages == ("example_app.features",)
    assert config.provider_modules == ("providers",)
    assert config.router_class is Router
    assert config.before_request is before_hook
    assert config.after_response is after_hook


def test_config_resolves_packages_discovers_objects_and_loads_queue_tasks_without_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing")
    write_file(tmp_path / "example_app" / "features" / "accounts" / "providers.py", "SERVICE_ID = 'accounts'\n")
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "__init__.py",
        'raise RuntimeError("excluded billing package must not be imported")',
    )
    calls = install_recording_queues(monkeypatch)
    config = AutowireConfig(
        domain_packages=("example_app.features",), exclude_features=("billing",), force_reload_tasks=True
    )

    def find_service_ids(module: ModuleType) -> list[str]:
        service_id = getattr(module, "SERVICE_ID", None)
        return [service_id] if isinstance(service_id, str) else []

    assert config.resolve_feature_packages() == ("example_app.features", "example_app.features.accounts")
    assert config.discover("providers", find_service_ids) == ["accounts"]
    assert config.load_queue_tasks() == ("accounts.send_email",)
    assert calls == [("example_app.features.accounts", "jobs", True)]
    assert "example_app.features.billing" not in sys.modules
