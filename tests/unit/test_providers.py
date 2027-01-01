"""Tests for Litestar 3 DI provider discovery and autowiring helpers."""

import asyncio
import functools
import importlib
import logging
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Annotated, Any, cast, get_type_hints

import pytest
from litestar import Litestar
from litestar.exceptions import ImproperlyConfiguredException
from litestar.testing import TestClient

from litestar_autowire import (
    AutowireConfig,
    AutowirePlugin,
    build_di_registry,
    discover_providers,
    factory,
    find_providers_in_module,
    service,
)
from litestar_autowire._compat import HAS_V3_DI
from litestar_autowire.providers import rebind_app_scope_provider
from tests.unit.helpers import LOGGING_KWARGS, create_domain_package, write_file


class _SyncCallableObject:
    def __call__(self) -> str:
        return "sync"


class _AsyncCallableObject:
    async def __call__(self) -> str:
        return "async"


def _sync_fn() -> str:
    return "sync"


async def _async_fn() -> str:
    return "async"


def _sync_gen() -> Iterator[str]:
    yield "sync-gen"


async def _async_gen() -> AsyncIterator[str]:
    yield "async-gen"


class _SampleClass:
    pass


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (_sync_fn, True),
        (_async_fn, False),
        (_sync_gen, False),
        (_async_gen, False),
        (_SampleClass, False),
        (_SyncCallableObject(), True),
        (_AsyncCallableObject(), False),
        (functools.partial(_sync_fn), True),
        (functools.partial(_async_fn), False),
    ],
)
def test_is_plain_sync_callable(target: object, expected: bool) -> None:
    providers_mod = importlib.import_module("litestar_autowire.providers")
    assert providers_mod._is_plain_sync_callable(target) is expected


def test_has_di_metadata_and_unique_key_validation_and_rebind_noop() -> None:
    providers_mod = importlib.import_module("litestar_autowire.providers")

    class Marker:
        pass

    def _annotated_optional(value: Annotated[int, Marker()] | None) -> None:
        assert value is None

    optional_hint = get_type_hints(_annotated_optional, include_extras=True)["value"]
    assert providers_mod._has_di_metadata(int, (Marker,)) is False
    assert providers_mod._has_di_metadata(Annotated[int, "other"], (Marker,)) is False
    assert providers_mod._has_di_metadata(Annotated[int, Marker()], (Marker,)) is True
    assert providers_mod._has_di_metadata(optional_hint, (Marker,)) is True

    @dataclass
    class FakeProvider:
        key: str
        scope: str = "request"

    providers_mod._validate_unique_provider_keys([FakeProvider("a"), FakeProvider("b")])
    with pytest.raises(ValueError, match="Duplicate discovered DI provider key"):
        providers_mod._validate_unique_provider_keys([FakeProvider("a"), FakeProvider("a")])

    req_provider = FakeProvider("a", scope="request")
    app_provider = FakeProvider("b", scope="app")
    assert rebind_app_scope_provider(req_provider, app_scope="global") is req_provider
    assert rebind_app_scope_provider(app_provider, app_scope="app") is app_provider


