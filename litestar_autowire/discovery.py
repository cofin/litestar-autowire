"""Package walkers used by :class:`litestar_autowire.AutowirePlugin`."""

import importlib
import importlib.util
import inspect
import logging
import pkgutil
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, TypeAlias, TypeVar, cast

from litestar import Controller
from litestar.events import EventListener

from litestar_autowire._internal import (
    DiscoveryCache,
    DiscoveryCacheKey,
    import_extra_module,
    is_requested_module_missing,
    normalize_optional_str_tuple,
    normalize_str_tuple,
    validate_feature_filter,
)

__all__ = (
    "FeatureFilter",
    "discover_components",
    "discover_controllers",
    "discover_feature_packages",
    "discover_listeners",
    "discover_queue_tasks",
    "find_controllers_in_module",
    "find_listeners_in_module",
    "import_optional_module",
)

FeatureFilter: TypeAlias = Callable[[str], bool]

logger = logging.getLogger(__name__)

_ComponentT = TypeVar("_ComponentT")
_NormalizedFilters: TypeAlias = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None, tuple[str, ...]]


def find_controllers_in_module(module: ModuleType) -> list[type[Controller]]:
    """Return controller classes defined directly in ``module``.

    Imported controller classes are ignored so shared base classes and re-exported
    controllers do not get registered twice.
    """
    controllers: list[type[Controller]] = []
    module_name = module.__name__
    for name, value in vars(module).items():
        if name.startswith("_") or not inspect.isclass(value) or value is Controller:
            continue
        if getattr(value, "__module__", None) != module_name:
            continue
        if issubclass(value, Controller):
            controllers.append(value)
    return controllers


def find_listeners_in_module(module: ModuleType) -> list[EventListener]:
    """Return Litestar event listeners bound to a name in ``module``.

    Listener decorators that were never applied to a callable are ignored
    because Litestar cannot register them.
    """
    return [
        value
        for value in vars(module).values()
        if isinstance(value, EventListener) and getattr(value, "fn", None) is not None
    ]


