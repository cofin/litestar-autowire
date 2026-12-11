"""Tests for the public Autowire plugin contract."""

import importlib
import importlib.metadata
import logging
import sys
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Any, cast

import pytest
from litestar import Controller, Litestar, Request, Router, get
from litestar.config.app import AppConfig
from litestar.events import listener
from litestar.plugins import InitPlugin
from litestar.testing import TestClient

from litestar_autowire import (
    AutowireConfig,
    AutowireContext,
    AutowireIntegration,
    AutowireLoader,
    AutowirePlugin,
    DishkaIntegration,
    QueuesIntegration,
    clear_autowire_cache,
    discover_controllers,
    discover_feature_packages,
    discover_listeners,
    discover_queue_tasks,
    find_controllers_in_module,
    find_listeners_in_module,
)
from litestar_autowire.integrations import resolve_dotted_callable


def _logging_kwargs() -> dict[str, Any]:
    """Return app kwargs that keep the root logger untouched where Litestar supports it."""
    try:
        logging_config = importlib.import_module("litestar.logging.config")
    except ImportError:
        return {}
    return {"logging_config": logging_config.LoggingConfig(configure_root_logger=False)}


LOGGING_KWARGS = _logging_kwargs()
LITESTAR_MAJOR = int(importlib.metadata.version("litestar").partition(".")[0])


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(content), encoding="utf-8")


def _create_package(tmp_path: Path, monkeypatch: Any, *features: str) -> None:
    _write(tmp_path / "example_app" / "__init__.py")
    _write(tmp_path / "example_app" / "features" / "__init__.py")
    feature_names = features or ("accounts",)
    for feature in feature_names:
        _write(tmp_path / "example_app" / "features" / feature / "__init__.py")
    monkeypatch.syspath_prepend(str(tmp_path))


def test_autowire_plugin_registers_discovered_controllers(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"status": "ok"}
        """,
    )

    app = Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",)))])

    with TestClient(app=app) as client:
        response = client.get("/accounts/")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_autowire_plugin_registers_controllers_from_namespace_domain_packages(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _write(
        tmp_path / "namespace_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class NamespaceAccountController(Controller):
            path = "/namespace-accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"namespace": "ok"}
        """,
    )

    app = Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages=("namespace_app.features",)))])

    with TestClient(app=app) as client:
        response = client.get("/namespace-accounts/")

    assert response.status_code == 200
    assert response.json() == {"namespace": "ok"}


def test_discover_feature_packages_sorts_and_skips_hidden_and_unimportable_directories(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "zeta", "alpha", "_private")
    _write(tmp_path / "example_app" / "features" / "my-assets" / "__init__.py")
    (tmp_path / "example_app" / "features" / "v1.0").mkdir()
    (tmp_path / "example_app" / "features" / ".hidden").mkdir()
    (tmp_path / "example_app" / "features" / "_cache").mkdir()
    _write(tmp_path / "example_app" / "features" / "beta" / "controllers.py")

    discovered = discover_feature_packages("example_app.features")

    assert discovered == (
        "example_app.features",
        "example_app.features._private",
        "example_app.features.alpha",
        "example_app.features.beta",
        "example_app.features.my-assets",
        "example_app.features.zeta",
    )


