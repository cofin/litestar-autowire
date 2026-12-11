"""Integration objects for Litestar Autowire."""

import importlib
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Protocol, TypeAlias, TypeGuard, cast, get_origin

from litestar.handlers import BaseRouteHandler

from litestar_autowire._internal import is_requested_module_missing, normalize_str_tuple
from litestar_autowire.discovery import discover_feature_packages, discover_queue_tasks, import_optional_module

if TYPE_CHECKING:
    from litestar import Controller
    from litestar.config.app import AppConfig
    from litestar.events import EventListener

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
    "DishkaIntegration",
    "QueuesIntegration",
    "detect_integrations",
    "normalize_integrations",
    "resolve_dotted_callable",
)

AutowireLoaderCallable: TypeAlias = Callable[[str], object]


def _new_task_name_set() -> set[str]:
    return set()


@dataclass(slots=True)
class AutowireContext:
    """Shared state passed to Autowire integrations."""

    app_config: "AppConfig"
    config: "AutowireConfig"
    feature_packages: tuple[str, ...]
    controllers: list["type[Controller]"]
    listeners: list["EventListener"]
    router_class: type[Any] | None = None
    task_names: set[str] = field(default_factory=_new_task_name_set)
    loaded_task_count: int = 0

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
        validated = _validate_task_count(count)
        self.loaded_task_count += validated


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
        _validate_loader_inputs(name, loader)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "modules", normalize_str_tuple(modules))
        object.__setattr__(self, "loader", loader)

    def on_autowire(self, context: AutowireContext) -> None:
        """Load configured modules for every discovered feature package."""
        loader = resolve_dotted_callable(self.loader) if isinstance(self.loader, str) else self.loader
        for feature_package in context.feature_packages:
            for module_name in self.modules:
                module_path = f"{feature_package}.{module_name}"
                if import_optional_module(module_path) is None:
                    continue
                result = loader(module_path)
                if isinstance(result, int) and not isinstance(result, bool):
                    context.record_task_count(result)


@dataclass(frozen=True, slots=True)
class DishkaIntegration:
    """Wrap discovered controllers with Dishka's Litestar router."""

    name: str = field(default="dishka", init=False)

    def detect(self, context: AutowireContext) -> bool:
        """Return whether discovered controllers ask Dishka for dependencies.

        Detection reads handler annotations only and never imports Dishka. It
        stays off when a router class is already chosen, when Dishka has not
        been imported by the application, and for handlers that were already
        wrapped with Dishka's ``inject`` decorator.
        """
        if context.router_class is not None or "dishka" not in sys.modules:
            return False
        return any(
            self._requests_injection(handler)
            for controller in context.controllers
            for handler in self._route_handlers(controller)
        )

    def on_autowire(self, context: AutowireContext) -> None:
        """Resolve and apply Dishka's router class."""
        if context.router_class is not None:
            return
        try:
            litestar_integration = importlib.import_module("dishka.integrations.litestar")
        except ModuleNotFoundError as exc:
            if is_requested_module_missing("dishka.integrations.litestar", exc):
                msg = "Dishka router support requires the optional 'litestar-autowire[dishka]' dependency."
                raise RuntimeError(msg) from exc
            raise
        context.router_class = cast("type[Any]", litestar_integration.DishkaRouter)

    @staticmethod
    def _route_handlers(controller: "type[Controller]") -> Iterator[BaseRouteHandler]:
        for klass in controller.__mro__:
            for value in vars(klass).values():
                if isinstance(value, BaseRouteHandler):
                    yield value

    @staticmethod
    def _requests_injection(handler: BaseRouteHandler) -> bool:
        fn = getattr(handler, "fn", None)
        if fn is None or getattr(fn, "__dishka_injected__", False):
            return False
        try:
            annotations = tuple(getattr(fn, "__annotations__", {}).values())
        except NameError:
            return False
        return any(_is_dishka_annotation(annotation) for annotation in annotations)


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
        if not all(discover_feature_packages(package_name) for package_name in config.domain_packages):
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
        )
        context.task_names.update(task_names)

    @staticmethod
    def _is_queue_plugin(plugin: object) -> bool:
        return any(
            klass.__name__ == "QueuePlugin" and klass.__module__.partition(".")[0] == "litestar_queues"
            for klass in type(plugin).__mro__
        )


BUILTIN_INTEGRATIONS: dict[str, Callable[[], AutowireIntegration]] = {
    "dishka": DishkaIntegration,
    "queues": QueuesIntegration,
}
SUPPORTED_INTEGRATIONS = frozenset(BUILTIN_INTEGRATIONS)
BUILTIN_INTEGRATION_TYPES = (DishkaIntegration, QueuesIntegration)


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
    integrations = tuple(_normalize_integration(integration) for integration in _as_integration_tuple(value))
    _validate_integration_names(integrations)
    return integrations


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


def _is_dishka_annotation(annotation: object) -> bool:
    if isinstance(annotation, str):
        return "FromDishka" in annotation or "FromComponent" in annotation
    if get_origin(annotation) is not Annotated:
        return False
    metadata = cast("tuple[object, ...]", getattr(annotation, "__metadata__", ()))
    return any(type(item).__module__.partition(".")[0] == "dishka" for item in metadata)


def _normalize_integration(integration: AutowireIntegrationInput) -> AutowireIntegration:
    if isinstance(integration, str):
        integration_type = BUILTIN_INTEGRATIONS.get(integration)
        if integration_type is None:
            msg = f"Unsupported Autowire integration(s): {integration}"
            raise ValueError(msg)
        return integration_type()
    if not _is_autowire_integration(integration):
        msg = "Autowire integration objects must define a non-empty string 'name' and callable 'on_autowire'."
        raise TypeError(msg)
    return integration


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


def _validate_integration_names(integrations: tuple[AutowireIntegration, ...]) -> None:
    seen: set[str] = set()
    for integration in integrations:
        if integration.name in seen:
            msg = f"Duplicate Autowire integration name: {integration.name}"
            raise ValueError(msg)
        seen.add(integration.name)
        if integration.name in SUPPORTED_INTEGRATIONS and not isinstance(integration, BUILTIN_INTEGRATION_TYPES):
            msg = f"Custom Autowire integration name conflict with built-in integration: {integration.name}"
            raise ValueError(msg)


def _is_autowire_integration(value: object) -> TypeGuard[AutowireIntegration]:
    if isinstance(value, str):
        return False
    name = getattr(value, "name", None)
    hook = getattr(value, "on_autowire", None)
    return isinstance(name, str) and bool(name.strip()) and callable(hook)


def _validate_loader_inputs(name: object, loader: object) -> None:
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


def _validate_task_count(count: object) -> int:
    if isinstance(count, bool) or not isinstance(count, int):
        msg = "Task count must be an integer."
        raise TypeError(msg)
    if count < 0:
        msg = "Task count must be zero or greater."
        raise ValueError(msg)
    return count
