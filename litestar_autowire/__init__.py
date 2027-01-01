"""Automatic route, listener, provider, and task discovery for Litestar applications."""

from litestar_autowire.__metadata__ import __project__, __version__
from litestar_autowire.config import AutowireConfig
from litestar_autowire.discovery import (
    FeatureFilter,
    discover_components,
    discover_controllers,
    discover_feature_packages,
    discover_listeners,
    discover_queue_tasks,
    find_controllers_in_module,
    find_listeners_in_module,
)
from litestar_autowire.exceptions import MissingDependencyError
from litestar_autowire.integrations import (
    AutowireContext,
    AutowireIntegration,
    AutowireLoader,
    HandlerWrapper,
    QueuesIntegration,
)
from litestar_autowire.plugin import AutowirePlugin
from litestar_autowire.providers import (
    build_di_registry,
    discover_providers,
    factory,
    find_providers_in_module,
    service,
)

__all__ = (
    "AutowireConfig",
    "AutowireContext",
    "AutowireIntegration",
    "AutowireLoader",
    "AutowirePlugin",
    "FeatureFilter",
    "HandlerWrapper",
    "MissingDependencyError",
    "QueuesIntegration",
    "__project__",
    "__version__",
    "build_di_registry",
    "discover_components",
    "discover_controllers",
    "discover_feature_packages",
    "discover_listeners",
    "discover_providers",
    "discover_queue_tasks",
    "factory",
    "find_controllers_in_module",
    "find_listeners_in_module",
    "find_providers_in_module",
    "service",
)