def test_discover_controllers_walks_nested_subpackages_and_namespace_subpackages(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "__init__.py",
        """
        from litestar import Controller

        class RootPackageController(Controller):
            path = "/root"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v1" / "__init__.py",
        """
        from litestar import Controller

        class V1InitController(Controller):
            path = "/v1"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v2" / "items.py",
        """
        from litestar import Controller

        class V2NamespaceController(Controller):
            path = "/v2"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "_internal.py",
        """
        from litestar import Controller

        class InternalController(Controller):
            path = "/internal"
        """,
    )

    controllers = discover_controllers("example_app.features")
    controller_names = [controller.__name__ for controller in controllers]

    assert controller_names == [
        "InternalController",
        "V1InitController",
        "V2NamespaceController",
        "RootPackageController",
    ]


def test_discover_controllers_reraises_missing_dependency_in_nested_subpackage(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(tmp_path / "example_app" / "features" / "accounts" / "controllers" / "__init__.py")
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v1" / "__init__.py",
        "import missing_nested_dependency",
    )

    with pytest.raises(ModuleNotFoundError) as exc_info:
        discover_controllers(("example_app.features",))

    assert exc_info.value.name == "missing_nested_dependency"


def test_discovery_reraises_missing_dependency_from_configured_package(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _write(tmp_path / "broken_app" / "__init__.py")
    _write(tmp_path / "broken_app" / "features" / "__init__.py", "import missing_autowire_dependency")

    with pytest.raises(ModuleNotFoundError) as exc_info:
        discover_controllers(("broken_app.features",))

    assert exc_info.value.name == "missing_autowire_dependency"


def test_missing_and_non_package_configured_targets_are_ignored(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _write(tmp_path / "example_app" / "__init__.py")
    _write(tmp_path / "example_app" / "plain_module.py", "VALUE = 1")

    assert discover_controllers(("missing_autowire_app.features",)) == []
    assert discover_feature_packages(("example_app.plain_module",)) == ()


def test_find_controllers_ignores_private_and_imported_classes_and_find_listeners_skips_unbound(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "shared.py",
        """
        from litestar import Controller
        from litestar.events import listener

        class SharedBaseController(Controller):
            path = "/shared"

        @listener("shared.event")
        async def shared_listener(data: object) -> None:
            return None

        @listener("shared.sync")
        def shared_sync_listener(data: object) -> None:
            return None
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller
        from example_app.shared import SharedBaseController

        class _PrivateController(Controller):
            path = "/private"

        class LocalController(SharedBaseController):
            path = "/local"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener
        from example_app.shared import shared_listener, shared_sync_listener

        unbound_decorator = listener("unbound.event")

        @listener("private.event")
        async def _private_listener(data: object) -> None:
            return None

        @listener("local.event")
        async def local_listener(data: object) -> None:
            return None

        @listener("local.sync")
        def local_sync_listener(data: object) -> None:
            return None
        """,
    )

    controller_module = importlib.import_module("example_app.features.accounts.controllers")
    event_module = importlib.import_module("example_app.features.accounts.events")

    assert [cls.__name__ for cls in find_controllers_in_module(controller_module)] == ["LocalController"]
    assert [min(item.event_ids) for item in find_listeners_in_module(event_module)] == [
        "shared.event",
        "shared.sync",
        "private.event",
        "local.event",
        "local.sync",
    ]


def test_feature_package_and_listener_miss_discovery_is_cached_and_copy_safe(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    original_import_module = importlib.import_module
    import_counts: dict[str, int] = {}

    def import_module(name: str, package: str | None = None) -> ModuleType:
        import_counts[name] = import_counts.get(name, 0) + 1
        return original_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)

    first = discover_controllers(("example_app.features",))
    first.clear()
    second = discover_controllers(("example_app.features",))
    assert len(second) == 1

    assert discover_listeners(("example_app.features",)) == []
    assert discover_listeners(("example_app.features",)) == []

    assert import_counts["example_app.features"] == 1
    assert import_counts["example_app.features.accounts.events"] == 1
    assert import_counts["example_app.features.accounts.listeners"] == 1

    clear_autowire_cache()
    assert discover_listeners(("example_app.features",)) == []
    assert import_counts["example_app.features.accounts.events"] == 2


def test_autowire_plugin_wraps_discovered_controllers_in_configured_router(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "routes.py",
        """
        from litestar import Controller, get

        class AccountRoutes(Controller):
            path = "/accounts"

            @get("/detail", sync_to_thread=False)
            def detail(self) -> dict[str, str]:
                return {"wrapped": "yes"}
        """,
    )
    recorded_calls: list[dict[str, Any]] = []
    hook_hits: list[str] = []

    class RecordingRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded_calls.append(dict(kwargs))
            cast("Any", super()).__init__(*args, **kwargs)

    def before_request(request: Request[Any, Any, Any]) -> None:
        hook_hits.append(request.url.path)

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",),
                    router_class=RecordingRouter,
                    before_request=before_request,
                )
            )
        ]
    )

    with TestClient(app=app) as client:
        response = client.get("/accounts/detail")

    assert response.status_code == 200
    assert response.json() == {"wrapped": "yes"}
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["path"] == "/"
    assert [cls.__name__ for cls in recorded_calls[0]["route_handlers"]] == ["AccountRoutes"]
    assert hook_hits == ["/accounts/detail"]


def test_autowire_plugin_auto_wraps_with_router_when_hooks_configured(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"status": "ok"}
        """,
    )
    hook_hits: list[str] = []

    def before_request(request: Request[Any, Any, Any]) -> None:
        hook_hits.append(request.url.path)

    app = Litestar(
        plugins=[
            AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",), before_request=before_request))
        ]
    )

    with TestClient(app=app) as client:
        response = client.get("/accounts/")

    assert response.status_code == 200
    assert hook_hits == ["/accounts"]


