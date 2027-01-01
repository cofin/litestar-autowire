"""Tests for Autowire integrations, loaders, and handler wrappers."""

import asyncio
import functools
import importlib
import inspect
import logging
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from litestar import Controller, Litestar, Router, get
from litestar.events import listener
from litestar.handlers import BaseRouteHandler, HTTPRouteHandler
from litestar.testing import TestClient
from litestar.utils.sync import AsyncCallable

from litestar_autowire import (
    AutowireConfig,
    AutowireContext,
    AutowireLoader,
    AutowirePlugin,
    HandlerWrapper,
    QueuesIntegration,
)
from litestar_autowire._compat import IS_LITESTAR_V2, get_handler_fn, outermost_dependency_scope
from litestar_autowire._internal import normalize_async_callable
from litestar_autowire.integrations import resolve_dotted_callable
from tests.unit.helpers import (
    LOGGING_KWARGS,
    FakeQueuePlugin,
    create_domain_package,
    install_fake_module,
    install_recording_queues,
    write_file,
)


def test_autowire_context_record_task_count_validation() -> None:
    class BadTaskCountIntegration:
        name = "bad-count"

        def __init__(self, value: Any) -> None:
            self.value = value

        def on_autowire(self, context: AutowireContext) -> None:
            context.record_task_count(self.value)

    with pytest.raises(TypeError, match="must be an integer"):
        Litestar(plugins=[AutowirePlugin(AutowireConfig(integrations=[BadTaskCountIntegration(True)]))])

    with pytest.raises(ValueError, match="zero or greater"):
        Litestar(plugins=[AutowirePlugin(AutowireConfig(integrations=[BadTaskCountIntegration(-1)]))])


def test_custom_integration_sets_app_config_state_on_v2_and_v3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch)

    class InventoryIntegration:
        name = "inventory"

        def on_autowire(self, context: AutowireContext) -> None:
            context.app_config.state["autowire_domain_packages"] = context.config.domain_packages

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    discover_controllers=False,
                    discover_listeners=False,
                    integrations=[InventoryIntegration()],
                )
            )
        ]
    )

    assert app.state["autowire_domain_packages"] == ("example_app.features",)


def test_autowire_plugin_runs_custom_integrations_and_logs_post_integration_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)

    class DynamicController(Controller):
        path = "/dynamic"

        @get("/", sync_to_thread=False)
        def index(self) -> dict[str, str]:
            return {"dynamic": "ok"}

    @listener("dynamic.event")
    async def dynamic_listener(data: object) -> None:
        return None

    class CustomRouteIntegration:
        name = "custom-route"

        def on_autowire(self, context: AutowireContext) -> None:
            context.controllers.append(DynamicController)
            context.listeners.append(dynamic_listener)
            context.record_task_count(2)

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=["example_app.features"],
                        discover_controllers=True,
                        discover_listeners=True,
                        integrations=[CustomRouteIntegration()],
                    )
                )
            ],
        )
        with TestClient(app=app) as client:
            response = client.get("/dynamic/")

    assert response.status_code == 200
    assert response.json() == {"dynamic": "ok"}
    assert len(app.event_emitter.listeners["dynamic.event"]) == 1
    discovery_summary = next(
        record for record in caplog.records if record.message.startswith("Autowire discovery complete")
    )
    assert discovery_summary.message == "Autowire discovery complete: controllers=1 domains=1 listeners=1 tasks=2"


