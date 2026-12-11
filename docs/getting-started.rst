===============
Getting Started
===============

Installation
============

.. code-block:: bash

    pip install litestar-autowire

Install optional integrations only when the app uses them:

.. code-block:: bash

    pip install "litestar-autowire[dishka]"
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
          jobs.py
        billing/
          controllers.py

Each domain package owns its HTTP routes, event listeners, and background task
modules.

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
    * - Queue tasks
      - ``jobs``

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

The same filter applies to controller discovery, listener discovery, the
``"queues"`` integration, and custom ``AutowireLoader`` integrations. An
``include_features`` name that matches no feature package logs a warning listing
the available names.

Optional Integrations
=====================

Built-in integrations use string aliases:

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=["dishka", "queues"],
    )

``dishka`` wraps discovered controllers in Dishka's Litestar router. Configure
Dishka separately with ``setup_dishka(...)``.

``queues`` imports task modules with ``litestar_queues.discover_tasks``.
Litestar Queues still owns queue configuration, execution, workers, schedules,
and task results.

Unknown string aliases raise ``ValueError``.

Integration Detection
---------------------

Listing built-in integrations is optional. Autowire enables one when the
application already uses it:

.. list-table::
    :header-rows: 1

    * - Integration
      - Enabled when
    * - ``dishka``
      - A discovered controller handler declares a ``FromDishka[...]``
        parameter and no ``router_class`` is set. Dishka being installed is not
        enough, and handlers already wrapped with Dishka's ``inject`` decorator
        are left alone.
    * - ``queues``
      - ``QueuePlugin`` from ``litestar_queues`` is registered on the
        application and every configured domain package resolves.

Detected integrations behave exactly like listed ones and are named in the
startup log. Listed integrations and an explicit ``router_class`` always take
precedence. Set ``detect_integrations=False`` to enable integrations only by
listing them.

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
for custom loaders. Calling ``litestar_queues.discover_tasks`` directly walks
the whole package and does not apply feature filters.

Autowire Loader
===============

Use ``AutowireLoader`` when another registry needs each discovered domain module
loaded:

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

Custom integration names cannot reuse built-in names such as ``dishka`` or
``queues``.

Discovery Logs
==============

By default, Autowire defers discovery logs to the Litestar startup lifespan.
The summary includes controller, domain, listener, and task counts. Debug
logging includes the controller inventory grouped by domain. Set
``log_discovered=False`` to disable these logs.