def test_autowire_plugin_dishka_integration_uses_dishka_router_and_respects_explicit_router(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"extension": "dishka"}
        """,
    )
    router_uses: list[str] = []

    class RecordingDishkaRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            router_uses.append("dishka")
            cast("Any", super()).__init__(*args, **kwargs)

    class ExplicitRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            router_uses.append("explicit")
            cast("Any", super()).__init__(*args, **kwargs)

    fake_dishka = ModuleType("dishka")
    fake_integrations = ModuleType("dishka.integrations")
    fake_litestar = ModuleType("dishka.integrations.litestar")
    fake_litestar.DishkaRouter = RecordingDishkaRouter  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "dishka", fake_dishka)
    monkeypatch.setitem(sys.modules, "dishka.integrations", fake_integrations)
    monkeypatch.setitem(sys.modules, "dishka.integrations.litestar", fake_litestar)

    app = Litestar(
        plugins=[AutowirePlugin(AutowireConfig(domain_packages=["example_app.features"], integrations=["dishka"]))]
    )
    with TestClient(app=app) as client:
        response = client.get("/accounts/")

    assert response.status_code == 200
    assert response.json() == {"extension": "dishka"}
    assert router_uses == ["dishka"]

    Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=["example_app.features"],
                    router_class=ExplicitRouter,
                    integrations=[DishkaIntegration()],
                )
            )
        ]
    )
    assert router_uses == ["dishka", "explicit"]


def test_dishka_integration_errors_on_missing_dependency_and_reraises_transitive(monkeypatch: Any) -> None:
    def raise_missing_dishka(name: str) -> ModuleType:
        msg = "No module named 'dishka'"
        raise ModuleNotFoundError(msg, name="dishka")

    monkeypatch.setattr(importlib, "import_module", raise_missing_dishka)
    with pytest.raises(RuntimeError, match=r"litestar-autowire\[dishka\]"):
        Litestar(plugins=[AutowirePlugin(AutowireConfig(integrations=["dishka"]))])

    def raise_transitive(name: str) -> ModuleType:
        msg = "No module named 'broken_dep'"
        raise ModuleNotFoundError(msg, name="broken_dep")

    monkeypatch.setattr(importlib, "import_module", raise_transitive)
    with pytest.raises(ModuleNotFoundError) as exc_info:
        Litestar(plugins=[AutowirePlugin(AutowireConfig(integrations=["dishka"]))])
    assert exc_info.value.name == "broken_dep"


def test_autowire_config_normalizes_and_validates_integrations() -> None:
    config = AutowireConfig(integrations="dishka")

    assert tuple(integration.name for integration in config.integrations) == ("dishka",)
    assert config.integration_enabled("dishka")
    assert not config.integration_enabled("queues")

    with pytest.raises(ValueError, match="Unsupported Autowire integration"):
        AutowireConfig(integrations=["not-installed-by-default"])

    with pytest.raises(ValueError, match="Duplicate Autowire integration name"):
        AutowireConfig(integrations=["dishka", "dishka"])

    with pytest.raises(TypeError, match="renamed to integrations"):
        AutowireConfig(extensions=["dishka"])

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


def test_autowire_plugin_runs_custom_integrations_and_logs_post_integration_counts(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch)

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


def test_autowire_loader_validation_and_deduplication(tmp_path: Path, monkeypatch: Any) -> None:
    def noop_loader(_path: str) -> None:
        return None

    with pytest.raises(ValueError, match="non-empty name"):
        AutowireLoader(name="   ", modules="jobs", loader=noop_loader)
    with pytest.raises(ValueError, match="non-empty dotted callable"):
        AutowireLoader(name="jobs", modules="jobs", loader="  ")
    with pytest.raises(TypeError, match="callable or dotted callable"):
        AutowireLoader(name="jobs", modules="jobs", loader=cast("Any", 123))

    _create_package(tmp_path, monkeypatch)
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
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


def test_autowire_loader_resolves_dotted_loader_strings(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
    _write(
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

    _write(tmp_path / "broken_app" / "__init__.py")
    _write(tmp_path / "broken_app" / "loader.py", "import missing_loader_dep\n")
    with pytest.raises(ModuleNotFoundError) as exc_info:
        resolve_dotted_callable("broken_app.loader:load_jobs")
    assert exc_info.value.name == "missing_loader_dep"


def test_autowire_loader_reraises_missing_dependency_from_existing_module(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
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


def test_autowire_plugin_logs_loaded_domains_and_respects_log_discovered_flag(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing")
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "billing" / "routes.py",
        """
        from litestar import Controller

        class BillingController(Controller):
            path = "/billing"
        """,
    )

    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",), discover_listeners=False))
            ],
        )
        assert not any(record.message.startswith("Autowire discovery complete") for record in caplog.records)

        with TestClient(app=app):
            pass

    discovery_summary = next(
        record for record in caplog.records if record.message.startswith("Autowire discovery complete")
    )
    inventory = next(record for record in caplog.records if record.message.startswith("Autowire controller inventory"))

    assert discovery_summary.message == "Autowire discovery complete: controllers=2 domains=2 listeners=0 tasks=0"
    assert inventory.args == {"accounts": ["AccountController"], "billing": ["BillingController"]}

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        silent_app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=("example_app.features",), discover_listeners=False, log_discovered=False
                    )
                )
            ],
        )
        with TestClient(app=silent_app):
            pass

    assert not caplog.records


def test_autowire_plugin_domain_inventory_uses_longest_prefix_match(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _write(tmp_path / "nested_app" / "__init__.py")
    _write(tmp_path / "nested_app" / "domains" / "__init__.py")
    _write(tmp_path / "nested_app" / "domains" / "accounts" / "__init__.py")
    _write(
        tmp_path / "nested_app" / "domains" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )

    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(domain_packages=("nested_app", "nested_app.domains"), discover_listeners=False)
                )
            ],
        )
        with TestClient(app=app):
            pass

    inventory = next(record for record in caplog.records if record.message.startswith("Autowire controller inventory"))
    assert inventory.args == {"accounts": ["AccountController"]}


def test_autowire_plugin_warns_when_no_controllers_discovered(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch)

    with caplog.at_level(logging.WARNING, logger="litestar_autowire.plugin"):
        Litestar(
            plugins=[
                AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",), discover_listeners=False))
            ]
        )

    assert any("Autowire discovered no controllers" in record.message for record in caplog.records)


def test_autowire_plugin_logs_loader_task_count_on_startup(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

    def load_jobs(module_path: str) -> int:
        assert module_path == "example_app.features.accounts.jobs"
        return 3

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=("example_app.features",),
                        discover_controllers=False,
                        discover_listeners=False,
                        integrations=[AutowireLoader(name="example_jobs", modules="jobs", loader=load_jobs)],
                    )
                )
            ],
        )
        assert not any(record.message.startswith("Autowire discovery complete") for record in caplog.records)

        with TestClient(app=app):
            pass

    discovery_summary = next(
        record for record in caplog.records if record.message.startswith("Autowire discovery complete")
    )
    assert discovery_summary.message == "Autowire discovery complete: controllers=0 domains=0 listeners=0 tasks=3"


def test_autowire_plugin_registers_discovered_listeners(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("account.created")
        async def account_created(data: object) -> None:
            return None
        """,
    )

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",), discover_controllers=False, discover_listeners=True
                )
            )
        ]
    )

    assert len(app.event_emitter.listeners["account.created"]) == 1