def test_autowire_loader_validation_and_deduplication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def noop_loader(_path: str) -> None:
        return None

    with pytest.raises(ValueError, match="non-empty name"):
        AutowireLoader(name="   ", modules="jobs", loader=noop_loader)
    with pytest.raises(ValueError, match="non-empty dotted callable"):
        AutowireLoader(name="jobs", modules="jobs", loader="  ")
    with pytest.raises(TypeError, match="callable or dotted callable"):
        AutowireLoader(name="jobs", modules="jobs", loader=cast("Any", 123))

    create_domain_package(tmp_path, monkeypatch)
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
    calls: list[str] = []

    def load_jobs(module_path: str) -> int:
        calls.append(module_path)
        return 1

    loader = AutowireLoader(name="example_jobs", modules=("jobs", "jobs"), loader=load_jobs)
    assert loader.modules == ("jobs",)

    Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=["example_app.features"],
                    discover_controllers=False,
                    discover_listeners=False,
                    integrations=[loader],
                )
            )
        ]
    )

    assert calls == ["example_app.features.accounts.jobs"]


def test_autowire_loader_resolves_dotted_loader_strings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
    write_file(
        tmp_path / "example_loader.py",
        """
        CALLED = []
        NOT_CALLABLE = 42

        class Registry:
            @staticmethod
            def load_jobs(module_path: str) -> None:
                CALLED.append(module_path)

        def load_jobs(module_path: str) -> None:
            CALLED.append(module_path)
        """,
    )

    Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=["example_app.features"],
                    discover_controllers=False,
                    discover_listeners=False,
                    integrations=[
                        AutowireLoader(name="example_jobs", modules="jobs", loader="example_loader:load_jobs"),
                        AutowireLoader(
                            name="example_class_jobs", modules="jobs", loader="example_loader:Registry.load_jobs"
                        ),
                    ],
                )
            )
        ]
    )

    loader_module = importlib.import_module("example_loader")
    assert loader_module.CALLED == ["example_app.features.accounts.jobs", "example_app.features.accounts.jobs"]
    assert resolve_dotted_callable("example_loader.load_jobs") is loader_module.load_jobs

    with pytest.raises(ValueError, match=r"pkg\.module:func"):
        resolve_dotted_callable(".relative:func")
    with pytest.raises(ValueError, match=r"pkg\.module:func"):
        resolve_dotted_callable("invalid")
    with pytest.raises(ValueError, match=r"pkg\.module:func"):
        resolve_dotted_callable("example_loader:Registry..load_jobs")
    with pytest.raises(ValueError, match="Could not import module"):
        resolve_dotted_callable("missing_autowire_app.loader:func")
    with pytest.raises(ValueError, match="does not define"):
        resolve_dotted_callable("example_loader:missing_attr")
    with pytest.raises(TypeError, match="is not callable"):
        resolve_dotted_callable("example_loader:NOT_CALLABLE")

    write_file(tmp_path / "broken_app" / "__init__.py")
    write_file(tmp_path / "broken_app" / "loader.py", "import missing_loader_dep\n")
    with pytest.raises(ModuleNotFoundError) as exc_info:
        resolve_dotted_callable("broken_app.loader:load_jobs")
    assert exc_info.value.name == "missing_loader_dep"


def test_autowire_loader_reraises_missing_dependency_from_existing_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "jobs.py",
        """
        import missing_autowire_job_dependency
        """,
    )
    calls: list[str] = []

    def load_jobs(module_path: str) -> None:
        calls.append(module_path)

    with pytest.raises(ModuleNotFoundError) as exc_info:
        Litestar(
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=["example_app.features"],
                        discover_controllers=False,
                        discover_listeners=False,
                        integrations=[AutowireLoader(name="example_jobs", modules="jobs", loader=load_jobs)],
                    )
                )
            ]
        )

    assert exc_info.value.name == "missing_autowire_job_dependency"
    assert calls == []


def test_autowire_loader_ignores_bool_return_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

    def bool_loader(_module_path: str) -> bool:
        return True

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=("example_app.features",),
                        discover_controllers=False,
                        discover_listeners=False,
                        integrations=[AutowireLoader(name="bool_jobs", modules="jobs", loader=bool_loader)],
                    )
                )
            ],
        )
        with TestClient(app=app):
            pass

    summary = next(record for record in caplog.records if record.message.startswith("Autowire discovery complete"))
    assert summary.message == "Autowire discovery complete: controllers=0 domains=0 listeners=0 tasks=0"