def discover_components(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str,
    finder: Callable[[ModuleType], Iterable[_ComponentT]],
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> list[_ComponentT]:
    """Discover arbitrary objects across domain packages using ``finder``.

    Walks each selected feature package and nested submodule tree matching
    ``module_names`` and deduplicates yielded objects by identity. External DI
    integrations can use this helper to gather framework-specific providers or
    registrars without custom package walking.
    """
    active_cache = _cache if _cache is not None else DiscoveryCache()
    package_tuple, module_tuple, include_tuple, exclude_tuple = _normalize_filters(
        packages, module_names, include_features, exclude_features, feature_filter
    )
    return _collect_components(
        active_cache,
        finder,
        package_tuple,
        module_tuple,
        include_tuple=include_tuple,
        exclude_tuple=exclude_tuple,
        feature_filter=feature_filter,
    )


def discover_controllers(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("controllers", "routes", "controller", "route"),
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> list[type[Controller]]:
    """Discover ``Controller`` subclasses under package feature folders."""
    active_cache = _cache if _cache is not None else DiscoveryCache()
    return _discover_cached_components(
        active_cache,
        active_cache.controllers,
        find_controllers_in_module,
        packages,
        module_names,
        include_features=include_features,
        exclude_features=exclude_features,
        feature_filter=feature_filter,
    )


def discover_listeners(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("events", "listeners"),
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> list[EventListener]:
    """Discover Litestar event listeners under package feature folders."""
    active_cache = _cache if _cache is not None else DiscoveryCache()
    return _discover_cached_components(
        active_cache,
        active_cache.listeners,
        find_listeners_in_module,
        packages,
        module_names,
        include_features=include_features,
        exclude_features=exclude_features,
        feature_filter=feature_filter,
    )


def discover_queue_tasks(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("jobs",),
    *,
    force_reload: bool = False,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> tuple[str, ...]:
    """Import ``litestar_queues`` task modules below the configured packages.

    When feature filters are provided, task discovery runs only against allowed
    feature packages so excluded packages are never imported.

    Returns:
        A sorted tuple of registered task names reported by ``litestar_queues``.

    Raises:
        MissingDependencyError: If ``litestar_queues`` is not installed.
        RuntimeError: If the installed ``litestar_queues`` package does not
            expose the required discovery functions.
        TypeError: If ``feature_filter`` is provided and is not callable.
    """
    package_tuple, module_tuple, include_tuple, exclude_tuple = _normalize_filters(
        packages, module_names, include_features, exclude_features, feature_filter
    )

    queues, discover_tasks = _load_queues_discovery()
    task_names: set[str] = set()
    if include_tuple is None and not exclude_tuple and feature_filter is None:
        for package_name in package_tuple:
            for module_name in module_tuple:
                task_names.update(discover_tasks(package_name, subpackage=module_name, force_reload=force_reload))
        return tuple(sorted(task_names))

    feature_packages = discover_feature_packages(
        package_tuple,
        include_features=include_tuple,
        exclude_features=exclude_tuple,
        feature_filter=feature_filter,
        _cache=_cache,
    )
    root_task_packages = _root_task_packages(feature_packages, package_tuple, module_tuple, frozenset(exclude_tuple))
    for module_path in root_task_packages:
        task_names.update(_load_queue_task_module(queues, module_path, force_reload=force_reload))
    for feature_package in feature_packages:
        if feature_package in package_tuple or feature_package in root_task_packages:
            continue
        if feature_package.rsplit(".", maxsplit=1)[-1] in module_tuple:
            task_names.update(_load_queue_task_module(queues, feature_package, force_reload=force_reload))
            continue
        for module_name in module_tuple:
            task_names.update(discover_tasks(feature_package, subpackage=module_name, force_reload=force_reload))
    return tuple(sorted(task_names))


def discover_feature_packages(
    packages: Iterable[str] | str,
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> tuple[str, ...]:
    """Discover configured package roots and their direct feature child packages.

    Filtering is applied before any child feature package is imported. When
    ``include_features`` or ``feature_filter`` is provided, only matching child
    feature packages are returned (unless a root package name is explicitly
    listed in ``include_features``). When only ``exclude_features`` is provided,
    the root package and all non-excluded child feature packages are returned.
    """
    active_cache = _cache if _cache is not None else DiscoveryCache()
    package_tuple, _, include_tuple, exclude_tuple = _normalize_filters(
        packages, (), include_features, exclude_features, feature_filter
    )
    exclude_set = frozenset(exclude_tuple)
    include_set = frozenset(include_tuple) if include_tuple is not None else None
    unfiltered = include_set is None and not exclude_set and feature_filter is None

    discovered: dict[str, None] = {}
    for package_name in package_tuple:
        for candidate in _iter_feature_packages(active_cache, package_name):
            if unfiltered or _is_feature_selected(
                candidate,
                root_name=package_name,
                include_set=include_set,
                exclude_set=exclude_set,
                feature_filter=feature_filter,
            ):
                discovered[candidate] = None
    return tuple(discovered)


def import_optional_module(module_path: str, *, _cache: DiscoveryCache | None = None) -> ModuleType | None:
    """Import an optional module without hiding dependency import failures."""
    if _cache is not None and module_path in _cache.modules:
        return _cache.modules[module_path]

    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(module_path, exc):
            if _cache is not None:
                _cache.modules[module_path] = None
            return None
        raise
    if _cache is not None:
        _cache.modules[module_path] = module
    return module


def _normalize_filters(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str,
    include_features: Iterable[str] | str | None,
    exclude_features: Iterable[str] | str,
    feature_filter: FeatureFilter | None,
) -> _NormalizedFilters:
    validate_feature_filter(feature_filter)
    return (
        normalize_str_tuple(packages),
        normalize_str_tuple(module_names),
        normalize_optional_str_tuple(include_features),
        normalize_str_tuple(exclude_features),
    )


def _discover_cached_components(
    active_cache: DiscoveryCache,
    component_cache: dict[DiscoveryCacheKey, list[_ComponentT]],
    find_in_module: Callable[[ModuleType], Iterable[_ComponentT]],
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str,
    *,
    include_features: Iterable[str] | str | None,
    exclude_features: Iterable[str] | str,
    feature_filter: FeatureFilter | None,
) -> list[_ComponentT]:
    package_tuple, module_tuple, include_tuple, exclude_tuple = _normalize_filters(
        packages, module_names, include_features, exclude_features, feature_filter
    )

    cache_key: DiscoveryCacheKey | None = None
    if feature_filter is None:
        cache_key = (package_tuple, module_tuple, include_tuple, exclude_tuple)
        cached = component_cache.get(cache_key)
        if cached is not None:
            return list(cached)

    result = _collect_components(
        active_cache,
        find_in_module,
        package_tuple,
        module_tuple,
        include_tuple=include_tuple,
        exclude_tuple=exclude_tuple,
        feature_filter=feature_filter,
    )
    if cache_key is not None:
        component_cache[cache_key] = result
    return list(result)


def _collect_components(
    active_cache: DiscoveryCache,
    find_in_module: Callable[[ModuleType], Iterable[_ComponentT]],
    package_tuple: tuple[str, ...],
    module_tuple: tuple[str, ...],
    *,
    include_tuple: tuple[str, ...] | None,
    exclude_tuple: tuple[str, ...],
    feature_filter: FeatureFilter | None,
) -> list[_ComponentT]:
    discovered: dict[int, _ComponentT] = {}
    feature_packages = discover_feature_packages(
        package_tuple,
        include_features=include_tuple,
        exclude_features=exclude_tuple,
        feature_filter=feature_filter,
        _cache=active_cache,
    )
    for feature_package in feature_packages:
        for module_name in module_tuple:
            for module in _iter_module_tree(active_cache, f"{feature_package}.{module_name}"):
                for component in find_in_module(module):
                    discovered.setdefault(id(component), component)
    return list(discovered.values())


def _load_queues_discovery() -> tuple[ModuleType, Callable[..., Iterable[str]]]:
    queues = import_extra_module("litestar_queues", extra="queues", feature="Task discovery")
    discover_tasks = getattr(queues, "discover_tasks", None)
    if discover_tasks is None:
        msg = "The installed 'litestar_queues' package does not expose discover_tasks()."
        raise RuntimeError(msg)
    return queues, cast("Callable[..., Iterable[str]]", discover_tasks)


def _root_task_packages(
    feature_packages: tuple[str, ...],
    root_packages: tuple[str, ...],
    module_names: tuple[str, ...],
    exclude_set: frozenset[str],
) -> list[str]:
    """Return the task modules that sit directly under a selected root package.

    ``litestar_queues.discover_tasks`` walks a whole package, so root task
    modules are loaded one by one to keep excluded sibling features unimported.
    """
    task_packages: list[str] = []
    for root_package in root_packages:
        if root_package not in feature_packages:
            continue
        for module_name in module_names:
            module_path = f"{root_package}.{module_name}"
            if module_name in exclude_set or module_path in exclude_set:
                continue
            if importlib.util.find_spec(module_path) is not None:
                task_packages.append(module_path)
    return task_packages


def _load_queue_task_module(queues: ModuleType, module_path: str, *, force_reload: bool) -> Iterable[str]:
    load_task_modules = getattr(queues, "load_task_modules", None)
    get_task_registry = getattr(queues, "get_task_registry", None)
    if load_task_modules is None or get_task_registry is None:
        msg = "Filtered root task discovery requires 'litestar_queues.load_task_modules' and 'get_task_registry'."
        raise RuntimeError(msg)
    load_task_modules((module_path,), force_reload=force_reload)
    return cast("Mapping[str, Any]", get_task_registry()).keys()


def _is_feature_selected(
    candidate: str,
    *,
    root_name: str,
    include_set: frozenset[str] | None,
    exclude_set: frozenset[str],
    feature_filter: FeatureFilter | None,
) -> bool:
    if candidate == root_name:
        if candidate in exclude_set:
            return False
        if include_set is not None:
            return candidate in include_set
        return feature_filter is None

    child_name = candidate.removeprefix(f"{root_name}.")
    if child_name in exclude_set or candidate in exclude_set:
        return False
    if include_set is not None and child_name not in include_set and candidate not in include_set:
        return False
    return feature_filter is None or bool(feature_filter(child_name))


def _iter_feature_packages(active_cache: DiscoveryCache, package_name: str) -> tuple[str, ...]:
    cached = active_cache.feature_packages.get(package_name)
    if cached is not None:
        return cached

    try:
        root = importlib.import_module(package_name)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(package_name, exc):
            logger.warning("Autowire package not found: %s", package_name)
            active_cache.feature_packages[package_name] = ()
            return ()
        raise

    if getattr(root, "__path__", None) is None:
        logger.warning("Autowire package has no __path__: %s", package_name)
        active_cache.feature_packages[package_name] = ()
        return ()

    children = _child_modules(root)
    feature_packages = (root.__name__, *(name for name in sorted(children) if children[name]))
    active_cache.feature_packages[package_name] = feature_packages
    return feature_packages


def _child_modules(package: ModuleType) -> dict[str, bool]:
    """Map each direct child module name of ``package`` to whether it is a package.

    Regular modules and packages come from ``pkgutil.iter_modules``. Directories
    without ``__init__.py`` are added as namespace packages unless their name
    starts with ``_`` or ``.`` or cannot be imported as a dotted path.
    """
    package_paths = [str(path) for path in package.__path__]
    prefix = f"{package.__name__}."
    children = {name: is_package for _, name, is_package in pkgutil.iter_modules(package_paths, prefix=prefix)}

    for package_path in package_paths:
        try:
            child_paths = list(Path(package_path).iterdir())
        except OSError as exc:
            logger.debug("Skipping unreadable package path %s: %s", package_path, exc)
            continue
        for child_path in child_paths:
            name = child_path.name
            if child_path.is_dir() and not name.startswith(("_", ".")) and "." not in name:
                children.setdefault(f"{prefix}{name}", True)
    return children


def _iter_module_tree(active_cache: DiscoveryCache, module_path: str) -> list[ModuleType]:
    module = import_optional_module(module_path, _cache=active_cache)
    if module is None:
        return []

    modules: list[ModuleType] = []
    if getattr(module, "__path__", None) is not None:
        for child_name in sorted(_child_modules(module)):
            modules.extend(_iter_module_tree(active_cache, child_name))
    modules.append(module)
    return modules