def test_autowire_plugin_can_discover_litestar_queue_tasks(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch)
    calls: list[tuple[str, str, bool]] = []
    fake_litestar_queues = ModuleType("litestar_queues")

    def discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        calls.append((package, subpackage, force_reload))
        return ("accounts.send_email",)

    fake_litestar_queues.discover_tasks = discover_tasks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_litestar_queues)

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


def test_discover_queue_tasks_error_handling(monkeypatch: Any) -> None:
    def raise_missing(name: str) -> ModuleType:
        msg = "No module named 'litestar_queues'"
        raise ModuleNotFoundError(msg, name="litestar_queues")

    monkeypatch.setattr(importlib, "import_module", raise_missing)
    with pytest.raises(RuntimeError, match=r"litestar-autowire\[queues\]"):
        discover_queue_tasks("example_app.features")

    def raise_transitive(name: str) -> ModuleType:
        msg = "No module named 'broken_queue_dep'"
        raise ModuleNotFoundError(msg, name="broken_queue_dep")

    monkeypatch.setattr(importlib, "import_module", raise_transitive)
    with pytest.raises(ModuleNotFoundError) as exc_info:
        discover_queue_tasks("example_app.features")
    assert exc_info.value.name == "broken_queue_dep"

    fake_queues = ModuleType("litestar_queues")

    def return_fake_queues(_name: str) -> ModuleType:
        return fake_queues

    monkeypatch.setattr(importlib, "import_module", return_fake_queues)
    with pytest.raises(RuntimeError, match="does not expose discover_tasks"):
        discover_queue_tasks("example_app.features")


def _select_accounts_or_billing(name: str) -> bool:
    return name in {"accounts", "billing"}


