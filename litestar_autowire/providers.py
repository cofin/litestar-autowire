"""Litestar 3 dependency provider discovery and autowiring helpers."""

import functools
import inspect
from collections.abc import Callable, Iterable
from types import ModuleType, UnionType
from typing import Annotated, Any, Final, Literal, TypeVar, Union, cast, get_args, get_origin, overload

import litestar.di
import litestar.params
from litestar.exceptions import ImproperlyConfiguredException
from litestar.utils.signature import ParsedSignature, get_fn_type_hints

from litestar_autowire._compat import HAS_V3_DI
from litestar_autowire._internal import (
    DiscoveryCache,
    DiscoveryCacheKey,
    normalize_optional_str_tuple,
    normalize_str_tuple,
    validate_feature_filter,
)
from litestar_autowire.discovery import FeatureFilter, discover_components

__all__ = ("build_di_registry", "discover_providers", "factory", "find_providers_in_module", "service")

_SERVICE_PROVIDER_ATTR: Final[str] = "__autowire_provider__"
_ServiceT = TypeVar("_ServiceT")


def find_providers_in_module(module: ModuleType) -> list[Any]:
    """Return Litestar 3 ``Provider`` instances bound or attached to public names in ``module``.

    Collects module-level ``Provider`` instances (from ``Provider(...)``,
    ``@provide()``, and ``@factory``) alongside classes defined in ``module``
    decorated with ``@service``.

    Raises:
        ImproperlyConfiguredException: If the installed Litestar version does
            not ship ``litestar.di.Provider``.
    """
    provider_cls = _require_v3_provider_class()
    discovered: list[Any] = []
    for name, value in vars(module).items():
        if name.startswith("_"):
            continue
        if isinstance(value, provider_cls):
            discovered.append(value)
        elif inspect.isclass(value) and getattr(value, "__module__", None) == module.__name__:
            attached = vars(value).get(_SERVICE_PROVIDER_ATTR)
            if isinstance(attached, provider_cls):
                discovered.append(attached)
    return discovered


