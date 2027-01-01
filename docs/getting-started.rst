===============
Getting Started
===============

Installation
============

Requires Python 3.10+ and ``litestar>=2.25.0`` (supports Litestar 2 and
Litestar 3).

.. code-block:: bash

    pip install litestar-autowire

Install optional Litestar Queues support only when the app uses it:

.. code-block:: bash

    pip install "litestar-autowire[queues]"

Domain Layout
=============

Autowire is for Litestar apps that group code by domain instead of by framework
layer:

.. code-block:: text

    my_app/
      domains/
        accounts/
          controllers.py
          events.py
          providers.py
          jobs.py
        billing/
          controllers.py

Each domain package owns its HTTP routes, event listeners, dependency providers,
and background task modules.

Wire Domains
============

.. code-block:: python

    # my_app/domains/accounts/controllers.py
    from litestar import Controller, get


    class AccountController(Controller):
        path = "/accounts"

        @get("/", sync_to_thread=False)
        def list_accounts(self) -> dict[str, str]:
            return {"status": "ok"}

Register the domain root once:

.. code-block:: python

    from litestar import Litestar
    from litestar_autowire import AutowireConfig, AutowirePlugin

    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(domain_packages=["my_app.domains"]),
            )
        ],
    )

Autowire checks the configured domain package root and its direct child domain
packages for:

.. list-table::
    :header-rows: 1

    * - Component
      - Module names
    * - Controllers
      - ``controllers``, ``routes``, ``controller``, ``route``
    * - Event listeners
      - ``events``, ``listeners``
    * - Litestar 3 DI providers (opt-in)
      - ``providers``
    * - Queue tasks
      - ``jobs``

Discovery caches are scoped to each ``AutowirePlugin`` instance. Call
``plugin.clear_cache()`` if you reuse a plugin instance after creating modules
dynamically.

Feature Filtering
=================

Use ``include_features``, ``exclude_features``, or ``feature_filter`` on
``AutowireConfig`` to mount only selected child feature packages:

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        include_features=("accounts", "billing"),
    )

Or mount every discovered feature package except specific ones
(``exclude_features`` takes precedence when combined with
``include_features``):

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        exclude_features=("legacy",),
    )

Filtering runs before import so excluded packages are never imported. For
dynamic flag-driven selection, pass ``feature_filter`` accepting a child
feature name and returning a boolean:

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        feature_filter=lambda name: name in enabled_features,
    )

The same filter applies to controller discovery, listener discovery, provider
discovery, the ``"queues"`` integration, ``AutowireConfig.discover``, and
custom ``AutowireLoader`` integrations. An ``include_features`` name that
matches no feature package logs a warning listing the available names.

Dependency Injection
====================

Native Litestar 3 DI Discovery
------------------------------

On Litestar 3, set ``discover_providers=True`` to collect ``Provider`` objects,
``@provide()`` functions, and ``@service`` / ``@factory`` helpers from domain
``providers.py`` modules:

.. code-block:: python

    # my_app/domains/accounts/providers.py
    from litestar_autowire import factory, service


    @factory(scope="app")
    def region() -> str:
        return "us-central"


    @service(scope="request")
    class AccountService:
        def __init__(self, region: str) -> None:
            self.region = region

.. code-block:: python

    from litestar import Litestar
    from litestar_autowire import AutowireConfig, AutowirePlugin

    config = AutowireConfig(
        domain_packages=["my_app.domains"],
        discover_providers=True,
    )
    app = Litestar(plugins=[AutowirePlugin(config)])

``@service`` returns the class unchanged so controllers and tests can import
it normally and annotate ``TypeDependency[AccountService]``. Unmarked typed
parameters on ``@service`` and ``@factory`` are wired as ``TypeDependency[...]``
while existing ``NamedDependency``, ``TypeDependency``, and request parameter
markers are preserved. Plain synchronous non-generator ``@factory`` functions
default to ``sync_to_thread=False``.

User-supplied ``Litestar(dependencies=...)`` entries take precedence over
discovered providers, and ``"app"``-scoped providers automatically bind to the
outermost configured ``dependency_scopes[0]`` when customized. Call
``config.build_di_registry()`` in workers or CLI commands to build a standalone
``DIRegistry``.

External DI Frameworks
----------------------

Autowire does not bundle framework-specific DI integrations or optional extras.
Any external DI library can plug into Autowire on both Litestar 2 and
Litestar 3 through three generic seams:

- ``HandlerWrapper`` wraps discovered HTTP and WebSocket route handlers on
  fresh router copies without mutating ``Controller`` classes.
- ``AutowireConfig.discover(module_names, finder)`` collects provider objects
  or registration callables from the same selected feature packages.
- ``AutowireLoader`` runs a per-domain module loader during app initialization,
  and ``router_class`` plugs in a custom ``litestar.Router`` subclass.

Decorator-based DI (such as Dishka):

