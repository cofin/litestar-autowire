"""Integration objects for Litestar Autowire."""

import importlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, TypeAlias, TypeGuard, cast

from litestar_autowire._compat import create_wrapping_router_class
from litestar_autowire._internal import DiscoveryCache, is_requested_module_missing, normalize_str_tuple
from litestar_autowire.discovery import discover_feature_packages, discover_queue_tasks, import_optional_module

if TYPE_CHECKING:
    from litestar import Controller, Router
    from litestar.config.app import AppConfig
    from litestar.events import EventListener
    from litestar.handlers import BaseRouteHandler

    from litestar_autowire.config import AutowireConfig

__all__ = (
    "BUILTIN_INTEGRATIONS",
    "BUILTIN_INTEGRATION_TYPES",
    "SUPPORTED_INTEGRATIONS",
    "AutowireContext",
    "AutowireIntegration",
    "AutowireIntegrationInput",
    "AutowireIntegrationsInput",
    "AutowireLoader",
    "AutowireLoaderCallable",
    "HandlerWrapper",
    "QueuesIntegration",
    "detect_integrations",
    "normalize_integrations",
    "resolve_dotted_callable",
)

AutowireLoaderCallable: TypeAlias = Callable[[str], object]


@dataclass(slots=True)
class AutowireContext:
    """Shared state passed to Autowire integrations."""

    app_config: "AppConfig"
    config: "AutowireConfig"
    feature_packages: tuple[str, ...]
    controllers: list["type[Controller]"]
    listeners: list["EventListener"]
    providers: list[Any] = field(default_factory=list[Any])
    router_class: "type[Router] | None" = None
    task_names: set[str] = field(default_factory=set[str])
    loaded_task_count: int = 0
    discovery_cache: DiscoveryCache | None = field(default=None, repr=False)

    @property
    def task_count(self) -> int:
        """Return the total task count reported by integrations."""
        return len(self.task_names) + self.loaded_task_count

    def record_task_count(self, count: int) -> None:
        """Add a task count reported by a loader integration.

        Raises:
            TypeError: If ``count`` is a boolean or not an integer.
            ValueError: If ``count`` is negative.
        """
        self.loaded_task_count += self._validate_task_count(count)

    @staticmethod
    def _validate_task_count(count: object) -> int:
        if isinstance(count, bool) or not isinstance(count, int):
            msg = "Task count must be an integer."
            raise TypeError(msg)
        if count < 0:
            msg = "Task count must be zero or greater."
            raise ValueError(msg)
        return count


class AutowireIntegration(Protocol):
    """Protocol for extending Autowire's discovery lifecycle."""

    @property
    def name(self) -> str:
        """Integration name used for validation and diagnostics."""
        ...

    def on_autowire(self, context: AutowireContext) -> None:
        """Apply integration behavior to the shared Autowire context."""
        ...


AutowireIntegrationInput: TypeAlias = str | AutowireIntegration
AutowireIntegrationsInput: TypeAlias = Iterable[AutowireIntegrationInput] | AutowireIntegrationInput


@dataclass(frozen=True, slots=True, init=False)
class AutowireLoader:
    """Load discovered feature modules with a callable or dotted callable string."""

    name: str
    modules: tuple[str, ...]
    loader: AutowireLoaderCallable | str

    def __init__(self, *, name: str, modules: Iterable[str] | str, loader: AutowireLoaderCallable | str) -> None:
        """Initialize the loader integration.

        Args:
            name: Integration name used for validation and diagnostics.
            modules: Submodule names to load below each discovered feature package.
            loader: Callable or ``"pkg.module:func"`` string called with each
                existing module path.

        Raises:
            ValueError: If ``name`` is empty or whitespace-only, or if ``loader``
                is an empty or whitespace-only string.
            TypeError: If ``loader`` is neither a callable nor a dotted string.
        """
        self._validate_inputs(name, loader)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "modules", normalize_str_tuple(modules))
        object.__setattr__(self, "loader", loader)

    def on_autowire(self, context: AutowireContext) -> None:
        """Load configured modules for every discovered feature package."""
        loader = resolve_dotted_callable(self.loader) if isinstance(self.loader, str) else self.loader
        for feature_package in context.feature_packages:
            for module_name in self.modules:
                module_path = f"{feature_package}.{module_name}"
                if import_optional_module(module_path, _cache=context.discovery_cache) is None:
                    continue
                result = loader(module_path)
                if isinstance(result, int) and not isinstance(result, bool):
                    context.record_task_count(result)

    @staticmethod
    def _validate_inputs(name: object, loader: object) -> None:
        if not isinstance(name, str) or not name.strip():
            msg = "AutowireLoader requires a non-empty name."
            raise ValueError(msg)
        if isinstance(loader, str):
            if not loader.strip():
                msg = "AutowireLoader requires a non-empty dotted callable string."
                raise ValueError(msg)
        elif not callable(loader):
            msg = "AutowireLoader requires a callable or dotted callable string."
            raise TypeError(msg)