@pytest.mark.parametrize(
    ("filter_kwargs", "expected"),
    cast(
        "list[tuple[dict[str, Any], tuple[str, ...]]]",
        [
            (
                {"include_features": ("accounts", "billing")},
                ("example_app.features.accounts", "example_app.features.billing"),
            ),
            ({"include_features": "accounts"}, ("example_app.features.accounts",)),
            ({"include_features": ("example_app.features.billing",)}, ("example_app.features.billing",)),
            ({"include_features": ("example_app.features",)}, ("example_app.features",)),
            ({"include_features": ()}, ()),
            (
                {"exclude_features": ("legacy",)},
                ("example_app.features", "example_app.features.accounts", "example_app.features.billing"),
            ),
            (
                {"exclude_features": ("example_app.features", "legacy")},
                ("example_app.features.accounts", "example_app.features.billing"),
            ),
            (
                {"include_features": ("accounts", "legacy"), "exclude_features": ("legacy",)},
                ("example_app.features.accounts",),
            ),
            (
                {"feature_filter": _select_accounts_or_billing},
                ("example_app.features.accounts", "example_app.features.billing"),
            ),
        ],
    ),
)
def test_feature_filters_select_packages_without_importing_excluded_features(
    tmp_path: Path, monkeypatch: Any, filter_kwargs: dict[str, Any], expected: tuple[str, ...]
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing", "legacy")
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "controllers.py",
        'raise RuntimeError("legacy controllers must never be imported")',
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/", sync_to_thread=False)
            def list_accounts(self) -> dict[str, str]:
                return {"feature": "accounts"}
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller, get

        class BillingController(Controller):
            path = "/billing"

            @get("/", sync_to_thread=False)
            def list_billing(self) -> dict[str, str]:
                return {"feature": "billing"}
        """,
    )

    discovered = discover_feature_packages(("example_app.features",), **filter_kwargs)
    assert discovered == expected
    assert "example_app.features.legacy" not in sys.modules

    controllers = discover_controllers(("example_app.features",), **filter_kwargs)
    expected_controller_names = [
        name
        for pkg, name in (
            ("example_app.features.accounts", "AccountController"),
            ("example_app.features.billing", "BillingController"),
        )
        if pkg in expected
    ]
    assert [controller.__name__ for controller in controllers] == expected_controller_names
    assert "example_app.features.legacy" not in sys.modules


def test_discover_queue_tasks_with_exclude_features_loads_root_jobs_without_excluded(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "legacy")
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    _write(tmp_path / "example_app" / "features" / "jobs.py", "ROOT_LOADED = True\n")
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py", "ACCOUNTS_LOADED = True\n")

    discovered_packages: list[str] = []
    loaded_root_modules: list[tuple[str, ...]] = []

    fake_queues = ModuleType("litestar_queues")

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        discovered_packages.append(package)
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_root_modules.append(modules)
        return len(modules)

    fake_queues.discover_tasks = fake_discover_tasks  # type: ignore[attr-defined]
    fake_queues.load_task_modules = fake_load_task_modules  # type: ignore[attr-defined]
    fake_queues.get_task_registry = lambda: {"root.cleanup": object()}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_queues)

    tasks = discover_queue_tasks("example_app.features", exclude_features=("legacy",))

    assert discovered_packages == ["example_app.features.accounts"]
    assert loaded_root_modules == [("example_app.features.jobs",)]
    assert tasks == ("example_app.features.accounts.jobs", "root.cleanup")
    assert "example_app.features.legacy" not in sys.modules


def test_feature_filters_apply_to_plugin_queues_and_custom_loaders_without_importing_excluded(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing", "legacy")
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "jobs.py",
        'raise RuntimeError("legacy jobs must never be imported")',
    )
    _write(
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
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("accounts.ready")
        async def accounts_ready(data: object) -> None:
            return None
        """,
    )
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")
    _write(tmp_path / "example_app" / "features" / "billing" / "jobs.py")
    _write(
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
    _write(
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

    fake_litestar_queues = ModuleType("litestar_queues")

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        queue_calls.append((package, subpackage, force_reload))
        return (f"{package}.task",)

    fake_litestar_queues.discover_tasks = fake_discover_tasks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_litestar_queues)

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


def test_dynamic_feature_filter_is_not_stale_cached(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing")
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller

        class BillingController(Controller):
            path = "/billing"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("accounts.event")
        async def accounts_event(data: object) -> None:
            return None
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "billing" / "events.py",
        """
        from litestar.events import listener

        @listener("billing.event")
        async def billing_event(data: object) -> None:
            return None
        """,
    )

    enabled = {"accounts"}
    first = discover_controllers("example_app.features", feature_filter=enabled.__contains__)
    assert [cls.__name__ for cls in first] == ["AccountController"]
    first_listeners = discover_listeners("example_app.features", feature_filter=enabled.__contains__)
    assert [item.event_ids for item in first_listeners] == [frozenset({"accounts.event"})]

    enabled.add("billing")
    second = discover_controllers("example_app.features", feature_filter=enabled.__contains__)
    assert [cls.__name__ for cls in second] == ["AccountController", "BillingController"]
    second_listeners = discover_listeners("example_app.features", feature_filter=enabled.__contains__)
    assert [item.event_ids for item in second_listeners] == [
        frozenset({"accounts.event"}),
        frozenset({"billing.event"}),
    ]


def test_autowire_loader_ignores_bool_return_values(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _create_package(tmp_path, monkeypatch)
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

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


def test_custom_integration_components_register_when_builtin_discovery_disabled(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class InjectedController(Controller):
        path = "/injected"

        @get("/", sync_to_thread=False)
        def index(self) -> dict[str, str]:
            return {"injected": "ok"}

    @listener("injected.event")
    async def injected_listener(data: object) -> None:
        return None

    class InjectorIntegration:
        name = "injector"

        def on_autowire(self, context: AutowireContext) -> None:
            context.controllers.append(InjectedController)
            context.listeners.append(injected_listener)

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = Litestar(
            **LOGGING_KWARGS,
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        discover_controllers=False, discover_listeners=False, integrations=[InjectorIntegration()]
                    )
                )
            ],
        )
        with TestClient(app=app) as client:
            response = client.get("/injected/")

    assert response.status_code == 200
    assert response.json() == {"injected": "ok"}
    assert len(app.event_emitter.listeners["injected.event"]) == 1
    summary = next(record for record in caplog.records if record.message.startswith("Autowire discovery complete"))
    assert summary.message == "Autowire discovery complete: controllers=1 domains=1 listeners=1 tasks=0"


