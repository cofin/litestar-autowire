"""Version compatibility helpers for Litestar 2 and 3."""

import importlib
from collections.abc import Callable, Sequence
from types import ModuleType
from typing import TYPE_CHECKING, Any, Final, cast

import litestar.di
from litestar import Controller, Router
from litestar.handlers import BaseRouteHandler, HTTPRouteHandler, WebsocketRouteHandler
from litestar.utils.predicates import is_async_callable

from litestar_autowire._internal import normalize_async_callable

if TYPE_CHECKING:
    from litestar.config.app import AppConfig

__all__ = (
    "HAS_V3_DI",
    "IS_LITESTAR_V2",
    "create_wrapping_router_class",
    "get_handler_fn",
    "outermost_dependency_scope",
    "set_handler_fn",
)

IS_LITESTAR_V2: Final[bool] = hasattr(BaseRouteHandler, "ownership_layers")
HAS_V3_DI: Final[bool] = getattr(litestar.di, "Provider", None) is not None


def _load_v2() -> ModuleType:
    return importlib.import_module("litestar_autowire._v2")


def get_handler_fn(handler: BaseRouteHandler) -> Callable[..., Any] | None:
    """Return the underlying callable for ``handler``, or ``None`` when unset.

    Unwraps ``AsyncCallable`` (including ``MethodType(AsyncCallable, self)``)
    into a coroutine function via ``functools.wraps`` so wrappers receive the
    original name, signature, and type hints while preserving ``self`` binding
    and ``sync_to_thread`` worker-thread execution.
    """
    if IS_LITESTAR_V2:
        return cast("Callable[..., Any] | None", _load_v2().get_v2_handler_fn(handler))
    fn = cast("Callable[..., Any] | None", getattr(handler, "fn", None))
    return None if fn is None else normalize_async_callable(fn)


def set_handler_fn(handler: BaseRouteHandler, fn: Callable[..., Any]) -> None:
    """Replace ``handler``'s callable across Litestar 2 and 3.

    Litestar 2 delegates to the lazily imported ``_v2`` module. On Litestar 3,
    ``fn`` is a writable slot and ``has_sync_callable`` must be cleared when a
    sync HTTP handler is wrapped into an async callable so
    ``HTTPRouteHandler.merge()`` does not warn on ``sync_to_thread``.
    """
    if IS_LITESTAR_V2:
        _load_v2().set_v2_handler_fn(handler, fn)
        return
    object.__setattr__(handler, "fn", fn)
    if isinstance(handler, HTTPRouteHandler) and getattr(handler, "has_sync_callable", False) and is_async_callable(fn):
        object.__setattr__(handler, "has_sync_callable", False)


def outermost_dependency_scope(app_config: "AppConfig") -> str:
    """Return the outermost configured dependency scope, defaulting to ``"app"``."""
    scopes = cast("Sequence[str] | None", getattr(app_config, "dependency_scopes", None))
    if scopes:
        return scopes[0]
    return "app"


def create_wrapping_router_class(
    base_router_class: type[Router] | None,
    *,
    http: Callable[[Any], Any] | None = None,
    websocket: Callable[[Any], Any] | None = None,
    should_wrap: Callable[[BaseRouteHandler], bool] | None = None,
) -> type[Router]:
    """Build a ``Router`` subclass that wraps copied controller route handlers.

    Controllers are converted to fresh routers so the original ``Controller``
    class attributes are never mutated. Both Litestar 2 (where ``Router.register``
    runs during ``__init__``) and Litestar 3 (where ``Router.__init__`` stores
    ``route_handlers`` directly) are handled without patching ``merge``.
    """
    router_base: type[Router] = base_router_class or Router

    def _apply_wrap(handler: BaseRouteHandler) -> None:
        _wrap_handler(handler, http=http, websocket=websocket, should_wrap=should_wrap)

    def _init(self: Router, path: str, *, route_handlers: Sequence[Any], **kwargs: Any) -> None:
        base_init = cast("Any", router_base).__init__
        if IS_LITESTAR_V2:
            base_init(self, path=path, route_handlers=route_handlers, **kwargs)
            return
        wrapped = _wrap_v3_items(route_handlers, wrap_handler=_apply_wrap)
        base_init(self, path=path, route_handlers=wrapped, **kwargs)

    def _register(self: Router, value: Any) -> Any:
        routes = cast("Any", router_base).register(self, value)
        if IS_LITESTAR_V2 and routes:
            _load_v2().wrap_v2_routes(routes, wrap_handler=_apply_wrap)
        return routes

    namespace: dict[str, Any] = {"__slots__": (), "__init__": _init, "register": _register}
    return cast("type[Router]", type(f"Wrapped{router_base.__name__}", (router_base,), namespace))


def _wrap_handler(
    handler: BaseRouteHandler,
    *,
    http: Callable[[Any], Any] | None,
    websocket: Callable[[Any], Any] | None,
    should_wrap: Callable[[BaseRouteHandler], bool] | None,
) -> None:
    if should_wrap is not None and not should_wrap(handler):
        return
    fn = get_handler_fn(handler)
    if fn is None or (
        getattr(fn, "__module__", "") == "litestar.routes.http" and getattr(fn, "__name__", "") == "options_handler"
    ):
        return
    if isinstance(handler, HTTPRouteHandler) and http is not None:
        set_handler_fn(handler, http(fn))
    elif isinstance(handler, WebsocketRouteHandler) and websocket is not None:
        set_handler_fn(handler, websocket(fn))


def _wrap_v3_items(route_handlers: Sequence[Any], *, wrap_handler: Callable[[BaseRouteHandler], None]) -> list[Any]:
    wrapped_items: list[Any] = []
    for item in route_handlers:
        target: Any = item
        if isinstance(item, type) and issubclass(item, Controller):
            target = cast("Any", item)().as_router()
        if isinstance(target, Router):
            for handler in dict.fromkeys(
                h
                for h in cast("Sequence[Any]", getattr(target, "route_handlers", ()))
                if isinstance(h, BaseRouteHandler)
            ):
                wrap_handler(handler)
        wrapped_items.append(target)
    return wrapped_items
