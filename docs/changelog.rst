=========
Changelog
=========

0.4.0
=====

Added
-----

- Adds ``HandlerWrapper`` for wrapping discovered HTTP and WebSocket route
  handlers across Litestar 2 and Litestar 3 without mutating ``Controller``
  classes or coupling to a specific DI framework.
- Adds ``discover_components()`` and ``AutowireConfig.discover()`` so external
  DI containers and custom registries can collect domain objects using the
  configured feature filters.
- Adds opt-in Litestar 3 DI provider discovery via
  ``AutowireConfig(discover_providers=True, provider_modules=("providers",))``,
  ``discover_providers()``, ``find_providers_in_module()``,
  ``build_di_registry()``, ``AutowireConfig.build_di_registry()``,
  ``@service``, and ``@factory``.
- Adds ``MissingDependencyError`` (an ``ImportError`` subclass naming the
  missing ``litestar-autowire[...]`` extra) and ``AutowirePlugin.clear_cache()``
  for instance-scoped discovery caches.
- Adds CI verification against ``litestar@main`` with deprecation warnings
  treated as errors and lazily isolated Litestar 2 compatibility helpers in
  ``litestar_autowire._v2``.

Changed
-------

- Raises the minimum Litestar requirement to ``litestar>=2.25.0`` and supports
  both Litestar 2 and Litestar 3.
- Moves discovery caches from module globals onto each ``AutowirePlugin``
  instance and gives standalone ``discover_*`` calls a fresh per-call cache.
- Narrows type annotations on ``AutowireConfig.router_class``,
  ``before_request``, and ``after_response`` and logs ``OSError`` from
  unreadable package directories at debug level.
- Replaces the ``2099-01-01T00:00:00Z`` ``uv`` exclude-newer sentinel with
  ``false`` and enforces no ``from __future__ import annotations`` through
  Ruff ``TID251`` (`#23 <https://github.com/cofin/litestar-autowire/pull/23>`_).
- Adopts PEP 639 license metadata and ``Framework :: Litestar`` classifiers in
  ``pyproject.toml``, simplifies ``README.md``, and updates pinned GitHub
  Actions (``codeql-action`` ``v4.39.6``, ``upload-pages-artifact`` ``v5.0.1``,
  and ``action-semantic-pull-request`` ``v6.1.5``)
  (`#23 <https://github.com/cofin/litestar-autowire/pull/23>`_,
  `#24 <https://github.com/cofin/litestar-autowire/pull/24>`_).

Removed
-------

- Removes ``DishkaIntegration``, the ``"dishka"`` integration alias, Dishka
  auto-detection, and the ``[dishka]`` optional extra in favor of the generic
  ``HandlerWrapper``, ``router_class``, ``AutowireConfig.discover()``, and
  ``AutowireLoader`` mechanisms.
- Removes module-level ``clear_autowire_cache()`` (use
  ``AutowirePlugin.clear_cache()``) and the legacy ``AutowireConfig(extensions=...)``
  keyword argument.

0.3.0
=====

Added
-----

- Adds ``include_features``, ``exclude_features``, and ``feature_filter`` on
  ``AutowireConfig`` and the public ``discover_*`` helpers so excluded feature
  packages are skipped before import across controller, listener, ``"queues"``,
  and ``AutowireLoader`` discovery.
- Exports ``FeatureFilter`` from ``litestar_autowire``.
- Adds ``AutowireConfig.detect_integrations`` (on by default). The ``"dishka"``
  integration is enabled when a discovered controller handler declares
  ``FromDishka[...]`` parameters, and ``"queues"`` when the ``litestar_queues``
  ``QueuePlugin`` is registered on the application. Listed integrations and an
  explicit ``router_class`` take precedence, and detected integrations are named
  in the startup log.
- Adds ``AutowireConfig.resolve_feature_packages()`` and
  ``AutowireConfig.load_queue_tasks()`` so worker and command-line processes can
  reuse the application's discovery configuration without building an app.
- Logs a warning when an ``include_features`` name matches no feature package.

Changed
-------

- Auto-wraps discovered controllers in ``litestar.Router`` when
  ``before_request`` or ``after_response`` is configured without an explicit
  ``router_class``.
- Computes startup discovery summary counts and domain inventory after all
  integrations run and only when ``log_discovered`` is enabled, without
  retaining ``AutowireContext`` or ``AppConfig`` in the startup hook.
- Walks nested regular and PEP 420 namespace subpackages below controller and
  listener modules in sorted order, including subpackage ``__init__.py``
  modules, and returns feature packages in sorted order.
- Registers controllers and listeners that integrations add to
  ``AutowireContext`` even when built-in controller or listener discovery is
  disabled.
- ``AutowirePlugin`` now subclasses ``litestar.plugins.InitPlugin``.
- Pins GitHub Actions workflows to commit SHAs, adds an isolated base-install
  CI check without optional extras, splits release build verification ahead of
  manual publish approval, and refreshes locked dependencies.

Fixed
-----

- Reports import errors raised inside nested controller and listener
  subpackages instead of skipping the subpackage.
- Skips event listener decorators that were never applied to a callable.
- Rejects boolean and non-integer values in ``AutowireContext.record_task_count``,
  whitespace-only integration/loader names, invalid ``AutowireLoader.loader``
  values, and relative dotted callable strings.
- Normalizes bare string arguments on ``discover_feature_packages``,
  ``discover_controllers``, ``discover_listeners``, and ``discover_queue_tasks``
  without splitting them into characters.
- Matches controller domain inventory using longest ``domain_packages`` prefix
  matching.

0.2.0
=====

- Renames ``AutowireConfig.extensions`` to ``integrations`` and replaces
  ``AutowireExtension`` with ``AutowireIntegration``.
- Adds ``AutowireContext`` and runs built-in and custom integrations through the
  same discovery pipeline.
- Adds ``AutowireLoader`` for loading per-domain modules with a callable or
  ``"pkg.module:func"`` string. Integer loader return values contribute to the
  startup task count.
- Converts Dishka and Litestar Queues support into first-party integration
  objects behind the ``"dishka"`` and ``"queues"`` aliases.
- Exposes ``discover_feature_packages()`` for users that need the same package
  traversal semantics as Autowire.
- Defers discovery summary logging to the Litestar startup lifespan.

0.1.0
=====

- Initial Litestar Autowire release with ``AutowirePlugin`` and
  ``AutowireConfig`` for wiring domain packages into a Litestar app.
- Discovers controllers, event listeners, and optional Litestar Queues task
  modules from configured domain package roots and direct child domain packages.
- Supports built-in Dishka and Litestar Queues integrations, custom extension
  hook objects, and domain-aware discovery logs.