def test_discover_queue_tasks_handles_root_jobs_subpackage_and_exclusion_and_single_force_reload(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "jobs", "legacy")
    _write(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    _write(tmp_path / "example_app" / "features" / "jobs" / "cleanup.py", "EXECUTION_COUNT = 1\n")
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

    loaded_modules: list[tuple[tuple[str, ...], bool]] = []
    discovered_packages: list[str] = []
    fake_queues = ModuleType("litestar_queues")

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        discovered_packages.append(package)
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_modules.append((modules, force_reload))
        for module_name in modules:
            assert module_name not in sys.modules
            importlib.import_module(module_name)
        return len(modules)

    fake_queues.discover_tasks = fake_discover_tasks  # type: ignore[attr-defined]
    fake_queues.load_task_modules = fake_load_task_modules  # type: ignore[attr-defined]
    fake_queues.get_task_registry = lambda: {"root.jobs.cleanup": object()}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_queues)

    tasks = discover_queue_tasks("example_app.features", exclude_features=("legacy",), force_reload=True)
    assert loaded_modules == [(("example_app.features.jobs",), True)]
    assert discovered_packages == ["example_app.features.accounts"]
    assert tasks == ("example_app.features.accounts.jobs", "root.jobs.cleanup")
    assert "example_app.features.legacy" not in sys.modules

    del sys.modules["example_app.features.jobs"]
    loaded_modules.clear()
    discovered_packages.clear()
    clear_autowire_cache()
    _write(
        tmp_path / "example_app" / "features" / "jobs" / "__init__.py",
        'raise RuntimeError("excluded root jobs package must never be imported")',
    )

    excluded_tasks = discover_queue_tasks("example_app.features", exclude_features=("jobs", "legacy"))
    assert loaded_modules == []
    assert discovered_packages == ["example_app.features.accounts"]
    assert excluded_tasks == ("example_app.features.accounts.jobs",)
    assert "example_app.features.jobs" not in sys.modules


def test_discover_queue_tasks_loads_selected_root_task_package_and_requires_loader_api(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "jobs")
    _write(tmp_path / "example_app" / "features" / "jobs" / "cleanup.py")
    loaded_modules: list[tuple[str, ...]] = []
    fake_queues = ModuleType("litestar_queues")

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_modules.append(modules)
        return len(modules)

    def select_jobs(name: str) -> bool:
        return name == "jobs"

    fake_queues.discover_tasks = fake_discover_tasks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_queues)

    with pytest.raises(RuntimeError, match="load_task_modules"):
        discover_queue_tasks("example_app.features", feature_filter=select_jobs)

    fake_queues.load_task_modules = fake_load_task_modules  # type: ignore[attr-defined]
    fake_queues.get_task_registry = lambda: {"jobs.cleanup": object()}  # type: ignore[attr-defined]

    assert discover_queue_tasks("example_app.features", feature_filter=select_jobs) == ("jobs.cleanup",)
    assert loaded_modules == [("example_app.features.jobs",)]


