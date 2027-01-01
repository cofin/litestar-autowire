"""Tests for external dependency injection frameworks using generic Autowire seams."""

import importlib
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import dishka
import pytest
import svcs
from dishka.integrations.litestar import DishkaRouter, inject, inject_websocket, setup_dishka
from litestar import Litestar
from litestar.exceptions import ImproperlyConfiguredException
from litestar.middleware import ASGIMiddleware
from litestar.testing import TestClient
from litestar.types import ASGIApp, Receive, Scope, Send

from litestar_autowire import AutowireConfig, AutowireLoader, AutowirePlugin, HandlerWrapper
from litestar_autowire._compat import IS_LITESTAR_V2
from tests.unit.helpers import create_domain_package, write_file


def _find_dishka_providers(module: ModuleType) -> list[dishka.Provider]:
    return [
        value for name, value in vars(module).items() if not name.startswith("_") and isinstance(value, dishka.Provider)
    ]


def _find_svcs_registrars(module: ModuleType) -> list[Any]:
    register = getattr(module, "register", None)
    return [register] if callable(register) else []


class _SvcsContainerMiddleware(ASGIMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send, next_app: ASGIApp) -> None:
        registry = cast("svcs.Registry", scope["app"].state["svcs_registry"])
        async with svcs.Container(registry) as container:
            cast("dict[str, Any]", scope).setdefault("state", {})["svcs_container"] = container
            await next_app(scope, receive, send)


def test_dishka_http_websocket_and_listener_integration_via_handler_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="dishka_app")
    write_file(
        tmp_path / "dishka_app" / "features" / "accounts" / "providers.py",
        """
        from dishka import Provider, Scope, provide

        class AccountsProvider(Provider):
            @provide(scope=Scope.REQUEST)
            def request_greeting(self) -> str:
                return "hello-http"

            @provide(scope=Scope.SESSION)
            def session_greeting(self) -> bytes:
                return b"hello-ws"

        provider = AccountsProvider()
        """,
    )
    write_file(
        tmp_path / "dishka_app" / "features" / "accounts" / "controllers.py",
        """
        import threading
        from dishka.integrations.litestar import FromDishka
        from litestar import Controller, WebSocket, get, websocket, websocket_listener

        class AccountController(Controller):
            path = "/accounts"

            @get("/async")
            async def async_hello(self, greeting: FromDishka[str]) -> dict[str, str]:
                return {"greeting": greeting, "thread": threading.current_thread().name}

            @get("/sync-threaded", sync_to_thread=True)
            def sync_threaded_hello(self, greeting: FromDishka[str]) -> dict[str, str]:
                return {"greeting": f"threaded:{greeting}", "thread": threading.current_thread().name}

            @get("/plain", opt={"plain": True}, sync_to_thread=False)
            def plain_hello(self) -> dict[str, str]:
                return {"greeting": "plain"}

            @websocket("/ws")
            async def ws_hello(self, socket: WebSocket, greeting: FromDishka[bytes]) -> None:
                await socket.accept()
                await socket.send_json({"greeting": greeting.decode()})
                await socket.close()

            @websocket_listener("/echo")
            async def ws_echo(self, data: str, greeting: FromDishka[bytes]) -> str:
                return f"{greeting.decode()}:{data}"
        """,
    )

    config = AutowireConfig(
        domain_packages="dishka_app.features",
        integrations=[
            HandlerWrapper(
                name="di",
                http=inject,
                websocket=inject_websocket,
                should_wrap=lambda handler: not handler.opt.get("plain", False),
            )
        ],
    )
    providers = config.discover("providers", _find_dishka_providers)
    container = dishka.make_async_container(*providers)

    @asynccontextmanager
    async def lifespan(_app: Litestar) -> AsyncGenerator[None, None]:
        try:
            yield
        finally:
            await container.close()

    app = Litestar(lifespan=[lifespan], plugins=[AutowirePlugin(config)])
    setup_dishka(container, app)

    with TestClient(app=app) as client:
        async_body = client.get("/accounts/async").json()
        threaded_body = client.get("/accounts/sync-threaded").json()
        assert async_body["greeting"] == "hello-http"
        assert threaded_body["greeting"] == "threaded:hello-http"
        assert threaded_body["thread"] != async_body["thread"]
        assert client.get("/accounts/plain").json() == {"greeting": "plain"}
        with client.websocket_connect("/accounts/ws") as ws:
            assert ws.receive_json() == {"greeting": "hello-ws"}
        with client.websocket_connect("/accounts/echo") as ws:
            ws.send_text("ping")
            assert ws.receive_text() == "hello-ws:ping"

    if IS_LITESTAR_V2:
        plain_app = Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages="dishka_app.features"))])
        with TestClient(app=plain_app) as plain_client:
            assert plain_client.get("/accounts/plain").json() == {"greeting": "plain"}
    else:
        with pytest.raises(ImproperlyConfiguredException, match="greeting"):
            Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages="dishka_app.features"))])


