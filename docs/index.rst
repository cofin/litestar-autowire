.. title:: Litestar Autowire

.. meta::
   :description: Domain package discovery for Litestar controllers, event listeners, DI providers, and queue tasks.
   :keywords: Litestar, plugin, autowire, domains, modular-monolith, controllers, event-listeners, dependency-injection, providers, discovery, litestar-queues

.. container:: title-with-logo

   .. raw:: html

      <h1 class="brand-text" aria-label="Litestar Autowire">Litestar Autowire</h1>

Litestar Autowire wires domain packages into a Litestar application. Put each
domain's controllers, listeners, providers, and queue tasks beside the domain
code, then register the domain root once.

Use it to keep app setup small while each domain owns its Litestar surface.

.. toctree::
    :hidden:
    :caption: Documentation

    getting-started
    contribution-guide
    changelog

.. grid:: 1 1 2 2
    :padding: 0
    :gutter: 2

    .. grid-item-card:: Get Started
        :link: getting-started
        :link-type: doc

        Install the plugin and wire a ``domains/`` package into Litestar.

    .. grid-item-card:: Changelog
        :link: changelog
        :link-type: doc

        Review what changed in each release.

Quick Example
=============

.. code-block:: text

    my_app/
      domains/
        accounts/
          controllers.py
          events.py
          providers.py
          jobs.py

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

Discovery Rules
===============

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

Integrations
============

Use ``"queues"`` for Litestar Queues task discovery (or leave detection on when
``QueuePlugin`` is registered):

.. code-block:: python

    AutowireConfig(
        domain_packages=["my_app.domains"],
        integrations=["queues"],
    )

External DI frameworks integrate through generic seams: ``HandlerWrapper`` for
wrapping discovered HTTP and WebSocket handlers without mutating controllers,
``router_class`` for custom ``Router`` subclasses, ``AutowireConfig.discover``
for collecting domain objects, and ``AutowireLoader`` for per-domain module
loaders such as ``"my_app.jobs:discover_jobs"``.

API
===

.. autoclass:: litestar_autowire.AutowireConfig
    :members:

.. autoclass:: litestar_autowire.AutowireContext
    :members:

.. autoclass:: litestar_autowire.AutowireIntegration
    :members:

.. autoclass:: litestar_autowire.AutowireLoader
    :members:

.. autoclass:: litestar_autowire.HandlerWrapper
    :members:

.. autoclass:: litestar_autowire.QueuesIntegration
    :members:

.. autoclass:: litestar_autowire.AutowirePlugin
    :members:

.. autoexception:: litestar_autowire.MissingDependencyError
    :members:

.. autodata:: litestar_autowire.FeatureFilter

.. autofunction:: litestar_autowire.discover_feature_packages

.. autofunction:: litestar_autowire.discover_components

.. autofunction:: litestar_autowire.discover_controllers

.. autofunction:: litestar_autowire.discover_listeners

.. autofunction:: litestar_autowire.discover_providers

.. autofunction:: litestar_autowire.discover_queue_tasks

.. autofunction:: litestar_autowire.build_di_registry

.. autofunction:: litestar_autowire.service

.. autofunction:: litestar_autowire.factory