def test_plugin_evaluates_feature_filter_once_per_feature_across_all_discovery_phases(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing")
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("accounts.seen")
        async def accounts_seen(data: object) -> None:
            return None
        """,
    )
    _write(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

    filter_calls: list[str] = []
    queue_calls: list[str] = []

    def record_filter(name: str) -> bool:
        filter_calls.append(name)
        return name == "accounts"

    fake_queues = ModuleType("litestar_queues")

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        queue_calls.append(package)
        return (f"{package}.{subpackage}",)

    fake_queues.discover_tasks = fake_discover_tasks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_queues)

    Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("example_app.features",), feature_filter=record_filter, integrations=["queues"]
                )
            )
        ]
    )

    assert filter_calls == ["accounts", "billing"]
    assert queue_calls == ["example_app.features.accounts"]


DISHKA_MARKER_SOURCE = """
from typing import Annotated

from litestar import Controller, get


class _Marker:
    pass


_Marker.__module__ = "dishka.entities.key"
FromDishka = Annotated[int, _Marker()]


def mark_injected(fn):
    fn.__dishka_injected__ = True
    return fn
"""

DISHKA_OBJECT_ANNOTATION_CONTROLLER = (
    DISHKA_MARKER_SOURCE
    + """

class AccountController(Controller):
    path = "/accounts"

    @get("/")
    async def list_accounts(self, dep: FromDishka = 1) -> dict[str, int]:
        return {"dep": dep}
"""
)

DISHKA_STRING_ANNOTATION_CONTROLLER = (
    "from __future__ import annotations\n"
    + DISHKA_MARKER_SOURCE
    + """

class AccountController(Controller):
    path = "/accounts"

    @get("/")
    async def list_accounts(self, dep: FromDishka = 1) -> dict[str, int]:
        return {"dep": dep}
"""
)

DISHKA_INHERITED_HANDLER_CONTROLLER = (
    DISHKA_MARKER_SOURCE
    + """

class _BaseController(Controller):
    @get("/")
    async def list_accounts(self, dep: FromDishka = 1) -> dict[str, int]:
        return {"dep": dep}


class AccountController(_BaseController):
    path = "/accounts"
"""
)

DISHKA_INJECTED_HANDLER_CONTROLLER = (
    DISHKA_MARKER_SOURCE
    + """

class AccountController(Controller):
    path = "/accounts"

    @get("/")
    @mark_injected
    async def list_accounts(self, dep: FromDishka = 1) -> dict[str, int]:
        return {"dep": dep}
"""
)

PLAIN_CONTROLLER = (
    DISHKA_MARKER_SOURCE
    + """

class AccountController(Controller):
    path = "/accounts"

    @get("/")
    async def list_accounts(self, dep: Annotated[int, "plain"] = 1) -> dict[str, int]:
        return {"dep": dep}
"""
)


def _install_recording_dishka_router(monkeypatch: Any) -> list[str]:
    router_uses: list[str] = []

    class RecordingDishkaRouter(Router):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            router_uses.append("dishka")
            cast("Any", super()).__init__(*args, **kwargs)

    fake_litestar = ModuleType("dishka.integrations.litestar")
    fake_litestar.DishkaRouter = RecordingDishkaRouter  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "dishka", ModuleType("dishka"))
    monkeypatch.setitem(sys.modules, "dishka.integrations", ModuleType("dishka.integrations"))
    monkeypatch.setitem(sys.modules, "dishka.integrations.litestar", fake_litestar)
    return router_uses


def _run_startup_hooks(app_config: AppConfig) -> None:
    for hook in app_config.on_startup:
        cast("Any", hook)()


@pytest.mark.parametrize(
    "controller_source",
    [
        pytest.param(DISHKA_OBJECT_ANNOTATION_CONTROLLER, id="annotated-marker"),
        pytest.param(DISHKA_STRING_ANNOTATION_CONTROLLER, id="string-annotation"),
        pytest.param(DISHKA_INHERITED_HANDLER_CONTROLLER, id="inherited-handler"),
    ],
)
def test_dishka_integration_is_detected_from_handler_annotations(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture, controller_source: str
) -> None:
    _create_package(tmp_path, monkeypatch)
    (tmp_path / "example_app" / "features" / "accounts" / "controllers.py").write_text(
        controller_source, encoding="utf-8"
    )
    router_uses = _install_recording_dishka_router(monkeypatch)
    plugin = AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",)))

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app_config = plugin.on_app_init(AppConfig())
        _run_startup_hooks(app_config)

    assert router_uses == ["dishka"]
    assert [type(handler).__name__ for handler in app_config.route_handlers] == ["RecordingDishkaRouter"]
    assert "Autowire detected integrations: dishka" in [record.message for record in caplog.records]


@pytest.mark.parametrize(
    ("controller_source", "config_kwargs", "dishka_imported", "expected_handler"),
    [
        pytest.param(
            DISHKA_OBJECT_ANNOTATION_CONTROLLER,
            {"detect_integrations": False},
            True,
            "AccountController",
            id="opted-out",
        ),
        pytest.param(
            DISHKA_OBJECT_ANNOTATION_CONTROLLER, {"router_class": Router}, True, "Router", id="explicit-router"
        ),
        pytest.param(DISHKA_OBJECT_ANNOTATION_CONTROLLER, {}, False, "AccountController", id="dishka-not-imported"),
        pytest.param(DISHKA_INJECTED_HANDLER_CONTROLLER, {}, True, "AccountController", id="already-injected"),
        pytest.param(PLAIN_CONTROLLER, {}, True, "AccountController", id="no-dishka-annotations"),
    ],
)
def test_dishka_integration_is_not_detected_without_a_clear_signal(
    tmp_path: Path,
    *,
    monkeypatch: Any,
    caplog: pytest.LogCaptureFixture,
    controller_source: str,
    config_kwargs: dict[str, Any],
    dishka_imported: bool,
    expected_handler: str,
) -> None:
    _create_package(tmp_path, monkeypatch)
    (tmp_path / "example_app" / "features" / "accounts" / "controllers.py").write_text(
        controller_source, encoding="utf-8"
    )
    router_uses = _install_recording_dishka_router(monkeypatch)
    if not dishka_imported:
        monkeypatch.delitem(sys.modules, "dishka")
    plugin = AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",), **config_kwargs))

    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app_config = plugin.on_app_init(AppConfig())
        _run_startup_hooks(app_config)

    assert router_uses == []
    assert [getattr(handler, "__name__", type(handler).__name__) for handler in app_config.route_handlers] == [
        expected_handler
    ]
    assert not any(record.message.startswith("Autowire detected integrations") for record in caplog.records)


def test_dishka_detection_skips_handlers_with_unresolvable_annotations(tmp_path: Path, monkeypatch: Any) -> None:
    _create_package(tmp_path, monkeypatch)
    (tmp_path / "example_app" / "features" / "accounts" / "controllers.py").write_text(
        DISHKA_OBJECT_ANNOTATION_CONTROLLER, encoding="utf-8"
    )
    _install_recording_dishka_router(monkeypatch)
    config = AutowireConfig(domain_packages=("example_app.features",))
    controllers = discover_controllers(config.domain_packages)

    class UnresolvableAnnotations:
        @property
        def __annotations__(self) -> dict[str, Any]:  # type: ignore[override]
            msg = "name 'Missing' is not defined"
            raise NameError(msg)

    context = AutowireContext(
        app_config=cast("Any", None), config=config, feature_packages=(), controllers=controllers, listeners=[]
    )
    assert DishkaIntegration().detect(context) is True

    handler: Any = vars(controllers[0])["list_accounts"]
    monkeypatch.setattr(handler, "_fn" if hasattr(handler, "_fn") else "fn", UnresolvableAnnotations())
    assert DishkaIntegration().detect(context) is False


@pytest.mark.skipif(
    LITESTAR_MAJOR >= 3, reason="Dishka's Litestar integration does not declare handler parameters for Litestar 3 yet."
)
def test_dishka_integration_is_detected_with_real_dishka_container(tmp_path: Path, monkeypatch: Any) -> None:
    dishka = pytest.importorskip("dishka")
    dishka_litestar = pytest.importorskip("dishka.integrations.litestar")
    _create_package(tmp_path, monkeypatch)
    _write(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from dishka import FromDishka
        from litestar import Controller, get

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def list_accounts(self, greeting: FromDishka[str]) -> dict[str, str]:
                return {"greeting": greeting}
        """,
    )

    def provide_greeting() -> str:
        return "hello"

    provider = dishka.Provider(scope=dishka.Scope.REQUEST)
    provider.provide(provide_greeting)
    container = dishka.make_async_container(provider)

    app = Litestar(
        plugins=[AutowirePlugin(AutowireConfig(domain_packages=("example_app.features",)))],
        on_shutdown=[container.close],
    )
    dishka_litestar.setup_dishka(container, app)
    with TestClient(app=app) as client:
        response = client.get("/accounts/")

    assert response.status_code == 200
    assert response.json() == {"greeting": "hello"}