def test_handler_wrapper_validation() -> None:
    def identity(fn: Callable[..., Any]) -> Callable[..., Any]:
        return fn

    with pytest.raises(ValueError, match="non-empty name"):
        HandlerWrapper(name="   ", http=identity)
    with pytest.raises(ValueError, match="at least one of 'http' or 'websocket'"):
        HandlerWrapper(name="empty")
    with pytest.raises(TypeError, match=r"HandlerWrapper\.http"):
        HandlerWrapper(name="bad", http=cast("Any", 123))
    with pytest.raises(TypeError, match=r"HandlerWrapper\.websocket"):
        HandlerWrapper(name="bad", websocket=cast("Any", 123))
    with pytest.raises(TypeError, match=r"HandlerWrapper\.should_wrap"):
        HandlerWrapper(name="bad", http=identity, should_wrap=cast("Any", "nope"))


def test_handler_wrapper_wraps_sync_and_async_http_and_websocket_without_mutating_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, WebSocket, get, websocket

        class AccountController(Controller):
            path = "/accounts"

            @get("/sync", sync_to_thread=False)
            def sync_endpoint(self) -> dict[str, str]:
                return {"mode": "sync"}

            @get("/skip", opt={"skip_wrap": True})
            async def skipped_endpoint(self) -> dict[str, str]:
                return {"mode": "skip"}

            @websocket("/ws")
            async def ws_endpoint(self, socket: WebSocket) -> None:
                await socket.accept()
                await socket.send_json({"ws": "base"})
                await socket.close()
        """,
    )
    events: list[str] = []

    def wrap_http(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            events.append("http")
            result = fn(*args, **kwargs)
            return {"wrapped": result["mode"]}

        return wrapped

    def wrap_ws(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            events.append("ws")
            return await fn(*args, **kwargs)

        return wrapped

    def should_wrap(handler: BaseRouteHandler) -> bool:
        return not handler.opt.get("skip_wrap", False)

    router_hits: list[str] = []

    class RecordingRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            router_hits.append("recording")
            cast("Any", super()).__init__(*args, **kwargs)

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    router_class=RecordingRouter,
                    integrations=[
                        HandlerWrapper(name="di", http=wrap_http, websocket=wrap_ws, should_wrap=should_wrap)
                    ],
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/sync").json() == {"wrapped": "sync"}
        assert client.get("/accounts/skip").json() == {"mode": "skip"}
        with client.websocket_connect("/accounts/ws") as ws:
            assert ws.receive_json() == {"ws": "base"}

    assert router_hits == ["recording"]
    assert events == ["http", "ws"]

    plain_app = Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",)))])
    with TestClient(app=plain_app) as plain_client:
        assert plain_client.get("/accounts/sync").json() == {"mode": "sync"}
    if not IS_LITESTAR_V2:
        assert "litestar_autowire._v2" not in sys.modules


def test_handler_wrapper_composes_multiple_wrappers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get, websocket_listener

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def index(self) -> dict[str, list[str]]:
                return {"trace": ["handler"]}

            @websocket_listener("/echo")
            def echo(self, data: str) -> str:
                return f"base:{data}"
        """,
    )

    def make_wrapper(tag: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def _wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            async def wrapped(*args: Any, **kwargs: Any) -> dict[str, list[str]]:
                result = cast("dict[str, list[str]]", await fn(*args, **kwargs))
                return {"trace": [*result["trace"], tag]}

            return wrapped

        return _wrap

    def make_ws_wrapper(tag: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def _wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            async def wrapped(*args: Any, **kwargs: Any) -> str:
                result = fn(*args, **kwargs)
                resolved = await result if hasattr(result, "__await__") else result
                return f"{resolved}:{tag}"

            return wrapped

        return _wrap

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    integrations=[
                        HandlerWrapper(name="first", http=make_wrapper("first"), websocket=make_ws_wrapper("first")),
                        HandlerWrapper(name="second", http=make_wrapper("second"), websocket=make_ws_wrapper("second")),
                    ],
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        body = client.get("/accounts/").json()
        with client.websocket_connect("/accounts/echo") as ws:
            ws.send_text("hi")
            echoed = ws.receive_text()

    assert set(body["trace"]) == {"handler", "first", "second"}
    assert body["trace"][0] == "handler"
    assert echoed.startswith("base:hi:")
    assert set(echoed.split(":")[2:]) == {"first", "second"}


def test_handler_wrapper_preserves_sync_to_thread_self_binding_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        import threading
        from litestar import Controller, get

        class BlockingController(Controller):
            path = "/blocking"
            label = "bound-self"

            @get("/work", sync_to_thread=True)
            def blocking_work(self) -> dict[str, str]:
                return {"label": self.label, "thread": threading.current_thread().name}

            @get("/loop")
            async def loop_info(self) -> dict[str, str]:
                return {"thread": threading.current_thread().name}
        """,
    )
    wrapped_names: list[str] = []

    def wrap_http(fn: Callable[..., Any]) -> Callable[..., Any]:
        wrapped_names.append(fn.__name__)

        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            return await fn(*args, **kwargs)

        return wrapped

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    integrations=[HandlerWrapper(name="wrap", http=wrap_http)],
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        work_body = client.get("/blocking/work").json()
        loop_body = client.get("/blocking/loop").json()

    assert set(wrapped_names) == {"blocking_work", "loop_info"}
    assert work_body["label"] == "bound-self"
    assert work_body["thread"] != loop_body["thread"]


def test_get_handler_fn_unwraps_standalone_sync_to_thread_handler() -> None:
    @get("/standalone", sync_to_thread=True)
    def standalone_work() -> dict[str, str]:
        return {"ok": "yes"}

    resolved = get_handler_fn(standalone_work)
    assert resolved is not None
    assert resolved.__name__ == "standalone_work"
    assert inspect.iscoroutinefunction(resolved)

    class Holder:
        value = "bound"

        def read(self) -> str:
            return self.value

    bound_async = normalize_async_callable(types.MethodType(AsyncCallable(Holder.read), Holder()))
    bare_async = normalize_async_callable(AsyncCallable(Holder.read))
    plain_fn = normalize_async_callable(Holder.read)

    assert bound_async.__name__ == "read"
    assert inspect.iscoroutinefunction(bound_async)
    assert asyncio.run(bound_async()) == "bound"
    assert bare_async.__name__ == "read"
    assert inspect.iscoroutinefunction(bare_async)
    assert plain_fn is Holder.read


def test_outermost_dependency_scope_resolves_custom_or_default() -> None:
    class ConfigWithScopes:
        dependency_scopes = ("request", "handler")

    class ConfigWithoutScopes:
        dependency_scopes = None

    assert outermost_dependency_scope(cast("Any", ConfigWithScopes())) == "request"
    assert outermost_dependency_scope(cast("Any", ConfigWithoutScopes())) == "app"


def test_get_handler_fn_handles_unbound_v2_handler() -> None:
    if not IS_LITESTAR_V2:
        pytest.skip("Unbound HTTPRouteHandler without fn exists only on Litestar 2.")
    unbound = cast("HTTPRouteHandler", get("/unbound"))
    assert get_handler_fn(unbound) is None


def test_autowire_plugin_can_discover_litestar_queue_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    calls = install_recording_queues(monkeypatch)

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=("example_app.features",),
                        discover_controllers=False,
                        discover_listeners=False,
                        integrations=[QueuesIntegration()],
                    )
                )
            ],
        )
        with TestClient(app=app):
            pass

    assert calls == [("example_app.features", "jobs", False)]
    summary = next(record for record in caplog.records if record.message.startswith("Autowire discovery complete"))
    assert summary.message == "Autowire discovery complete: controllers=0 domains=0 listeners=0 tasks=1"


@pytest.mark.parametrize("autowire_first", [True, False], ids=["autowire-first", "queues-first"])
def test_queues_integration_is_detected_from_registered_queue_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, autowire_first: bool
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    calls = install_recording_queues(monkeypatch)
    autowire = AutowirePlugin(
        AutowireConfig(domain_packages=("example_app.features",), discover_controllers=False, discover_listeners=False)
    )
    plugins = [autowire, FakeQueuePlugin()] if autowire_first else [FakeQueuePlugin(), autowire]

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(**LOGGING_KWARGS, plugins=plugins)
        with TestClient(app=app):
            pass

    messages = [record.message for record in caplog.records]
    assert calls == [("example_app.features", "jobs", False)]
    assert "Autowire discovery complete: controllers=0 domains=0 listeners=0 tasks=1" in messages
    assert "Autowire detected integrations: queues" in messages


@pytest.mark.parametrize(
    ("config_kwargs", "with_queue_plugin", "expected_calls"),
    [
        pytest.param({"detect_integrations": False}, True, [], id="opted-out"),
        pytest.param({}, False, [], id="no-queue-plugin"),
        pytest.param({"task_modules": ()}, True, [], id="no-task-modules"),
        pytest.param(
            {"domain_packages": ("example_app.features", "example_app.missing")}, True, [], id="unresolved-package"
        ),
        pytest.param({"domain_packages": ()}, True, [], id="no-domain-packages"),
        pytest.param({"integrations": ["queues"]}, True, [("example_app.features", "jobs", False)], id="listed-once"),
    ],
)
def test_queues_integration_detection_respects_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_kwargs: dict[str, Any],
    with_queue_plugin: bool,
    expected_calls: list[tuple[str, str, bool]],
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    calls = install_recording_queues(monkeypatch)
    merged_kwargs: dict[str, Any] = {
        "domain_packages": ("example_app.features",),
        "discover_controllers": False,
        "discover_listeners": False,
        **config_kwargs,
    }
    plugins: list[Any] = [AutowirePlugin(AutowireConfig(**merged_kwargs))]
    if with_queue_plugin:
        plugins.append(FakeQueuePlugin())

    Litestar(plugins=plugins)

    assert calls == expected_calls


def test_feature_filters_apply_to_plugin_queues_and_custom_loaders_without_importing_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing", "legacy")
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "jobs.py",
        'raise RuntimeError("legacy jobs must never be imported")',
    )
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

        @listener("accounts.ready")
        async def accounts_ready(data: object) -> None:
            return None
        """,
    )
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
    write_file(tmp_path / "example_app" / "features" / "billing" / "jobs.py")
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller, get

        class BillingController(Controller):
            path = "/billing"

            @get("/", sync_to_thread=False)
            def index(self) -> dict[str, str]:
                return {"ok": "billing"}
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "events.py",
        """
        from litestar.events import listener

        @listener("billing.ready")
        async def billing_ready(data: object) -> None:
            return None
        """,
    )

    queue_calls: list[tuple[str, str, bool]] = []
    loader_calls: list[str] = []

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        queue_calls.append((package, subpackage, force_reload))
        return (f"{package}.task",)

    install_fake_module(monkeypatch, "litestar_queues", discover_tasks=fake_discover_tasks)

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    include_features=("accounts",),
                    integrations=[
                        "queues",
                        AutowireLoader(name="custom_jobs", modules="jobs", loader=loader_calls.append),
                    ],
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/").status_code == 200
        assert client.get("/billing/").status_code == 404

    assert len(app.event_emitter.listeners["accounts.ready"]) == 1
    assert "billing.ready" not in app.event_emitter.listeners
    assert queue_calls == [("example_app.features.accounts", "jobs", False)]
    assert loader_calls == ["example_app.features.accounts.jobs"]
    assert "example_app.features.legacy" not in sys.modules
    assert "example_app.features.billing" not in sys.modules
