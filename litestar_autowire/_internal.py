"""Shared internal helpers for Litestar Autowire."""

import importlib
from collections.abc import Iterable
from types import ModuleType
from typing import TYPE_CHECKING, Any, TypeAlias

from litestar_autowire.exceptions import MissingDependencyError

if TYPE_CHECKING:
    from litestar import Controller
    from litestar.events import EventListener

__all__ = (
    "DiscoveryCache",
    "DiscoveryCacheKey",
    "import_extra_module",
    "is_requested_module_missing",
    "normalize_optional_str_tuple",
    "normalize_str_tuple",
    "validate_feature_filter",
)

DiscoveryCacheKey: TypeAlias = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None, tuple[str, ...]]


class DiscoveryCache:
    """Instance-scoped discovery cache owned by :class:`litestar_autowire.AutowirePlugin`."""

    __slots__ = ("controllers", "feature_packages", "listeners", "modules", "providers")

    def __init__(self) -> None:
        self.controllers: dict[DiscoveryCacheKey, list[type[Controller]]] = {}
        self.listeners: dict[DiscoveryCacheKey, list[EventListener]] = {}
        self.providers: dict[DiscoveryCacheKey, list[Any]] = {}
        self.feature_packages: dict[str, tuple[str, ...]] = {}
        self.modules: dict[str, ModuleType | None] = {}

    def clear(self) -> None:
        """Clear all cached discovery entries for this instance."""
        self.controllers.clear()
        self.listeners.clear()
        self.providers.clear()
        self.feature_packages.clear()
        self.modules.clear()


def is_requested_module_missing(module_path: str, exc: ModuleNotFoundError) -> bool:
    """Return whether ``exc`` indicates ``module_path`` itself is absent."""
    missing_name = exc.name
    if not missing_name:
        return False
    return module_path == missing_name or module_path.startswith(f"{missing_name}.")


def import_extra_module(module_path: str, *, extra: str, feature: str) -> ModuleType:
    """Import an optional extra module without hiding transitive import errors.

    Raises:
        MissingDependencyError: If ``module_path`` itself is not installed.
        ModuleNotFoundError: If a transitive dependency inside ``module_path`` is missing.
    """
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(module_path, exc):
            package = module_path.partition(".")[0]
            raise MissingDependencyError(package, extra=extra, feature=feature) from exc
        raise


def normalize_str_tuple(value: Iterable[str] | str) -> tuple[str, ...]:
    """Normalize a string or iterable of strings into a deduplicated tuple."""
    if isinstance(value, str):
        return (value,)
    return tuple(dict.fromkeys(value))


def normalize_optional_str_tuple(value: Iterable[str] | str | None) -> tuple[str, ...] | None:
    """Normalize an optional string or iterable of strings into a deduplicated tuple."""
    if value is None:
        return None
    return normalize_str_tuple(value)


def validate_feature_filter(feature_filter: object) -> None:
    """Validate that ``feature_filter`` is ``None`` or callable."""
    if feature_filter is not None and not callable(feature_filter):
        msg = "feature_filter must be a callable accepting a feature name and returning a bool."
        raise TypeError(msg)