def discover_providers(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("providers",),
    *,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> list[Any]:
    """Discover Litestar 3 ``Provider`` instances under package feature folders.

    Raises:
        ImproperlyConfiguredException: If the installed Litestar version does
            not ship ``litestar.di.Provider``.
        ValueError: If two distinct providers declare the same dependency key.
    """
    _require_v3_provider_class()
    validate_feature_filter(feature_filter)
    active_cache = _cache if _cache is not None else DiscoveryCache()
    package_tuple = normalize_str_tuple(packages)
    module_tuple = normalize_str_tuple(module_names)
    include_tuple = normalize_optional_str_tuple(include_features)
    exclude_tuple = normalize_str_tuple(exclude_features)

    cache_key: DiscoveryCacheKey | None = None
    if feature_filter is None:
        cache_key = (package_tuple, module_tuple, include_tuple, exclude_tuple)
        cached = active_cache.providers.get(cache_key)
        if cached is not None:
            return list(cached)

    providers = discover_components(
        package_tuple,
        module_tuple,
        find_providers_in_module,
        include_features=include_tuple,
        exclude_features=exclude_tuple,
        feature_filter=feature_filter,
        _cache=active_cache,
    )
    _validate_unique_provider_keys(providers)
    if cache_key is not None:
        active_cache.providers[cache_key] = providers
    return list(providers)


def build_di_registry(
    packages: Iterable[str] | str,
    module_names: Iterable[str] | str = ("providers",),
    *,
    name: str = "autowire",
    scopes: Iterable[str] | None = None,
    include_features: Iterable[str] | str | None = None,
    exclude_features: Iterable[str] | str = (),
    feature_filter: FeatureFilter | None = None,
    _cache: DiscoveryCache | None = None,
) -> Any:
    """Build a standalone Litestar 3 ``DIRegistry`` from discovered providers.

    Workers and CLI commands can use this helper to resolve domain services
    outside a Litestar application.
    """
    registry_cls = _require_v3_registry_class()
    providers = discover_providers(
        packages,
        module_names,
        include_features=include_features,
        exclude_features=exclude_features,
        feature_filter=feature_filter,
        _cache=_cache,
    )
    return registry_cls(name, providers, scopes=scopes)


@overload
def service(cls: type[_ServiceT], /, *, scope: str = "handler", key: Any | None = None) -> type[_ServiceT]: ...


@overload
def service(
    cls: None = None, /, *, scope: str = "handler", key: Any | None = None
) -> Callable[[type[_ServiceT]], type[_ServiceT]]: ...


def service(cls: type[_ServiceT] | None = None, /, *, scope: str = "handler", key: Any | None = None) -> Any:
    """Mark a domain service class as an autowired Litestar 3 ``Provider``.

    Returns the decorated class unchanged so callers can import, instantiate,
    subclass, and use it in ``TypeDependency[MyService]`` annotations while
    attaching its constructed ``Provider`` for ``discover_providers()`` and
    ``AutowirePlugin``. Unmarked typed ``__init__`` parameters are automatically
    annotated with ``TypeDependency[...]`` while existing dependency and request
    parameter markers are preserved. Annotations must be resolvable at runtime
    because Litestar 3 providers do not consult handler signature namespaces.
    """

    def _decorate(target: Any) -> Any:
        if not inspect.isclass(target):
            msg = "service() requires a class."
            raise TypeError(msg)
        provider_cls = _require_v3_provider_class()
        parsed = _build_autowired_signature(target)
        provider = provider_cls(target, kind="type", scope=scope, key=key, signature=parsed)
        setattr(target, _SERVICE_PROVIDER_ATTR, provider)
        return target

    return _decorate if cls is None else _decorate(cls)


@overload
def factory(
    fn: Callable[..., Any],
    /,
    *,
    scope: str = "handler",
    kind: Literal["named", "type"] | None = None,
    key: Any | None = None,
    sync_to_thread: bool | None = None,
) -> Any: ...


@overload
def factory(
    fn: None = None,
    /,
    *,
    scope: str = "handler",
    kind: Literal["named", "type"] | None = None,
    key: Any | None = None,
    sync_to_thread: bool | None = None,
) -> Callable[[Callable[..., Any]], Any]: ...


def factory(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    scope: str = "handler",
    kind: Literal["named", "type"] | None = None,
    key: Any | None = None,
    sync_to_thread: bool | None = None,
) -> Any:
    """Wrap a factory callable as a Litestar 3 ``Provider``.

    Unmarked typed parameters are wired with ``TypeDependency[...]``. Plain
    synchronous non-generator callables default to ``sync_to_thread=False``;
    classes, async callables, and generators keep ``sync_to_thread=None``.
    """

    def _decorate(target: Any) -> Any:
        if not callable(target):
            msg = "factory() requires a callable."
            raise TypeError(msg)
        provider_cls = _require_v3_provider_class()
        resolved_kind = kind
        if resolved_kind is None and key is None:
            resolved_kind = "type"
        resolved_sync = sync_to_thread
        if resolved_sync is None and _is_plain_sync_callable(target):
            resolved_sync = False
        parsed = _build_autowired_signature(target)
        return provider_cls(
            target, kind=resolved_kind, scope=scope, key=key, sync_to_thread=resolved_sync, signature=parsed
        )

    return _decorate if fn is None else _decorate(fn)


def rebind_app_scope_provider(provider: Any, *, app_scope: str) -> Any:
    """Return ``provider`` rebound to ``app_scope`` when it targets ``"app"``."""
    if getattr(provider, "scope", None) != "app" or app_scope == "app":
        return provider
    provider_cls = _require_v3_provider_class()
    if getattr(provider, "is_seed", False):
        return provider_cls.seed(provider.key, scope=app_scope)
    fn = provider.fn
    sync_arg = provider.sync_to_thread if _is_plain_sync_callable(fn) else None
    return provider_cls(
        fn,
        kind=provider.kind,
        scope=app_scope,
        key=provider.key,
        sync_to_thread=sync_arg,
        signature=getattr(provider, "_signature", None),
    )


def _require_v3_provider_class() -> type[Any]:
    provider_cls = cast("type[Any] | None", getattr(litestar.di, "Provider", None))
    if not HAS_V3_DI or provider_cls is None:
        msg = "Provider discovery and service/factory helpers require Litestar 3 (`litestar.di.Provider`)."
        raise ImproperlyConfiguredException(msg)
    return provider_cls


def _require_v3_registry_class() -> type[Any]:
    registry_cls = cast("type[Any] | None", getattr(litestar.di, "DIRegistry", None))
    if not HAS_V3_DI or registry_cls is None:
        msg = "Standalone DIRegistry support requires Litestar 3 (`litestar.di.DIRegistry`)."
        raise ImproperlyConfiguredException(msg)
    return registry_cls


def _unwrap_partial(fn: object) -> object:
    target = fn
    while isinstance(target, functools.partial):
        target = target.func
    return target


def _bound_partial_keywords(fn: object) -> frozenset[str]:
    bound: set[str] = set()
    target = fn
    while isinstance(target, functools.partial):
        bound.update(target.keywords)
        target = target.func
    return frozenset(bound)


def _is_plain_sync_callable(fn: object) -> bool:
    target = _unwrap_partial(fn)
    if isinstance(target, type):
        return False
    call = (
        target
        if inspect.isroutine(target)
        else next((vars(cls)["__call__"] for cls in inspect.getmro(type(target)) if "__call__" in vars(cls)), None)
    )
    return not (
        inspect.iscoroutinefunction(call) or inspect.isgeneratorfunction(call) or inspect.isasyncgenfunction(call)
    )


def _build_autowired_signature(target: Callable[..., Any]) -> ParsedSignature:
    dependency_cls = cast("type[Any]", getattr(litestar.di, "Dependency", None))
    marker_candidates = (
        dependency_cls,
        getattr(litestar.di, "RequestParameter", None),
        getattr(litestar.params, "ParameterMarker", None),
    )
    marker_types: tuple[type[Any], ...] = tuple(item for item in marker_candidates if isinstance(item, type))
    type_marker = dependency_cls(kind="type")

    signature = inspect.signature(target)
    unwrapped = cast("Callable[..., Any]", _unwrap_partial(target))
    hints = get_fn_type_hints(unwrapped)
    bound_keywords = _bound_partial_keywords(target)
    wrapped_hints: dict[str, Any] = dict(hints)
    for name, param in signature.parameters.items():
        if name in bound_keywords or param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        hint = hints.get(name)
        if hint is None or hint is Any or _has_di_metadata(hint, marker_types):
            continue
        wrapped_hints[name] = Annotated[hint, type_marker]
    return ParsedSignature.from_signature(signature, wrapped_hints)


def _has_di_metadata(hint: object, marker_types: tuple[type[Any], ...]) -> bool:
    origin = get_origin(hint)
    if origin is Annotated:
        metadata = cast("tuple[object, ...]", getattr(hint, "__metadata__", ()))
        if any(isinstance(item, marker_types) for item in metadata):
            return True
    if origin in (Union, UnionType):
        return any(_has_di_metadata(arg, marker_types) for arg in get_args(hint))
    return False


def _validate_unique_provider_keys(providers: list[Any]) -> None:
    seen: dict[Any, Any] = {}
    for provider in providers:
        key = provider.key
        if key in seen:
            msg = f"Duplicate discovered DI provider key: {key!r}"
            raise ValueError(msg)
        seen[key] = provider