@dataclass(frozen=True, slots=True, init=False)
class HandlerWrapper:
    """Wrap discovered controller route handlers before Litestar merges layers.

    External dependency injection frameworks and handler decorators can pass
    their HTTP and WebSocket wrappers here without relying on framework-specific
    integrations or mutating ``Controller`` classes.
    """

    name: str
    http: Callable[[Any], Any] | None
    websocket: Callable[[Any], Any] | None
    should_wrap: "Callable[[BaseRouteHandler], bool] | None"

    def __init__(
        self,
        *,
        name: str = "handler-wrapper",
        http: Callable[[Any], Any] | None = None,
        websocket: Callable[[Any], Any] | None = None,
        should_wrap: "Callable[[BaseRouteHandler], bool] | None" = None,
    ) -> None:
        """Initialize the handler wrapper integration.

        Args:
            name: Integration name used for validation and diagnostics.
            http: Wrapper applied to discovered ``HTTPRouteHandler`` callables.
            websocket: Wrapper applied to discovered ``WebsocketRouteHandler`` callables.
            should_wrap: Optional predicate deciding whether a handler is wrapped.

        Raises:
            ValueError: If ``name`` is blank or both ``http`` and ``websocket`` are ``None``.
            TypeError: If ``http``, ``websocket``, or ``should_wrap`` is not callable.
        """
        self._validate_inputs(name, http, websocket, should_wrap)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "http", http)
        object.__setattr__(self, "websocket", websocket)
        object.__setattr__(self, "should_wrap", should_wrap)

    def on_autowire(self, context: AutowireContext) -> None:
        """Wrap ``context.router_class`` with a handler-wrapping router subclass."""
        context.router_class = create_wrapping_router_class(
            context.router_class, http=self.http, websocket=self.websocket, should_wrap=self.should_wrap
        )

    @staticmethod
    def _validate_inputs(name: object, http: object, websocket: object, should_wrap: object) -> None:
        if not isinstance(name, str) or not name.strip():
            msg = "HandlerWrapper requires a non-empty name."
            raise ValueError(msg)
        if http is None and websocket is None:
            msg = "HandlerWrapper requires at least one of 'http' or 'websocket'."
            raise ValueError(msg)
        for label, value in (("http", http), ("websocket", websocket), ("should_wrap", should_wrap)):
            if value is not None and not callable(value):
                msg = f"HandlerWrapper.{label} must be callable or None."
                raise TypeError(msg)


@dataclass(frozen=True, slots=True)
class QueuesIntegration:
    """Discover Litestar Queues task modules."""

    name: str = field(default="queues", init=False)

    def detect(self, context: AutowireContext) -> bool:
        """Return whether the application registers the Litestar Queues plugin.

        Detection stays off when no domain or task modules are configured and
        when any configured domain package cannot be resolved, so a detected
        integration never fails on a package the plugin already warned about.
        """
        config = context.config
        if not config.domain_packages or not config.task_modules:
            return False
        if not all(
            discover_feature_packages(package_name, _cache=context.discovery_cache)
            for package_name in config.domain_packages
        ):
            return False
        return any(self._is_queue_plugin(plugin) for plugin in context.app_config.plugins)

    def on_autowire(self, context: AutowireContext) -> None:
        """Import task modules through ``litestar_queues.discover_tasks``."""
        include_features = context.config.include_features
        feature_filter = context.config.feature_filter
        if feature_filter is not None:
            include_features = context.feature_packages
            feature_filter = None

        task_names = discover_queue_tasks(
            context.config.domain_packages,
            context.config.task_modules,
            force_reload=context.config.force_reload_tasks,
            include_features=include_features,
            exclude_features=context.config.exclude_features,
            feature_filter=feature_filter,
            _cache=context.discovery_cache,
        )
        context.task_names.update(task_names)

    @staticmethod
    def _is_queue_plugin(plugin: object) -> bool:
        return any(
            klass.__name__ == "QueuePlugin" and klass.__module__.partition(".")[0] == "litestar_queues"
            for klass in type(plugin).__mro__
        )


