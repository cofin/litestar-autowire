"""Tests for :class:`litestar_autowire.AutowirePlugin`."""

import importlib
import logging
from pathlib import Path
from typing import Any, cast

import pytest
from litestar import Controller, Litestar, Request, Router
from litestar.config.app import AppConfig
from litestar.testing import TestClient

from litestar_autowire import AutowireConfig, AutowireContext, AutowirePlugin
from tests.unit.helpers import (
    LOGGING_KWARGS,
    create_domain_package,
    install_recording_queues,
    run_startup_hooks,
    write_file,
)


def test_autowire_plugin_default_config_is_noop() -> None:
    plugin = AutowirePlugin()
    app = Litestar(plugins=[plugin])

    assert app.plugins.get(AutowirePlugin) is plugin


def test_autowire_plugin_discovers_controllers_listeners_and_hooks_across_regular_and_namespace_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"domain": "accounts"}
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "routes.py",
        """
        from litestar import Controller, get

        class BillingController(Controller):
            path = "/billing"

            @get("/", sync_to_thread=False)
            def list_billing(self) -> dict[str, str]:
                return {"domain": "billing"}
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        RECEIVED: list[str] = []

        @listener("account.created")
        async def on_account_created(account_id: str) -> None:
            RECEIVED.append(account_id)
        """,
    )
    write_file(
        tmp_path / "namespace_app" / "features" / "reports" / "controllers.py",
        """
        from litestar import Controller, get

        class ReportsController(Controller):
            path = "/reports"

            @get("/", sync_to_thread=False)
            def list_reports(self) -> dict[str, str]:
                return {"domain": "reports"}
        """,
    )

    hook_trace: list[str] = []

    def before_hook(request: Request[Any, Any, Any]) -> None:
        hook_trace.append(f"before:{request.url.path}")

    def after_hook(request: Request[Any, Any, Any]) -> None:
        hook_trace.append(f"after:{request.url.path}")

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features", "namespace_app.features"),
                    before_request=before_hook,
                    after_response=after_hook,
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"domain": "accounts"}
        assert client.get("/billing/").json() == {"domain": "billing"}
        assert client.get("/reports/").json() == {"domain": "reports"}
        app.emit("account.created", account_id="acct-1")

    events_module = importlib.import_module("example_app.features.accounts.events")
    assert events_module.RECEIVED == ["acct-1"]
    assert hook_trace[:2] == ["before:/accounts", "after:/accounts"]


def test_autowire_plugin_uses_configured_router_class(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"ok": "yes"}
        """,
    )
    constructed: list[str] = []

    class CustomRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            constructed.append(str(kwargs.get("path", "")))
            cast("Any", super()).__init__(*args, **kwargs)

    app = Litestar(
        plugins=[AutowirePlugin(AutowireConfig(domain_packages="example_app.features", router_class=CustomRouter))]
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"ok": "yes"}
    assert constructed == ["/"]


def test_autowire_plugin_cache_is_instance_scoped_and_clearable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def index(self) -> dict[str, str]:
                return {"domain": "accounts"}
        """,
    )

    plugin_one = AutowirePlugin(AutowireConfig(domain_packages="example_app.features"))
    plugin_two = AutowirePlugin(AutowireConfig(domain_packages="example_app.features"))

    app_one = Litestar(plugins=[plugin_one])
    with TestClient(app=app_one) as client:
        assert client.get("/accounts/").status_code == 200
        assert client.get("/billing/").status_code == 404

    write_file(tmp_path / "example_app" / "features" / "billing" / "__init__.py")
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller, get

        class BillingController(Controller):
            path = "/billing"

            @get("/", sync_to_thread=False)
            def index(self) -> dict[str, str]:
                return {"domain": "billing"}
        """,
    )
    importlib.invalidate_caches()

    cached_app = Litestar(plugins=[plugin_one])
    with TestClient(app=cached_app) as client:
        assert client.get("/billing/").status_code == 404

    isolated_app = Litestar(plugins=[plugin_two])
    with TestClient(app=isolated_app) as client:
        assert client.get("/billing/").json() == {"domain": "billing"}

    plugin_one.clear_cache()
    refreshed_app = Litestar(plugins=[plugin_one])
    with TestClient(app=refreshed_app) as client:
        assert client.get("/billing/").json() == {"domain": "billing"}


def test_autowire_plugin_defers_logging_without_retaining_plugin_and_supports_silencing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def index(self) -> dict[str, str]:
                return {"ok": "yes"}
        """,
    )

    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        plugin = AutowirePlugin(AutowireConfig(domain_packages="example_app.features"))
        app_config = plugin.on_app_init(AppConfig())
        assert len(app_config.on_startup) == 1
        assert not any(record.message.startswith("Autowire discovery complete") for record in caplog.records)

        hook = app_config.on_startup[0]
        closure_values = [cell.cell_contents for cell in (getattr(hook, "__closure__", None) or ())]
        assert not any(value is plugin for value in closure_values)

        run_startup_hooks(app_config)

    messages = [record.message for record in caplog.records]
    assert "Autowire discovery complete: controllers=1 domains=1 listeners=0 tasks=0" in messages
    assert "Autowire controller inventory by domain: {'accounts': ['AccountController']}" in messages

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        quiet_app = Litestar(
            **LOGGING_KWARGS,
            plugins=[AutowirePlugin(AutowireConfig(domain_packages="example_app.features", log_discovered=False))],
        )
        with TestClient(app=quiet_app):
            pass

    assert not any(record.message.startswith("Autowire discovery complete") for record in caplog.records)


