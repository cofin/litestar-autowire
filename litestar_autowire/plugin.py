"""Litestar plugin for domain package-based component discovery."""

import logging
from typing import TYPE_CHECKING, Any

from litestar import Router
from litestar.plugins import InitPlugin

from litestar_autowire.config import AutowireConfig
from litestar_autowire.discovery import (
    FeatureFilter,
    discover_controllers,
    discover_feature_packages,
    discover_listeners,
)
from litestar_autowire.integrations import AutowireContext, detect_integrations

if TYPE_CHECKING:
    from litestar import Controller
    from litestar.config.app import AppConfig
    from litestar.events import EventListener

__all__ = ("AutowirePlugin",)

logger = logging.getLogger(__name__)


class AutowirePlugin(InitPlugin):
    """Discover and register Litestar components from configured domain packages."""

    __slots__ = ("config",)

    def __init__(self, config: AutowireConfig | None = None) -> None:
        """Initialize the plugin.

        Args:
            config: Discovery configuration. The default config performs no
                discovery until domain packages are provided.
        """
        self.config = config or AutowireConfig()

    def on_app_init(self, app_config: "AppConfig") -> "AppConfig":
        """Discover configured components and add them to the app config."""
        feature_filter = _memoize_feature_filter(self.config.feature_filter)
        feature_packages: tuple[str, ...] = ()
        if self.config.domain_packages:
            feature_packages = discover_feature_packages(
                self.config.domain_packages,
                include_features=self.config.include_features,
                exclude_features=self.config.exclude_features,
                feature_filter=feature_filter,
            )
            self._warn_unmatched_include_features()

        controllers: list[type[Controller]] = []
        if self.config.domain_packages and self.config.discover_controllers:
            controllers = discover_controllers(
                self.config.domain_packages,
                self.config.controller_modules,
                include_features=self.config.include_features,
                exclude_features=self.config.exclude_features,
                feature_filter=feature_filter,
            )

        listeners: list[EventListener] = []
        if self.config.domain_packages and self.config.discover_listeners:
            listeners = discover_listeners(
                self.config.domain_packages,
                self.config.listener_modules,
                include_features=self.config.include_features,
                exclude_features=self.config.exclude_features,
                feature_filter=feature_filter,
            )

        context = AutowireContext(
            app_config=app_config,
            config=self.config,
            feature_packages=feature_packages,
            controllers=controllers,
            listeners=listeners,
            router_class=self.config.router_class,
        )
        for integration in self.config.integrations:
            integration.on_autowire(context)
        detected = detect_integrations(context) if self.config.detect_integrations else ()
        for integration in detected:
            integration.on_autowire(context)

        if context.controllers or (self.config.domain_packages and self.config.discover_controllers):
            self._register_controllers(context.app_config, context.controllers, context.router_class)
        if context.listeners:
            context.app_config.listeners.extend(context.listeners)

        if self.config.log_discovered:
            self._defer_discovery_log(context, tuple(integration.name for integration in detected))
        return context.app_config

    def _warn_unmatched_include_features(self) -> None:
        """Warn about ``include_features`` entries that match no feature package."""
        include_features = self.config.include_features
        if not include_features:
            return
        known: set[str] = set()
        for package_name in self.config.domain_packages:
            for candidate in discover_feature_packages(package_name):
                known.add(candidate)
                known.add(candidate.removeprefix(f"{package_name}."))
        unmatched = [name for name in include_features if name not in known]
        if known and unmatched:
            logger.warning(
                "Autowire include_features matched no feature package: %s (available: %s)",
                ", ".join(unmatched),
                ", ".join(sorted(name for name in known if "." not in name)) or "none",
            )

    def _defer_discovery_log(self, context: AutowireContext, detected_integrations: tuple[str, ...]) -> None:
        controller_count = len(context.controllers)
        controller_inventory = self._controller_inventory_by_domain(context.controllers)
        listener_count = len(context.listeners)
        task_count = context.task_count
        startup_hooks = list(context.app_config.on_startup or [])

        def log_autowire_discovery() -> None:
            self._log_discovery_summary(controller_count, controller_inventory, listener_count, task_count)
            if detected_integrations:
                logger.info("Autowire detected integrations: %s", ", ".join(detected_integrations))

        startup_hooks.append(log_autowire_discovery)
        context.app_config.on_startup = startup_hooks

    def _log_discovery_summary(
        self, controller_count: int, controller_inventory: dict[str, list[str]], listener_count: int, task_count: int
    ) -> None:
        logger.info(
            "Autowire discovery complete: controllers=%d domains=%d listeners=%d tasks=%d",
            controller_count,
            len(controller_inventory),
            listener_count,
            task_count,
        )
        if controller_inventory:
            logger.debug("Autowire controller inventory by domain: %s", controller_inventory)

    def _register_controllers(
        self, app_config: "AppConfig", controllers: "list[type[Controller]]", router_class: "type[Any] | None"
    ) -> None:
        if not controllers:
            logger.warning(
                "Autowire discovered no controllers in domain packages: %s", ", ".join(self.config.domain_packages)
            )
            return

        effective_router_class = router_class
        if effective_router_class is None and (
            self.config.before_request is not None or self.config.after_response is not None
        ):
            effective_router_class = Router

        if effective_router_class is None:
            app_config.route_handlers.extend(controllers)
            return

        app_config.route_handlers.append(
            effective_router_class(
                path="/",
                route_handlers=controllers,
                before_request=self.config.before_request,
                after_response=self.config.after_response,
            )
        )

    def _controller_inventory_by_domain(self, controllers: "list[type[Controller]]") -> dict[str, list[str]]:
        inventory: dict[str, list[str]] = {}
        for controller in controllers:
            module_name = getattr(controller, "__module__", "")
            domain = self._domain_name_for_module(module_name)
            inventory.setdefault(domain, []).append(controller.__name__)
        return {domain: sorted(names) for domain, names in sorted(inventory.items())}

    def _domain_name_for_module(self, module_name: str) -> str:
        for package_name in sorted(self.config.domain_packages, key=len, reverse=True):
            if module_name == package_name:
                return package_name.rsplit(".", maxsplit=1)[-1]

            prefix = f"{package_name}."
            if not module_name.startswith(prefix):
                continue

            remainder = module_name[len(prefix) :]
            first_part = remainder.split(".", maxsplit=1)[0]
            if first_part in self.config.controller_modules:
                return package_name.rsplit(".", maxsplit=1)[-1]
            return first_part
        return "unknown"


def _memoize_feature_filter(feature_filter: FeatureFilter | None) -> FeatureFilter | None:
    if feature_filter is None:
        return None
    decisions: dict[str, bool] = {}

    def cached_filter(feature_name: str) -> bool:
        if feature_name not in decisions:
            decisions[feature_name] = bool(feature_filter(feature_name))
        return decisions[feature_name]

    return cached_filter