.. code-block:: python

    from contextlib import asynccontextmanager
    from dishka import Provider, make_async_container
    from dishka.integrations.litestar import inject, inject_websocket, setup_dishka
    from litestar import Litestar
    from litestar_autowire import AutowireConfig, AutowirePlugin, HandlerWrapper

    config = AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=[HandlerWrapper(name="di", http=inject, websocket=inject_websocket)],
    )
    providers = config.discover(
        "providers",
        lambda mod: [v for k, v in vars(mod).items() if not k.startswith("_") and isinstance(v, Provider)],
    )
    container = make_async_container(*providers)


    @asynccontextmanager
    async def lifespan(_app: Litestar):
        try:
            yield
        finally:
            await container.close()


    app = Litestar(lifespan=[lifespan], plugins=[AutowirePlugin(config)])
    setup_dishka(container, app)

Registry-based DI (such as ``svcs``):

.. code-block:: python

    from contextlib import asynccontextmanager
    import svcs
    from litestar import Litestar
    from litestar.middleware import ASGIMiddleware
    from litestar_autowire import AutowireConfig, AutowirePlugin

    config = AutowireConfig(domain_packages=["my_app.domains"])
    registrars = config.discover(
        "providers",
        lambda mod: [fn] if callable(fn := getattr(mod, "register", None)) else [],
    )


    class SvcsMiddleware(ASGIMiddleware):
        async def handle(self, scope, receive, send, next_app):
            async with svcs.Container(scope["app"].state["svcs_registry"]) as container:
                scope.setdefault("state", {})["svcs_container"] = container
                await next_app(scope, receive, send)


    @asynccontextmanager
    async def svcs_lifespan(app: Litestar):
        async with svcs.Registry() as registry:
            for register in registrars:
                register(registry)
            app.state["svcs_registry"] = registry
            yield


    app = Litestar(
        lifespan=[svcs_lifespan],
        middleware=[SvcsMiddleware()],
        plugins=[AutowirePlugin(config)],
    )

Optional Integrations
=====================

Built-in integrations use string aliases:

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=["queues"],
    )

``queues`` imports task modules with ``litestar_queues.discover_tasks``.
Litestar Queues still owns queue configuration, execution, workers, schedules,
and task results. When ``litestar_queues`` is not installed, Autowire raises
``MissingDependencyError`` (an ``ImportError`` subclass naming
``litestar-autowire[queues]``).

Unknown string aliases raise ``ValueError``.

Integration Detection
---------------------

Listing ``"queues"`` is optional. Autowire enables it automatically when
``QueuePlugin`` from ``litestar_queues`` is registered on the application and
every configured domain package resolves.

Detected integrations behave like listed ones and are named in the startup log.
Listed integrations always take precedence. Set ``detect_integrations=False`` to
enable integrations only by listing them.

Plugin Order
============

``AutowirePlugin`` works in any position in ``plugins=[...]``. Plugins that read
route handlers while the application is being configured only see discovered
controllers when ``AutowirePlugin`` is listed before them, so listing it first
is a good default. Queue plugin detection does not depend on order.

Workers and Commands
====================

Worker and command-line processes that do not build the Litestar application
can reuse the same configuration object:

.. code-block:: python

    from litestar_autowire import AutowireConfig

    autowire = AutowireConfig(
        domain_packages=["my_app.domains"],
        exclude_features=("legacy",),
    )

    task_names = autowire.load_queue_tasks()
    feature_packages = autowire.resolve_feature_packages()

``load_queue_tasks()`` imports the same task modules as the ``queues``
integration, using the configured task modules, feature filters, and reload
setting. ``resolve_feature_packages()`` returns the selected feature packages
for custom loaders, ``discover(module_names, finder)`` collects custom domain
objects using the same filters, and ``build_di_registry()`` builds a standalone
Litestar 3 ``DIRegistry``.

Autowire Loader
===============

Use ``AutowireLoader`` when another registry needs each discovered domain module
loaded during app initialization:

.. code-block:: python

    from litestar_autowire import AutowireConfig, AutowireLoader

    config = AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=[
            AutowireLoader(
                name="inventory_jobs",
                modules="jobs",
                loader="my_app.jobs:discover_jobs",
            )
        ],
    )

The loader receives existing module paths such as
``my_app.domains.accounts.jobs``. Use the ``pkg.module:func`` form to make the
module import and callable lookup explicit. If the loader returns an integer,
Autowire adds it to the startup task count.

Custom Integrations
===================

Custom integration objects run after built-in discovery and can mutate the
shared Autowire context:

.. code-block:: python

    from litestar_autowire import AutowireConfig, AutowireContext


    class InventoryIntegration:
        name = "inventory"

        def on_autowire(self, context: AutowireContext) -> None:
            context.app_config.state["autowire_domain_packages"] = context.config.domain_packages


    config = AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=[InventoryIntegration()],
    )

Custom integration names cannot reuse built-in names such as ``queues``.

Discovery Logs
==============

By default, Autowire defers discovery logs to the Litestar startup lifecycle.
The summary includes controller, domain, listener, and task counts (plus
providers when enabled). Debug logging includes the controller inventory
grouped by domain. Set ``log_discovered=False`` to disable these logs.
