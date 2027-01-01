"""Tests for package and component discovery helpers."""

import importlib
import logging
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from litestar_autowire import (
    MissingDependencyError,
    discover_components,
    discover_controllers,
    discover_feature_packages,
    discover_listeners,
    discover_queue_tasks,
    find_controllers_in_module,
    find_listeners_in_module,
)
from tests.unit.helpers import create_domain_package, install_fake_module, prepend_syspath, write_file


def test_discover_feature_packages_sorts_and_skips_hidden_and_unimportable_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "zeta", "alpha", "_private")
    write_file(tmp_path / "example_app" / "features" / "my-assets" / "__init__.py")
    (tmp_path / "example_app" / "features" / "v1.0").mkdir()
    (tmp_path / "example_app" / "features" / ".hidden").mkdir()
    (tmp_path / "example_app" / "features" / "_cache").mkdir()
    write_file(tmp_path / "example_app" / "features" / "beta" / "controllers.py")

    discovered = discover_feature_packages("example_app.features")

    assert discovered == (
        "example_app.features",
        "example_app.features._private",
        "example_app.features.alpha",
        "example_app.features.beta",
        "example_app.features.my-assets",
        "example_app.features.zeta",
    )


def test_discover_feature_packages_logs_unreadable_directory_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    original_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> Any:
        if self.name == "features":
            msg = "permission denied"
            raise OSError(msg)
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    with caplog.at_level(logging.DEBUG, logger="litestar_autowire.discovery"):
        discovered = discover_feature_packages("example_app.features")

    assert discovered == ("example_app.features", "example_app.features.accounts")
    assert any("Skipping unreadable package path" in record.message for record in caplog.records)


def test_discover_controllers_walks_nested_subpackages_and_namespace_subpackages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "__init__.py",
        """
        from litestar import Controller

        class RootPackageController(Controller):
            path = "/root"
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v1" / "__init__.py",
        """
        from litestar import Controller

        class V1InitController(Controller):
            path = "/v1"
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v2" / "items.py",
        """
        from litestar import Controller

        class V2NamespaceController(Controller):
            path = "/v2"
        """,
    )
    write_file(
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(tmp_path / "example_app" / "features" / "accounts" / "controllers" / "__init__.py")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers" / "v1" / "__init__.py",
        "import missing_nested_dependency",
    )

    with pytest.raises(ModuleNotFoundError) as exc_info:
        discover_controllers(("example_app.features",))

    assert exc_info.value.name == "missing_nested_dependency"


def test_discovery_reraises_missing_dependency_from_configured_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepend_syspath(monkeypatch, tmp_path)
    write_file(tmp_path / "broken_app" / "__init__.py")
    write_file(tmp_path / "broken_app" / "features" / "__init__.py", "import missing_autowire_dependency")

    with pytest.raises(ModuleNotFoundError) as exc_info:
        discover_controllers(("broken_app.features",))

    assert exc_info.value.name == "missing_autowire_dependency"

    write_file(tmp_path / "broken_app" / "unnamed" / "__init__.py", 'raise ModuleNotFoundError("unnamed failure")')
    with pytest.raises(ModuleNotFoundError, match="unnamed failure"):
        discover_controllers(("broken_app.unnamed",))


def test_missing_and_non_package_configured_targets_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepend_syspath(monkeypatch, tmp_path)
    write_file(tmp_path / "example_app" / "__init__.py")
    write_file(tmp_path / "example_app" / "plain_module.py", "VALUE = 1")

    assert discover_controllers(("missing_autowire_app.features",)) == []
    assert discover_feature_packages(("example_app.plain_module",)) == ()


def test_find_controllers_ignores_private_and_imported_classes_and_find_listeners_skips_unbound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    write_file(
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
    write_file(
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
    write_file(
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


def test_standalone_discovery_is_fresh_per_call_and_sees_new_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch)
    assert discover_controllers(("example_app.features",)) == []

    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    importlib.invalidate_caches()

    discovered = discover_controllers(("example_app.features",))
    assert [cls.__name__ for cls in discovered] == ["AccountController"]


def test_discover_components_deduplicates_across_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing")
    write_file(tmp_path / "example_app" / "shared_token.py", "SHARED = object()\n")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "providers.py",
        "from example_app.shared_token import SHARED\nLOCAL = object()\nITEMS = (SHARED, LOCAL)\n",
    )
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "providers.py",
        "from example_app.shared_token import SHARED\nITEMS = (SHARED,)\n",
    )

    def find_items(module: ModuleType) -> tuple[object, ...]:
        return cast("tuple[object, ...]", getattr(module, "ITEMS", ()))

    items = discover_components("example_app.features", "providers", find_items)
    assert len(items) == 2


