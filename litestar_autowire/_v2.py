"""Lazily imported Litestar 2 route-handler compatibility helpers."""

import types
from collections.abc import Callable, Sequence
from typing import Any, cast

from litestar.exceptions import ImproperlyConfiguredException
from litestar.handlers import BaseRouteHandler, HTTPRouteHandler
from litestar.handlers.websocket_handlers import WebsocketListenerRouteHandler
from litestar.utils.predicates import is_async_callable
from litestar.utils.sync import AsyncCallable

from litestar_autowire._internal import offload_sync_callable

__all__ = ("get_v2_handler_fn", "set_v2_handler_fn", "wrap_v2_routes")


def get_v2_handler_fn(handler: BaseRouteHandler) -> Callable[..., Any] | None:
    """Return the underlying callable for a Litestar 2 handler, or ``None``."""
    try:
        fn = handler.fn
    except (AttributeError, ImproperlyConfiguredException):
        return None
    if isinstance(handler, WebsocketListenerRouteHandler):
        return _unwrap_v2_listener_fn(fn)
    if isinstance(handler, HTTPRouteHandler) and handler.sync_to_thread is True and not is_async_callable(fn):
        return offload_sync_callable(cast("Callable[..., Any]", fn))
    return cast("Callable[..., Any]", fn)


def set_v2_handler_fn(handler: BaseRouteHandler, fn: Callable[..., Any]) -> None:
    """Replace a Litestar 2 handler callable without patching ``merge``."""
    if isinstance(handler, WebsocketListenerRouteHandler):
        handler(fn)
        return
    object.__setattr__(handler, "_fn", fn)
    if isinstance(handler, HTTPRouteHandler) and is_async_callable(fn):
        object.__setattr__(handler, "sync_to_thread", None)


def wrap_v2_routes(routes: Sequence[Any], *, wrap_handler: Callable[[BaseRouteHandler], None]) -> None:
    """Apply ``wrap_handler`` to each distinct route handler returned by ``Router.register``."""
    seen: set[int] = set()
    for route in routes:
        handlers = getattr(route, "route_handlers", None)
        candidates = handlers if handlers is not None else (getattr(route, "route_handler", None),)
        for handler in candidates:
            if isinstance(handler, BaseRouteHandler) and id(handler) not in seen:
                seen.add(id(handler))
                wrap_handler(handler)


def _unwrap_v2_listener_fn(fn: Any) -> Callable[..., Any]:
    owner = fn.__self__ if isinstance(fn, types.MethodType) else None
    candidate = fn.__func__ if isinstance(fn, types.MethodType) else fn
    inner = getattr(candidate, "_fn", None)
    if inner is None:
        return cast("Callable[..., Any]", fn)
    raw = inner.func if isinstance(inner, AsyncCallable) else inner
    return types.MethodType(raw, owner) if owner is not None else cast("Callable[..., Any]", raw)