def test_provider_helpers_raise_on_litestar_v2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if HAS_V3_DI:
        pytest.skip("Litestar 3 DI is installed.")
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    module = ModuleType("provider_app.features.accounts.providers")

    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        find_providers_in_module(module)
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        discover_providers("provider_app.features")
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        build_di_registry("provider_app.features")
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        service(_SampleClass)
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        factory(_sync_fn)
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        AutowireConfig(domain_packages="provider_app.features").build_di_registry()
    with pytest.raises(ImproperlyConfiguredException, match="Litestar 3"):
        Litestar(
            plugins=[AutowirePlugin(AutowireConfig(domain_packages="provider_app.features", discover_providers=True))]
        )


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_service_and_factory_input_validation() -> None:
    with pytest.raises(TypeError, match="requires a class"):
        service(cast("Any", _sync_fn))
    with pytest.raises(TypeError, match="requires a callable"):
        factory(cast("Any", 123))


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_discover_providers_with_service_factory_and_user_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "providers.py",
        """
        from collections.abc import AsyncIterator, Iterator
        from litestar.di import NamedDependency, Provider, TypeDependency, provide
        from litestar.params import FromQuery
        from litestar_autowire import factory, service

        EVENTS: list[str] = []

        @service(scope="app")
        class ConfigStore:
            def __init__(self) -> None:
                self.prefix = "acct"

        @factory(scope="request")
        def sync_token() -> str:
            return "sync-tok"

        @factory(scope="request")
        async def async_suffix() -> bytes:
            return b"async"

        @factory(scope="request")
        def sync_resource() -> Iterator[int]:
            EVENTS.append("sync:open")
            try:
                yield 7
            finally:
                EVENTS.append("sync:close")

        @factory(scope="request")
        async def async_resource() -> AsyncIterator[float]:
            EVENTS.append("async:open")
            try:
                yield 2.5
            finally:
                EVENTS.append("async:close")

        @provide(kind="named", key="greeting", scope="request", sync_to_thread=False)
        def default_greeting() -> str:
            return "from-discovery"

        @service(scope="handler")
        class AccountService:
            def __init__(
                self,
                store: ConfigStore,
                token: str,
                suffix: bytes,
                resource_id: int,
                weight: float,
                greeting: NamedDependency[str],
                tag: FromQuery[str] = "std",
            ) -> None:
                self.store = store
                self.token = token
                self.suffix = suffix
                self.resource_id = resource_id
                self.weight = weight
                self.greeting = greeting
                self.tag = tag

            def summary(self) -> str:
                return (
                    f"{self.store.prefix}:{self.token}:{self.suffix.decode()}:"
                    f"{self.resource_id}:{self.weight}:{self.greeting}:{self.tag}"
                )

        class PlainHelper:
            pass

        class UndecoratedChild(ConfigStore):
            pass

        explicit_provider = Provider(lambda: "explicit", kind="named", key="explicit_val", sync_to_thread=False)
        """,
    )
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get
        from litestar.di import NamedDependency, TypeDependency
        from provider_app.features.accounts.providers import AccountService

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def get_summary(
                self,
                account_service: TypeDependency[AccountService],
                explicit_val: NamedDependency[str],
            ) -> dict[str, str]:
                return {"summary": account_service.summary(), "explicit": explicit_val}
        """,
    )

    provider_cls = importlib.import_module("litestar.di").Provider
    override = provider_cls(lambda: "from-user", kind="named", key="greeting", scope="request", sync_to_thread=False)

    plugin = AutowirePlugin(AutowireConfig(domain_packages="provider_app.features", discover_providers=True))
    with caplog.at_level(logging.INFO, logger="litestar_autowire.plugin"):
        app = cast("Any", Litestar)(**LOGGING_KWARGS, dependencies=[override], plugins=[plugin])
        with TestClient(app=app) as client:
            response = client.get("/accounts/?tag=vip")
    second_app = cast("Any", Litestar)(**LOGGING_KWARGS, dependencies=[override], plugins=[plugin])
    assert second_app is not None

    assert response.status_code == 200
    assert response.json() == {"summary": "acct:sync-tok:async:7:2.5:from-user:vip", "explicit": "explicit"}

    providers_module = importlib.import_module("provider_app.features.accounts.providers")
    assert providers_module.EVENTS == ["sync:open", "async:open", "async:close", "sync:close"] or set(
        providers_module.EVENTS
    ) == {"sync:open", "sync:close", "async:open", "async:close"}
    assert providers_module.sync_token.sync_to_thread is False
    assert providers_module.async_suffix.sync_to_thread is False
    assert providers_module.sync_resource.sync_to_thread is False
    assert providers_module.async_resource.sync_to_thread is False
    assert any("providers=8" in record.message for record in caplog.records)


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_custom_dependency_scopes_rebinds_app_providers_without_mutating_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "providers.py",
        """
        from litestar_autowire import service

        @service(scope="app")
        class GlobalConfig:
            def __init__(self) -> None:
                self.label = "global-bound"
        """,
    )
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get
        from litestar.di import TypeDependency
        from provider_app.features.accounts.providers import GlobalConfig

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def get_config(self, cfg: TypeDependency[GlobalConfig]) -> dict[str, str]:
                return {"label": cfg.label}
        """,
    )

    provider_cls = importlib.import_module("litestar.di").Provider
    seeded = provider_cls.seed(key="seeded_flag", scope="app")
    rebound_seed = rebind_app_scope_provider(seeded, app_scope="request")
    assert seeded.scope == "app"
    assert rebound_seed.scope == "request"
    assert rebound_seed.is_seed is True

    app = cast("Any", Litestar)(
        dependency_scopes=["request", "handler"],
        plugins=[AutowirePlugin(AutowireConfig(domain_packages="provider_app.features", discover_providers=True))],
    )

    providers_module = importlib.import_module("provider_app.features.accounts.providers")
    assert isinstance(providers_module.GlobalConfig(), providers_module.GlobalConfig)
    assert providers_module.GlobalConfig.__autowire_provider__.scope == "app"
    assert app.dependencies[providers_module.GlobalConfig].scope == "request"

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {"label": "global-bound"}


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_duplicate_provider_keys_raise_value_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "providers.py",
        """
        from litestar_autowire import factory

        @factory(kind="named", key="shared_key")
        def first_val() -> str:
            return "a"
        """,
    )
    write_file(
        tmp_path / "provider_app" / "features" / "billing" / "providers.py",
        """
        from litestar_autowire import factory

        @factory(kind="named", key="shared_key")
        def second_val() -> str:
            return "b"
        """,
    )

    with pytest.raises(ValueError, match="Duplicate discovered DI provider key"):
        discover_providers("provider_app.features")


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_build_di_registry_resolves_services_standalone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "providers.py",
        """
        from litestar_autowire import factory, service

        @factory(scope="app")
        def region() -> str:
            return "us-central"

        @service(scope="handler")
        class ReportService:
            def __init__(self, region: str) -> None:
                self.region = region
        """,
    )

    config = AutowireConfig(domain_packages="provider_app.features")
    registry = config.build_di_registry(name="worker", scopes=("app", "handler"))
    providers_module = importlib.import_module("provider_app.features.accounts.providers")
    di_context_cls = importlib.import_module("litestar.di").DIContext

    async def resolve_report() -> str:
        async with (
            di_context_cls(registry, scope="app") as app_ctx,
            di_context_cls(registry, scope="handler", parent=app_ctx) as ctx,
        ):
            report = await ctx.solve(providers_module.ReportService)
            return cast("str", report.region)

    assert asyncio.run(resolve_report()) == "us-central"


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_factory_supports_kw_positional_and_nested_partials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "providers.py",
        """
        import functools
        from litestar_autowire import factory

        @factory(scope="app")
        def base_token() -> str:
            return "tok"

        def make_cfg(prefix: str, token: str, retries: int = 1) -> str:
            return f"{prefix}:{token}:{retries}"

        async def async_make_cfg(prefix: str, token: str) -> str:
            return f"{prefix}:{token}"

        class CallableMaker:
            def __init__(self, prefix: str) -> None:
                self.prefix = prefix

            def __call__(self, token: str, retries: int = 1) -> str:
                return f"{self.prefix}:{token}:{retries}"

        kw_cfg = factory(functools.partial(make_cfg, retries=2), kind="named", key="kw_cfg", scope="request")
        pos_cfg = factory(functools.partial(make_cfg, "pos"), kind="named", key="pos_cfg", scope="request")
        nested_cfg = factory(
            functools.partial(functools.partial(make_cfg, "nested"), retries=3),
            kind="named",
            key="nested_cfg",
            scope="request",
        )
        async_cfg = factory(
            functools.partial(async_make_cfg, "async"), kind="named", key="async_cfg", scope="request"
        )
        obj_cfg = factory(
            functools.partial(CallableMaker("obj"), retries=4), kind="named", key="obj_cfg", scope="request"
        )
        """,
    )
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller, get
        from litestar.di import NamedDependency

        class AccountController(Controller):
            path = "/accounts"

            @get("/")
            async def read_configs(
                self,
                kw_cfg: NamedDependency[str],
                pos_cfg: NamedDependency[str],
                nested_cfg: NamedDependency[str],
                async_cfg: NamedDependency[str],
                obj_cfg: NamedDependency[str],
            ) -> dict[str, str]:
                return {
                    "kw": kw_cfg,
                    "pos": pos_cfg,
                    "nested": nested_cfg,
                    "async": async_cfg,
                    "obj": obj_cfg,
                }
        """,
    )

    app = Litestar(
        plugins=[AutowirePlugin(AutowireConfig(domain_packages="provider_app.features", discover_providers=True))]
    )

    with TestClient(app=app) as client:
        assert client.get("/accounts/").json() == {
            "kw": "tok:tok:2",
            "pos": "pos:tok:1",
            "nested": "nested:tok:3",
            "async": "async:tok",
            "obj": "obj:tok:4",
        }


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 DI.")
def test_v3_generic_controller_and_unmatched_event_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", root_name="provider_app")
    write_file(
        tmp_path / "provider_app" / "features" / "accounts" / "controllers.py",
        """
        from typing import Generic, TypeVar
        from litestar import Controller, get

        T = TypeVar("T")

        class _BaseResourceController(Controller, Generic[T]):
            @get("/first", sync_to_thread=False)
            def first(self) -> dict[str, str]:
                return {"order": "first"}

            @get("/second", sync_to_thread=False)
            def second(self) -> dict[str, str]:
                return {"order": "second"}

        class AccountController(_BaseResourceController[str]):
            path = "/accounts"
        """,
    )

    app = Litestar(plugins=[AutowirePlugin(AutowireConfig(domain_packages="provider_app.features"))])

    with TestClient(app=app) as client:
        assert client.get("/accounts/first").json() == {"order": "first"}
        assert client.get("/accounts/second").json() == {"order": "second"}
        app.emit("unmatched.event", value=1)
