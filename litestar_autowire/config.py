"""Configuration objects for Litestar Autowire."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from litestar_autowire._internal import normalize_optional_str_tuple, normalize_str_tuple, validate_feature_filter
from litestar_autowire.discovery import FeatureFilter, discover_feature_packages, discover_queue_tasks
from litestar_autowire.integrations import (
    SUPPORTED_INTEGRATIONS,
    AutowireIntegration,
    AutowireIntegrationsInput,
    normalize_integrations,
)

__all__ = ("SUPPORTED_INTEGRATIONS", "AutowireConfig")


@dataclass(frozen=True, slots=True, init=False)
class AutowireConfig:
    """Configure domain package-based Litestar component discovery.

    Attributes:
        domain_packages: Dotted domain package names to inspect. Each package
            and its direct child packages are checked for configured
            controller, listener, and task submodules.
        integrations: Optional built-in integration names or custom integration
            objects. Supported built-in values are ``"dishka"`` to wrap
            discovered controllers in Dishka's Litestar router and ``"queues"``
            to import task modules with ``litestar_queues.discover_tasks``.
        include_features: Optional allowlist of child feature package names (or
            full dotted package paths) to include before import. When set, only
            matching feature packages are discovered.
        exclude_features: Child feature package names (or full dotted package
            paths) to skip before import. Takes precedence over
            ``include_features``.
        feature_filter: Optional callable receiving each discovered child
            feature name and returning whether that feature should be imported.
        discover_controllers: Register discovered ``Controller`` subclasses.
        discover_listeners: Register discovered Litestar event listeners.
        controller_modules: Submodule names that may contain controllers.
        listener_modules: Submodule names that may contain event listeners.
        task_modules: Subpackage names that may contain ``litestar_queues`` tasks.
        router_class: Optional router class used to wrap discovered controllers.
            Pass ``litestar.Router`` or a compatible router type.
        before_request: Optional hook attached to the wrapper router.
        after_response: Optional hook attached to the wrapper router.
        force_reload_tasks: Re-import task modules already loaded by
            ``litestar_queues``.
        log_discovered: Emit startup logs summarizing discovered components.
        detect_integrations: Enable built-in integrations the application
            already uses without listing them. ``"dishka"`` is detected when a
            discovered controller handler declares ``FromDishka`` parameters
            and ``"queues"`` when the ``litestar_queues`` plugin is registered
            on the application. Listed integrations and an explicit
            ``router_class`` always take precedence.
    """

    domain_packages: tuple[str, ...] = ()
    integrations: tuple[AutowireIntegration, ...] = ()
    discover_controllers: bool = True
    discover_listeners: bool = True
    controller_modules: tuple[str, ...] = ("controllers", "routes", "controller", "route")
    listener_modules: tuple[str, ...] = ("events", "listeners")
    task_modules: tuple[str, ...] = ("jobs",)
    router_class: type[Any] | None = None
    before_request: Any | None = None
    after_response: Any | None = None
    force_reload_tasks: bool = False
    log_discovered: bool = True
    include_features: tuple[str, ...] | None = None
    exclude_features: tuple[str, ...] = ()
    feature_filter: FeatureFilter | None = None
    detect_integrations: bool = True

    def __init__(
        self,
        *,
        domain_packages: Iterable[str] | str = (),
        integrations: AutowireIntegrationsInput = (),
        include_features: Iterable[str] | str | None = None,
        exclude_features: Iterable[str] | str = (),
        feature_filter: FeatureFilter | None = None,
        discover_controllers: bool = True,
        discover_listeners: bool = True,
        controller_modules: Iterable[str] | str = ("controllers", "routes", "controller", "route"),
        listener_modules: Iterable[str] | str = ("events", "listeners"),
        task_modules: Iterable[str] | str = ("jobs",),
        router_class: type[Any] | None = None,
        before_request: Any | None = None,
        after_response: Any | None = None,
        force_reload_tasks: bool = False,
        log_discovered: bool = True,
        detect_integrations: bool = True,
        extensions: Any | None = None,
    ) -> None:
        """Initialize and normalize discovery configuration."""
        if extensions is not None:
            msg = "AutowireConfig.extensions was renamed to integrations. Use integrations=[...]."
            raise TypeError(msg)

        validate_feature_filter(feature_filter)

        object.__setattr__(self, "domain_packages", normalize_str_tuple(domain_packages))
        object.__setattr__(self, "integrations", normalize_integrations(integrations))
        object.__setattr__(self, "include_features", normalize_optional_str_tuple(include_features))
        object.__setattr__(self, "exclude_features", normalize_str_tuple(exclude_features))
        object.__setattr__(self, "feature_filter", feature_filter)
        object.__setattr__(self, "discover_controllers", discover_controllers)
        object.__setattr__(self, "discover_listeners", discover_listeners)
        object.__setattr__(self, "controller_modules", normalize_str_tuple(controller_modules))
        object.__setattr__(self, "listener_modules", normalize_str_tuple(listener_modules))
        object.__setattr__(self, "task_modules", normalize_str_tuple(task_modules))
        object.__setattr__(self, "router_class", router_class)
        object.__setattr__(self, "before_request", before_request)
        object.__setattr__(self, "after_response", after_response)
        object.__setattr__(self, "force_reload_tasks", force_reload_tasks)
        object.__setattr__(self, "log_discovered", log_discovered)
        object.__setattr__(self, "detect_integrations", detect_integrations)

    def integration_enabled(self, name: str) -> bool:
        """Return whether an integration with ``name`` is enabled."""
        return any(integration.name == name for integration in self.integrations)

    def resolve_feature_packages(self) -> tuple[str, ...]:
        """Return the feature packages selected by this configuration.

        Worker and command-line processes can call this to walk the same
        packages the plugin uses without building an application.
        """
        return discover_feature_packages(
            self.domain_packages,
            include_features=self.include_features,
            exclude_features=self.exclude_features,
            feature_filter=self.feature_filter,
        )

    def load_queue_tasks(self) -> tuple[str, ...]:
        """Import ``litestar_queues`` task modules selected by this configuration.

        Uses the configured domain packages, task modules, feature filters, and
        reload setting, so a worker process registers the same tasks as the
        application.

        Returns:
            A sorted tuple of registered task names reported by ``litestar_queues``.
        """
        return discover_queue_tasks(
            self.domain_packages,
            self.task_modules,
            force_reload=self.force_reload_tasks,
            include_features=self.include_features,
            exclude_features=self.exclude_features,
            feature_filter=self.feature_filter,
        )