def test_dishka_router_class_directly_on_litestar_v2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not IS_LITESTAR_V2:
        pytest.skip("Upstream DishkaRouter relies on Litestar 2 Router.register.")
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="dishka_app")
    write_file(
        tmp_path / "dishka_app" / "features" / "accounts" / "controllers.py",
        """
        from dishka.integrations.litestar import FromDishka
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def index(self, greeting: FromDishka[str]) -> dict[str, str]:
                return {"greeting": greeting}
        """,
    )

    write_file(
        tmp_path / "dishka_app" / "features" / "accounts" / "providers.py",
        """
        from dishka import Provider, Scope, provide

        class SimpleProvider(Provider):
            @provide(scope=Scope.REQUEST)
            def greeting(self) -> str:
                return "via-router"

        provider = SimpleProvider()
        """,
    )
    config = AutowireConfig(domain_packages="dishka_app.features", router_class=DishkaRouter)
    container = dishka.make_async_container(*config.discover("providers", _find_dishka_providers))

    @asynccontextmanager
    async def lifespan(_app: Litestar) -> AsyncGenerator[None, None]:
        try:
            yield
        finally:
            await container.close()

    app = Litestar(lifespan=[lifespan], plugins=[AutowirePlugin(config)])
    setup_dishka(container, app)

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"greeting": "via-router"}


def test_svcs_domain_provider_discovery_via_config_discover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing", "legacy", root_name="svcs_app")
    write_file(
        tmp_path / "svcs_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("excluded legacy feature must not be imported")',
    )
    write_file(
        tmp_path / "svcs_app" / "features" / "accounts" / "providers.py",
        """
        import svcs

        CLOSED: list[str] = []

        class AccountsService:
            def greeting(self) -> str:
                return "svcs-accounts"

        def register(registry: svcs.Registry) -> None:
            def factory() -> AccountsService:
                return AccountsService()

            def cleanup() -> None:
                CLOSED.append("accounts")

            registry.register_factory(AccountsService, factory, on_registry_close=cleanup)
        """,
    )
    write_file(
        tmp_path / "svcs_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, Request, get
        from svcs_app.features.accounts.providers import AccountsService

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def index(self, request: Request) -> dict[str, str]:
                service = await request.state["svcs_container"].aget(AccountsService)
                return {"service": service.greeting()}
        """,
    )
    write_file(
        tmp_path / "svcs_app" / "features" / "billing" / "providers.py",
        """
        import svcs

        class BillingService:
            def currency(self) -> str:
                return "USD"

        def register(registry: svcs.Registry) -> None:
            registry.register_value(BillingService, BillingService())
        """,
    )
    write_file(
        tmp_path / "svcs_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller, Request, get
        from svcs_app.features.billing.providers import BillingService

        class BillingController(Controller):
            path = "/billing"

            @get("/")
            async def index(self, request: Request) -> dict[str, str]:
                service = await request.state["svcs_container"].aget(BillingService)
                return {"currency": service.currency()}
        """,
    )

    config = AutowireConfig(domain_packages="svcs_app.features", exclude_features=("legacy",))
    registrars = config.discover("providers", _find_svcs_registrars)

    @asynccontextmanager
    async def svcs_lifespan(app: Litestar) -> AsyncGenerator[None, None]:
        async with svcs.Registry() as registry:
            for registrar in registrars:
                registrar(registry)
            app.state["svcs_registry"] = registry
            yield

    app = Litestar(lifespan=[svcs_lifespan], middleware=[_SvcsContainerMiddleware()], plugins=[AutowirePlugin(config)])

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"service": "svcs-accounts"}
        assert client.get("/billing/").json() == {"currency": "USD"}

    accounts_providers = importlib.import_module("svcs_app.features.accounts.providers")
    assert accounts_providers.CLOSED == ["accounts"]
    assert "svcs_app.features.legacy" not in sys.modules


def test_svcs_domain_provider_discovery_via_autowire_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="svcs_app")
    write_file(
        tmp_path / "svcs_app" / "features" / "accounts" / "providers.py",
        """
        import svcs

        class GreetingService:
            def message(self) -> str:
                return "via-loader"

        def register(registry: svcs.Registry) -> None:
            registry.register_value(GreetingService, GreetingService())
        """,
    )
    write_file(
        tmp_path / "svcs_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, Request, get
        from svcs_app.features.accounts.providers import GreetingService

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def index(self, request: Request) -> dict[str, str]:
                service = await request.state["svcs_container"].aget(GreetingService)
                return {"message": service.message()}
        """,
    )

    registrars: list[Any] = []

    def collect_registrar(module_path: str) -> None:
        module = importlib.import_module(module_path)
        register = getattr(module, "register", None)
        if callable(register):
            registrars.append(register)

    @asynccontextmanager
    async def svcs_lifespan(app: Litestar) -> AsyncGenerator[None, None]:
        async with svcs.Registry() as registry:
            for registrar in registrars:
                registrar(registry)
            app.state["svcs_registry"] = registry
            yield

    app = Litestar(
        lifespan=[svcs_lifespan],
        middleware=[_SvcsContainerMiddleware()],
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages="svcs_app.features",
                    integrations=[AutowireLoader(name="svcs", modules="providers", loader=collect_registrar)],
                )
            )
        ],
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"message": "via-loader"}
