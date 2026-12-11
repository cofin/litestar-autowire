"""Package walkers used by :class:`litestar_autowire.AutowirePlugin`."""

import importlib
import importlib.util
import inspect
import logging
import pkgutil
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, TypeAlias, cast

from litestar import Controller
from litestar.events import EventListener

from litestar_autowire._internal import (
    is_requested_module_missing,
    normalize_optional_str_tuple,
    normalize_str_tuple,
    validate_feature_filter,
)

__all__ = (
    "FeatureFilter",
    "clear_autowire_cache",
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

_DiscoveryCacheKey: TypeAlias = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None, tuple[str, ...]]
_controller_cache: dict[_DiscoveryCacheKey, list[type[Controller]]] = {}
_listener_cache: dict[_DiscoveryCacheKey, list[EventListener]] = {}
_feature_package_cache: dict[str, tuple[str, ...]] = {}
_module_import_cache: dict[str, ModuleType | None] = {}


def clear_autowire_cache() -> None:
    """Clear cached discovery results."""
    _controller_cache.clear()
    _listener_cache.clear()
    _feature_package_cache.clear()
    _module_import_cache.clear()


def find_controllers_in_module(module: ModuleType) -> list[type[Controller]]:
    """Return controller classes defined directly in ``module``.

    Imported controller classes and underscore-prefixed classes are ignored so
    shared base classes and re-exported controllers do not get registered twice.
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
    """Return Litestar event listeners defined directly in ``module``.

    Private names and listeners imported from other modules are ignored so
    re-exported listeners are not registered unintentionally.
    """
    listeners: list[EventListener] = []
    module_name = module.__name__
    for name, value in vars(module).items():
        if name.startswith("_") or not isinstance(value, EventListener):
            continue
        if getattr(value, "fn", None) is None:
            continue
        listener_module = _listener_module_name(value)
        if listener_module is not None and listener_module != module_name:
            continue
        listeners.append(value)
    return listeners


def discover_controllers(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("controllers", "routes", "controller", "route"),
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
) -> list[type[Controller]]:
    """Discover ``Controller`` subclasses under package feature folders."""
    package_tuple = normalize_str_tuple(packages)
    module_tuple = normalize_str_tuple(module_names)
    include_tuple = normalize_optional_str_tuple(include_features)
    exclude_tuple = normalize_str_tuple(exclude_features)
    validate_feature_filter(feature_filter)

    cache_key: _DiscoveryCacheKey | None = None
    if feature_filter is None:
        cache_key = (package_tuple, module_tuple, include_tuple, exclude_tuple)
        cached = _controller_cache.get(cache_key)
        if cached is not None:
            return list(cached)

    discovered: list[type[Controller]] = []
    feature_packages = discover_feature_packages(
        package_tuple, include_features=include_tuple, exclude_features=exclude_tuple, feature_filter=feature_filter
    )
    for feature_package in feature_packages:
        for module_name in module_tuple:
            module_path = f"{feature_package}.{module_name}"
            for module in _iter_module_tree(module_path):
                discovered.extend(find_controllers_in_module(module))

    result = _dedupe(discovered)
    if cache_key is not None:
        _controller_cache[cache_key] = result
    return list(result)


def discover_listeners(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("events", "listeners"),
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
) -> list[EventListener]:
    """Discover Litestar event listeners under package feature folders."""
    package_tuple = normalize_str_tuple(packages)
    module_tuple = normalize_str_tuple(module_names)
    include_tuple = normalize_optional_str_tuple(include_features)
    exclude_tuple = normalize_str_tuple(exclude_features)
    validate_feature_filter(feature_filter)

    cache_key: _DiscoveryCacheKey | None = None
    if feature_filter is None:
        cache_key = (package_tuple, module_tuple, include_tuple, exclude_tuple)
        cached = _listener_cache.get(cache_key)
        if cached is not None:
            return list(cached)

    discovered: list[EventListener] = []
    feature_packages = discover_feature_packages(
        package_tuple, include_features=include_tuple, exclude_features=exclude_tuple, feature_filter=feature_filter
    )
    for feature_package in feature_packages:
        for module_name in module_tuple:
            module_path = f"{feature_package}.{module_name}"
            for module in _iter_module_tree(module_path):
                discovered.extend(find_listeners_in_module(module))

    result = _dedupe(discovered)
    if cache_key is not None:
        _listener_cache[cache_key] = result
    return list(result)


def discover_queue_tasks(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("jobs",),
    *,
    force_reload: bool = False,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
) -> tuple[str, ...]:
    """Import ``litestar_queues`` task modules below the configured packages.

    When feature filters are provided, task discovery runs only against allowed
    feature packages so excluded packages are never imported.

    Returns:
        A sorted tuple of registered task names reported by ``litestar_queues``.

    Raises:
        RuntimeError: If task discovery is enabled without installing
            ``litestar-autowire[queues]`` or a compatible ``litestar_queues``.
        TypeError: If ``feature_filter`` is provided and is not callable.
    """
    package_tuple = normalize_str_tuple(packages)
    module_tuple = normalize_str_tuple(module_names)
    include_tuple = normalize_optional_str_tuple(include_features)
    exclude_tuple = normalize_str_tuple(exclude_features)
    validate_feature_filter(feature_filter)

    queues, discover_tasks = _load_queues_discovery()
    has_filters = include_tuple is not None or bool(exclude_tuple) or feature_filter is not None
    if not has_filters:
        return _discover_unfiltered_queue_tasks(discover_tasks, package_tuple, module_tuple, force_reload=force_reload)

    filtered_packages = discover_feature_packages(
        package_tuple, include_features=include_tuple, exclude_features=exclude_tuple, feature_filter=feature_filter
    )
    return _discover_filtered_queue_tasks(
        queues,
        discover_tasks,
        frozenset(package_tuple),
        filtered_packages,
        module_tuple,
        exclude_set=frozenset(exclude_tuple),
        force_reload=force_reload,
    )


def discover_feature_packages(
    packages: Iterable[str] | str,
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
) -> tuple[str, ...]:
    """Discover configured package roots and their direct feature child packages.

    Filtering is applied before any child feature package is imported. When
    ``include_features`` or ``feature_filter`` is provided, only matching child
    feature packages are returned (unless a root package name is explicitly
    listed in ``include_features``). When only ``exclude_features`` is provided,
    the root package and all non-excluded child feature packages are returned.
    """
    package_tuple = normalize_str_tuple(packages)
    include_tuple = normalize_optional_str_tuple(include_features)
    exclude_tuple = normalize_str_tuple(exclude_features)
    validate_feature_filter(feature_filter)

    include_set = frozenset(include_tuple) if include_tuple is not None else None
    exclude_set = frozenset(exclude_tuple)

    discovered: list[str] = []
    seen: set[str] = set()
    for package_name in package_tuple:
        candidates = _iter_feature_packages(package_name)
        for feature_package in _filter_feature_packages(
            package_name, candidates, include_set=include_set, exclude_set=exclude_set, feature_filter=feature_filter
        ):
            if feature_package in seen:
                continue
            seen.add(feature_package)
            discovered.append(feature_package)
    return tuple(discovered)


def import_optional_module(module_path: str) -> ModuleType | None:
    """Import an optional module without hiding dependency import failures."""
    return _import_optional_module(module_path)


def _load_queues_discovery() -> tuple[ModuleType, Callable[..., Iterable[str]]]:
    try:
        queues = importlib.import_module("litestar_queues")
    except ModuleNotFoundError as exc:
        if is_requested_module_missing("litestar_queues", exc):
            msg = "Task discovery requires the optional 'litestar-autowire[queues]' dependency."
            raise RuntimeError(msg) from exc
        raise

    discover_tasks = getattr(queues, "discover_tasks", None)
    if discover_tasks is None or not callable(discover_tasks):
        msg = "The installed 'litestar_queues' package does not expose discover_tasks()."
        raise RuntimeError(msg)
    return queues, cast("Callable[..., Iterable[str]]", discover_tasks)


def _discover_unfiltered_queue_tasks(
    discover_tasks: Callable[..., Iterable[str]],
    packages: tuple[str, ...],
    module_names: tuple[str, ...],
    *,
    force_reload: bool,
) -> tuple[str, ...]:
    task_names: set[str] = set()
    for package_name in packages:
        for module_name in module_names:
            task_names.update(discover_tasks(package_name, subpackage=module_name, force_reload=force_reload))
    return tuple(sorted(task_names))


def _discover_filtered_queue_tasks(
    queues: ModuleType,
    discover_tasks: Callable[..., Iterable[str]],
    root_set: frozenset[str],
    filtered_packages: tuple[str, ...],
    module_names: tuple[str, ...],
    *,
    exclude_set: frozenset[str],
    force_reload: bool,
) -> tuple[str, ...]:
    task_names, loaded_root_task_packages = _discover_root_queue_tasks(
        queues, root_set, filtered_packages, module_names, exclude_set=exclude_set, force_reload=force_reload
    )
    module_name_set = frozenset(module_names)
    for feature_package in filtered_packages:
        if feature_package in root_set or feature_package in loaded_root_task_packages:
            continue
        if feature_package.rsplit(".", maxsplit=1)[-1] in module_name_set:
            task_names.update(_load_queue_task_module(queues, feature_package, force_reload=force_reload))
            continue
        for module_name in module_names:
            task_names.update(discover_tasks(feature_package, subpackage=module_name, force_reload=force_reload))
    return tuple(sorted(task_names))


def _discover_root_queue_tasks(
    queues: ModuleType,
    root_set: frozenset[str],
    filtered_packages: tuple[str, ...],
    module_names: tuple[str, ...],
    *,
    exclude_set: frozenset[str],
    force_reload: bool,
) -> tuple[set[str], set[str]]:
    task_names: set[str] = set()
    loaded_root_task_packages: set[str] = set()
    for feature_package in filtered_packages:
        if feature_package not in root_set:
            continue
        for module_name in module_names:
            root_module_path = f"{feature_package}.{module_name}"
            if module_name in exclude_set or root_module_path in exclude_set:
                continue
            if importlib.util.find_spec(root_module_path) is None:
                continue
            task_names.update(_load_queue_task_module(queues, root_module_path, force_reload=force_reload))
            loaded_root_task_packages.add(root_module_path)
    return task_names, loaded_root_task_packages


def _load_queue_task_module(queues: ModuleType, module_path: str, *, force_reload: bool) -> Iterable[str]:
    load_task_modules = getattr(queues, "load_task_modules", None)
    get_task_registry = getattr(queues, "get_task_registry", None)
    if (
        load_task_modules is None
        or not callable(load_task_modules)
        or get_task_registry is None
        or not callable(get_task_registry)
    ):
        msg = "Filtered root task discovery requires 'litestar_queues.load_task_modules' and 'get_task_registry'."
        raise RuntimeError(msg)
    load_task_modules((module_path,), force_reload=force_reload)
    registry = cast("Mapping[str, Any]", get_task_registry())
    return registry.keys()


def _listener_module_name(listener_obj: EventListener) -> str | None:
    fn = getattr(listener_obj, "fn", None)
    if fn is None:
        return None
    unwrapped = inspect.unwrap(fn)
    module_name: str | None = getattr(unwrapped, "__module__", None)
    if module_name and module_name != EventListener.__module__:
        return module_name
    for cell in getattr(unwrapped, "__closure__", None) or ():
        try:
            cell_value = cell.cell_contents
        except ValueError:
            continue
        if callable(cell_value):
            target_module: str | None = getattr(inspect.unwrap(cell_value), "__module__", None)
            if target_module and target_module != EventListener.__module__:
                return target_module
    return None


def _filter_feature_packages(
    root_name: str,
    candidates: list[str],
    *,
    include_set: frozenset[str] | None,
    exclude_set: frozenset[str],
    feature_filter: FeatureFilter | None,
) -> list[str]:
    if include_set is None and not exclude_set and feature_filter is None:
        return candidates

    prefix = f"{root_name}."
    return [
        candidate
        for candidate in candidates
        if _is_feature_selected(
            candidate,
            root_name=root_name,
            prefix=prefix,
            include_set=include_set,
            exclude_set=exclude_set,
            feature_filter=feature_filter,
        )
    ]


def _is_feature_selected(
    candidate: str,
    *,
    root_name: str,
    prefix: str,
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

    child_name = candidate.removeprefix(prefix)
    if child_name in exclude_set or candidate in exclude_set:
        return False
    if include_set is not None and child_name not in include_set and candidate not in include_set:
        return False
    return feature_filter is None or bool(feature_filter(child_name))


def _iter_feature_packages(package_name: str) -> list[str]:
    cached = _feature_package_cache.get(package_name)
    if cached is not None:
        return list(cached)

    try:
        root = importlib.import_module(package_name)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(package_name, exc):
            logger.warning("Autowire package not found: %s", package_name)
            _feature_package_cache[package_name] = ()
            return []
        raise

    root_paths = getattr(root, "__path__", None)
    if root_paths is None:
        logger.warning("Autowire package has no __path__: %s", package_name)
        _feature_package_cache[package_name] = ()
        return []

    feature_packages = _find_feature_packages(root.__name__, tuple(str(path) for path in root_paths))
    _feature_package_cache[package_name] = tuple(feature_packages)
    return list(feature_packages)


def _find_feature_packages(root_name: str, root_paths: tuple[str, ...]) -> list[str]:
    child_packages: set[str] = set()

    for _, module_name, is_package in pkgutil.iter_modules(root_paths, prefix=f"{root_name}."):
        if not is_package:
            continue
        child_name = module_name.rsplit(".", maxsplit=1)[-1]
        if child_name.startswith("_") or not child_name.isidentifier():
            continue
        child_packages.add(module_name)

    for root_path in root_paths:
        try:
            child_paths = sorted(Path(root_path).iterdir(), key=lambda path: path.name)
        except OSError:
            continue
        for child_path in child_paths:
            if _is_feature_directory(child_path):
                child_packages.add(f"{root_name}.{child_path.name}")

    return [root_name, *sorted(child_packages)]


def _is_feature_directory(path: Path) -> bool:
    return path.is_dir() and not path.name.startswith(("_", ".")) and path.name.isidentifier()


def _iter_module_tree(module_path: str) -> list[ModuleType]:
    root_module = _import_optional_module(module_path)
    if root_module is None:
        return []

    modules: list[ModuleType] = []
    seen_names: set[str] = {root_module.__name__}
    _collect_child_modules(root_module, modules, seen_names)
    modules.append(root_module)
    return modules


def _discover_direct_child_modules(package: ModuleType) -> dict[str, bool]:
    package_paths = getattr(package, "__path__", None)
    if package_paths is None:
        return {}

    prefix = f"{package.__name__}."
    discovered = {
        child_name: is_package
        for _, child_name, is_package in pkgutil.iter_modules(package_paths, prefix=prefix)
        if not (short_name := child_name.rsplit(".", maxsplit=1)[-1]).startswith("_") and short_name.isidentifier()
    }

    for raw_path in package_paths:
        try:
            child_paths = sorted(Path(raw_path).iterdir(), key=lambda path: path.name)
        except OSError:
            continue
        for child_path in child_paths:
            if _is_feature_directory(child_path):
                discovered.setdefault(f"{prefix}{child_path.name}", True)

    return discovered


def _collect_child_modules(package: ModuleType, modules: list[ModuleType], seen_names: set[str]) -> None:
    discovered_children = _discover_direct_child_modules(package)
    for child_name in sorted(discovered_children):
        if child_name in seen_names:
            continue
        seen_names.add(child_name)
        child_module = _import_optional_module(child_name)
        if child_module is None:
            continue
        if discovered_children[child_name]:
            _collect_child_modules(child_module, modules, seen_names)
        modules.append(child_module)


def _import_optional_module(module_path: str) -> ModuleType | None:
    if module_path in _module_import_cache:
        return _module_import_cache[module_path]

    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(module_path, exc):
            _module_import_cache[module_path] = None
            return None
        raise
    _module_import_cache[module_path] = module
    return module


def _dedupe(items: list[Any]) -> list[Any]:
    seen: set[int] = set()
    result: list[Any] = []
    for item in items:
        key = id(item)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result