def test_discover_queue_tasks_error_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_missing(name: str) -> ModuleType:
        msg = "No module named 'litestar_queues'"
        raise ModuleNotFoundError(msg, name="litestar_queues")

    monkeypatch.setattr(importlib, "import_module", raise_missing)
    with pytest.raises(MissingDependencyError, match=r"litestar-autowire\[queues\]") as missing_info:
        discover_queue_tasks("example_app.features")
    assert missing_info.value.package == "litestar_queues"
    assert missing_info.value.extra == "queues"
    assert issubclass(MissingDependencyError, ImportError)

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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filter_kwargs: dict[str, Any], expected: tuple[str, ...]
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing", "legacy")
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "controllers.py",
        'raise RuntimeError("legacy controllers must never be imported")',
    )
    write_file(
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
    write_file(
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "legacy")
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    write_file(tmp_path / "example_app" / "features" / "jobs.py", "ROOT_LOADED = True\n")
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py", "ACCOUNTS_LOADED = True\n")

    discovered_packages: list[str] = []
    loaded_root_modules: list[tuple[str, ...]] = []

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        discovered_packages.append(package)
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_root_modules.append(modules)
        return len(modules)

    install_fake_module(
        monkeypatch,
        "litestar_queues",
        discover_tasks=fake_discover_tasks,
        load_task_modules=fake_load_task_modules,
        get_task_registry=lambda: {"root.cleanup": object()},
    )

    tasks = discover_queue_tasks("example_app.features", exclude_features=("legacy",))

    assert discovered_packages == ["example_app.features.accounts"]
    assert loaded_root_modules == [("example_app.features.jobs",)]
    assert tasks == ("example_app.features.accounts.jobs", "root.cleanup")
    assert "example_app.features.legacy" not in sys.modules


def test_discover_queue_tasks_handles_root_jobs_subpackage_and_exclusion_and_single_force_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "jobs", "legacy")
    write_file(
        tmp_path / "example_app" / "features" / "legacy" / "__init__.py",
        'raise RuntimeError("legacy feature must never be imported")',
    )
    write_file(tmp_path / "example_app" / "features" / "jobs" / "cleanup.py", "EXECUTION_COUNT = 1\n")
    write_file(tmp_path / "example_app" / "features" / "accounts" / "jobs.py")

    loaded_modules: list[tuple[tuple[str, ...], bool]] = []
    discovered_packages: list[str] = []

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        discovered_packages.append(package)
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_modules.append((modules, force_reload))
        for module_name in modules:
            assert module_name not in sys.modules
            importlib.import_module(module_name)
        return len(modules)

    install_fake_module(
        monkeypatch,
        "litestar_queues",
        discover_tasks=fake_discover_tasks,
        load_task_modules=fake_load_task_modules,
        get_task_registry=lambda: {"root.jobs.cleanup": object()},
    )

    tasks = discover_queue_tasks("example_app.features", exclude_features=("legacy",), force_reload=True)
    assert loaded_modules == [(("example_app.features.jobs",), True)]
    assert discovered_packages == ["example_app.features.accounts"]
    assert tasks == ("example_app.features.accounts.jobs", "root.jobs.cleanup")
    assert "example_app.features.legacy" not in sys.modules

    del sys.modules["example_app.features.jobs"]
    loaded_modules.clear()
    discovered_packages.clear()
    write_file(
        tmp_path / "example_app" / "features" / "jobs" / "__init__.py",
        'raise RuntimeError("excluded root jobs package must never be imported")',
    )

    excluded_tasks = discover_queue_tasks("example_app.features", exclude_features=("jobs", "legacy"))
    assert loaded_modules == []
    assert discovered_packages == ["example_app.features.accounts"]
    assert excluded_tasks == ("example_app.features.accounts.jobs",)
    assert "example_app.features.jobs" not in sys.modules


def test_discover_queue_tasks_loads_selected_root_task_package_and_requires_loader_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "jobs")
    write_file(tmp_path / "example_app" / "features" / "jobs" / "cleanup.py")
    loaded_modules: list[tuple[str, ...]] = []

    def fake_discover_tasks(package: str, subpackage: str = "jobs", *, force_reload: bool = False) -> tuple[str, ...]:
        return (f"{package}.{subpackage}",)

    def fake_load_task_modules(modules: tuple[str, ...], *, force_reload: bool = False) -> int:
        loaded_modules.append(modules)
        return len(modules)

    def select_jobs(name: str) -> bool:
        return name == "jobs"

    install_fake_module(monkeypatch, "litestar_queues", discover_tasks=fake_discover_tasks)

    with pytest.raises(RuntimeError, match="load_task_modules"):
        discover_queue_tasks("example_app.features", feature_filter=select_jobs)

    install_fake_module(
        monkeypatch,
        "litestar_queues",
        discover_tasks=fake_discover_tasks,
        load_task_modules=fake_load_task_modules,
        get_task_registry=lambda: {"jobs.cleanup": object()},
    )

    assert discover_queue_tasks("example_app.features", feature_filter=select_jobs) == ("jobs.cleanup",)
    assert loaded_modules == [("example_app.features.jobs",)]


def test_dynamic_feature_filter_is_not_stale_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    create_domain_package(tmp_path, monkeypatch, "accounts", "billing")
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "controllers.py",
        """
        from litestar import Controller

        class AccountController(Controller):
            path = "/accounts"
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "billing" / "controllers.py",
        """
        from litestar import Controller

        class BillingController(Controller):
            path = "/billing"
        """,
    )
    write_file(
        tmp_path / "example_app" / "features" / "accounts" / "events.py",
        """
        from litestar.events import listener

        @listener("accounts.event")
        async def accounts_event(data: object) -> None:
            return None
        """,
    )
    write_file(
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