class _FakeQueuePlugin(InitPlugin):
    def on_app_init(self, app_config: Any) -> Any:
        return app_config


_FakeQueuePlugin.__name__ = "QueuePlugin"
_FakeQueuePlugin.__module__ = "litestar_queues.plugin"


def _install_recording_queues(monkeypatch: Any) -> list[tuple[str, str, bool]]:
    calls: list[tuple[str, str, bool]] = []
    fake_litestar_queues = ModuleType("litestar_queues")

    def discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        calls.append((package, subpackage, force_reload))
        return ("accounts.send_email",)

    fake_litestar_queues.discover_tasks = discover_tasks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litestar_queues", fake_litestar_queues)
    return calls


@pytest.mark.parametrize("autowire_first", [True, False], ids=["autowire-first", "queues-first"])
def test_queues_integration_is_detected_from_registered_queue_plugin(
    tmp_path: Path, monkeypatch: Any, caplog: pytest.LogCaptureFixture, autowire_first: bool
) -> None:
    _create_package(tmp_path, monkeypatch)
    calls = _install_recording_queues(monkeypatch)
    autowire = AutowirePlugin(
        AutowireConfig(domain_packages=("example_app.features",), discover_controllers=False, discover_listeners=False)
    )
    plugins = [autowire, _FakeQueuePlugin()] if autowire_first else [_FakeQueuePlugin(), autowire]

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
    monkeypatch: Any,
    config_kwargs: dict[str, Any],
    with_queue_plugin: bool,
    expected_calls: list[tuple[str, str, bool]],
) -> None:
    _create_package(tmp_path, monkeypatch)
    calls = _install_recording_queues(monkeypatch)
    merged_kwargs: dict[str, Any] = {
        "domain_packages": ("example_app.features",),
        "discover_controllers": False,
        "discover_listeners": False,
        **config_kwargs,
    }
    plugins: list[Any] = [AutowirePlugin(AutowireConfig(**merged_kwargs))]
    if with_queue_plugin:
        plugins.append(_FakeQueuePlugin())

    Litestar(plugins=plugins)

    assert calls == expected_calls


@pytest.mark.parametrize(
    ("include_features", "expected_fragments"),
    [
        pytest.param(["accounts", "billng"], ["billng", "available: accounts, billing"], id="misspelled"),
        pytest.param(["accounts"], [], id="short-name"),
        pytest.param(["example_app.features.billing"], [], id="dotted-path"),
        pytest.param(["example_app.features"], [], id="root-package"),
    ],
)
def test_plugin_warns_about_include_features_that_match_no_package(
    tmp_path: Path,
    monkeypatch: Any,
    caplog: pytest.LogCaptureFixture,
    include_features: list[str],
    expected_fragments: list[str],
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing")

    with caplog.at_level(logging.WARNING, logger="litestar_autowire.plugin"):
        Litestar(
            plugins=[
                AutowirePlugin(
                    AutowireConfig(
                        domain_packages=("example_app.features",),
                        include_features=include_features,
                        discover_controllers=False,
                        discover_listeners=False,
                    )
                )
            ]
        )

    warnings = [record.message for record in caplog.records if "include_features matched no" in record.message]
    assert len(warnings) == (1 if expected_fragments else 0)
    assert all(fragment in warnings[0] for fragment in expected_fragments)


def test_config_resolves_feature_packages_and_loads_queue_tasks_without_an_app(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _create_package(tmp_path, monkeypatch, "accounts", "billing")
    calls = _install_recording_queues(monkeypatch)
    config = AutowireConfig(
        domain_packages=("example_app.features",), exclude_features=("billing",), force_reload_tasks=True
    )

    assert config.resolve_feature_packages() == ("example_app.features", "example_app.features.accounts")
    assert config.load_queue_tasks() == ("accounts.send_email",)
    assert calls == [("example_app.features.accounts", "jobs", True)]
    assert "example_app.features.billing" not in sys.modules