BUILTIN_INTEGRATIONS: dict[str, Callable[[], AutowireIntegration]] = {"queues": QueuesIntegration}
SUPPORTED_INTEGRATIONS = frozenset(BUILTIN_INTEGRATIONS)
BUILTIN_INTEGRATION_TYPES = (QueuesIntegration,)


def detect_integrations(context: AutowireContext) -> tuple[AutowireIntegration, ...]:
    """Return built-in integrations the application uses but did not list.

    Integrations already named in ``context.config.integrations`` are skipped,
    so listing one explicitly always takes precedence over detection.
    """
    detected: list[AutowireIntegration] = []
    for integration_type in BUILTIN_INTEGRATION_TYPES:
        integration = integration_type()
        if context.config.integration_enabled(integration.name):
            continue
        if integration.detect(context):
            detected.append(integration)
    return tuple(detected)


def normalize_integrations(value: AutowireIntegrationsInput) -> tuple[AutowireIntegration, ...]:
    """Normalize integration aliases and objects into integration instances."""
    normalized: list[AutowireIntegration] = []
    seen: set[str] = set()
    for raw in _as_integration_tuple(value):
        if isinstance(raw, str):
            integration_type = BUILTIN_INTEGRATIONS.get(raw)
            if integration_type is None:
                msg = f"Unsupported Autowire integration(s): {raw}"
                raise ValueError(msg)
            integration: AutowireIntegration = integration_type()
        elif _is_autowire_integration(raw):
            integration = raw
        else:
            msg = "Autowire integration objects must define a non-empty string 'name' and callable 'on_autowire'."
            raise TypeError(msg)

        if integration.name in seen:
            msg = f"Duplicate Autowire integration name: {integration.name}"
            raise ValueError(msg)
        seen.add(integration.name)
        if integration.name in SUPPORTED_INTEGRATIONS and not isinstance(integration, BUILTIN_INTEGRATION_TYPES):
            msg = f"Custom Autowire integration name conflict with built-in integration: {integration.name}"
            raise ValueError(msg)
        normalized.append(integration)
    return tuple(normalized)


def resolve_dotted_callable(value: str) -> AutowireLoaderCallable:
    """Resolve a ``pkg.module:func`` string to a callable.

    Supports dotted attribute paths such as ``"pkg.module:Loader.discover"`` as
    well as fallback ``"pkg.module.func"`` syntax.
    """
    module_name, separator, attribute_path = value.partition(":")
    if not separator:
        module_name, separator, attribute_path = value.rpartition(".")
    if not module_name or not attribute_path or not separator or module_name.startswith("."):
        msg = "Dotted callables must use 'pkg.module:func'."
        raise ValueError(msg)

    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if is_requested_module_missing(module_name, exc):
            msg = f"Could not import module for dotted callable: {module_name}"
            raise ValueError(msg) from exc
        raise

    target: object = module
    for attribute_name in attribute_path.split("."):
        if not attribute_name:
            msg = "Dotted callables must use 'pkg.module:func'."
            raise ValueError(msg)
        try:
            target = getattr(target, attribute_name)
        except AttributeError as exc:
            msg = f"Dotted callable module {module_name!r} does not define {attribute_path!r}."
            raise ValueError(msg) from exc

    if not callable(target):
        msg = f"Dotted callable {module_name}:{attribute_path} is not callable."
        raise TypeError(msg)
    return cast("AutowireLoaderCallable", target)


def _as_integration_tuple(value: AutowireIntegrationsInput) -> tuple[AutowireIntegrationInput, ...]:
    if isinstance(value, str):
        return (value,)
    if _is_autowire_integration(value):
        return (value,)
    try:
        return tuple(cast("Iterable[AutowireIntegrationInput]", value))
    except TypeError as exc:
        msg = "Autowire integrations must be strings, integration objects, or iterables of those values."
        raise TypeError(msg) from exc


def _is_autowire_integration(value: object) -> TypeGuard[AutowireIntegration]:
    name = getattr(value, "name", None)
    hook = getattr(value, "on_autowire", None)
    return isinstance(name, str) and bool(name.strip()) and callable(hook)