def test_autowire_plugin_warns_when_no_controllers_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)

    with caplog.at_level(logging.WARNING, logger="litestar_autowire.plugin"):
        Litestar(**LOGGING_KWARGS, plugins=[AutowirePlugin(AutowireConfig(domain_packages="example_app.features"))])

    assert any("Autowire discovered no controllers" in record.message for record in caplog.records)


def test_autowire_plugin_domain_inventory_handles_root_nested_and_unknown_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "controllers.py",
        """
        from litestar import Controller

        class RootController(Controller):
            path = "/root"
        """,
    )
    write_file(
        tmp_path / "nested_app" / "__init__.py",
        """
        from litestar import Controller

        class PackageRootController(Controller):
            path = "/pkg-root"
        """,
    )
    write_file(tmp_path / "nested_app" / "sub" / "__init__.py", "")
    write_file(tmp_path / "nested_app" / "sub" / "items" / "__init__.py", "")
    write_file(
        tmp_path / "nested_app" / "sub" / "items" / "controllers.py",
        """
        from litestar import Controller

        class ItemsController(Controller):
            path = "/items"
        """,
    )

    pkg_root_mod = importlib.import_module("nested_app")

    class ExternalController(Controller):
        __module__ = "elsewhere.routes"
        path = "/external"

    class ExtraControllerIntegration:
        name = "extra-controllers"

        def on_autowire(self, context: AutowireContext) -> None:
            context.controllers.extend([pkg_root_mod.PackageRootController, ExternalController])

    plugin = AutowirePlugin(
        AutowireConfig(
            domain_packages=("example_app.features", "nested_app", "nested_app.sub"),
            integrations=[ExtraControllerIntegration()],
        )
    )
    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        app_config = plugin.on_app_init(AppConfig())
        run_startup_hooks(app_config)

    expected = (
        "Autowire controller inventory by domain: "
        "{'features': ['RootController'], 'items': ['ItemsController'], "
        "'nested_app': ['PackageRootController'], 'unknown': ['ExternalController']}"
    )
    assert any(record.message == expected for record in caplog.records)


def test_autowire_plugin_warns_on_unmatched_include_features_and_memoizes_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def index(self) -> dict[str, str]:
                return {"ok": "accounts"}
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("accounts.created")
        async def on_created(data: object) -> None:
            return None
        """,
    )
    install_recording_queues(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="litestar_autowire.plugin"):
        Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(domain_packages="example_app.features", include_features=("accounts", "missing_one"))
                )
            ],
        )

    assert any("missing_one" in record.message for record in caplog.records)

    calls: list[str] = []

    def track_filter(feature_name: str) -> bool:
        calls.append(feature_name)
        return feature_name == "accounts"

    Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages="example_app.features", feature_filter=track_filter, integrations=["queues"]
                )
            )
        ]
    )

    assert calls == ["accounts", "billing"]
