# Litestar Autowire

Domain package discovery for Litestar applications.

`litestar-autowire` lets a Litestar app treat each feature or bounded context as
a small Python package. Group the domain's controllers, listeners, providers,
and jobs together, then wire the domain root into the app once.

Use it when your app has a `domains/` package and each domain owns its Litestar
surface:

```text
my_app/
  domains/
    accounts/
      controllers.py
      events.py
      providers.py
      jobs.py
    billing/
      controllers.py
```

## Installation

Requires Python 3.10+ and `litestar>=2.25.0` (supports Litestar 2 and Litestar 3).

```bash
pip install litestar-autowire
```

Optional Litestar Queues integration:

```bash
pip install "litestar-autowire[queues]"
```

## Quick Start

Define normal Litestar controllers inside a domain package:

```python
# my_app/domains/accounts/controllers.py
from litestar import Controller, get


class AccountController(Controller):
    path = "/accounts"

    @get("/", sync_to_thread=False)
    def list_accounts(self) -> dict[str, str]:
        return {"status": "ok"}
```

Register the domain root once:

```python
from litestar import Litestar
from litestar_autowire import AutowireConfig, AutowirePlugin

app = Litestar(
    plugins=[
        AutowirePlugin(
            AutowireConfig(domain_packages=["my_app.domains"]),
        )
    ],
)
```

Autowire checks the configured domain package root and its direct child domain
packages for these module names:

- controllers: `controllers`, `routes`, `controller`, `route`
- listeners: `events`, `listeners`
- Litestar 3 DI providers (opt-in via `discover_providers=True`): `providers`
- queue tasks: `jobs`

By default, Autowire defers discovery logs to the Litestar startup lifecycle.
The summary includes the number of loaded controllers, domains, listeners, and
tasks (plus providers when enabled). Debug logs include the controller
inventory grouped by domain. Set `log_discovered=False` to disable these logs.

Discovery caches are scoped to each `AutowirePlugin` instance. Call
`plugin.clear_cache()` if you rebuild an app from the same plugin after adding
modules dynamically.

## Feature Filtering

Filter discovered child feature packages before import using `include_features`,
`exclude_features`, or a callable `feature_filter`:

```python
AutowireConfig(
    domain_packages=["my_app.domains"],
    include_features=("accounts", "billing"),
)
```

Or mount every feature package except specific ones (`exclude_features` takes
precedence when combined with `include_features`):

```python
AutowireConfig(
    domain_packages=["my_app.domains"],
    exclude_features=("legacy",),
)
```

Excluded packages are never imported. The same filter applies to controllers,
event listeners, providers, `"queues"` task discovery, `AutowireConfig.discover`,
and custom `AutowireLoader` integrations. An `include_features` name that
matches no feature package logs a warning listing the available names.

## Dependency Injection

### Native Litestar 3 DI discovery

On Litestar 3, enable `discover_providers=True` to collect `Provider` objects,
`@provide()` functions, and `@service` / `@factory` helpers from domain
`providers.py` modules:

```python
# my_app/domains/accounts/providers.py
from litestar_autowire import factory, service


@factory(scope="app")
def region() -> str:
    return "us-central"


@service(scope="request")
class AccountService:
    def __init__(self, region: str) -> None:
        self.region = region
```

```python
from litestar import Litestar
from litestar_autowire import AutowireConfig, AutowirePlugin

config = AutowireConfig(
    domain_packages=["my_app.domains"],
    discover_providers=True,
)
app = Litestar(plugins=[AutowirePlugin(config)])
```

`@service` returns the class unchanged so controllers and tests can import it
directly and annotate `TypeDependency[AccountService]`. Unmarked typed
parameters on `@service` and `@factory` are wired as `TypeDependency[...]`,
while existing `NamedDependency`, `TypeDependency`, and request parameter
markers are kept intact. Plain synchronous non-generator `@factory` functions
default to `sync_to_thread=False`.

User-supplied `Litestar(dependencies=...)` entries always take precedence over
discovered providers, and `"app"`-scoped providers automatically bind to the
outermost configured `dependency_scopes[0]` when customized. For worker or CLI
processes outside the app, call `config.build_di_registry()` to create a
standalone `DIRegistry`.

### External DI frameworks

Autowire does not couple its core API or extras to any third-party DI library.
Instead, it exposes generic seams that work on both Litestar 2 and Litestar 3:

- **Decorator-based DI** (such as Dishka): use `HandlerWrapper` to wrap
  discovered HTTP and WebSocket route handlers without mutating `Controller`
  classes, and `config.discover("providers", finder)` to collect domain
  providers.
- **Registry-based DI** (such as `svcs`): use `config.discover("providers", finder)`
  or `AutowireLoader` to collect per-domain registrars, initialize the registry
  in a Litestar `lifespan` context manager, and attach per-request containers
  in an `ASGIMiddleware` via `scope.setdefault("state", {})`.
- **Custom routers**: pass `router_class=...` when an external framework
  provides its own `litestar.Router` subclass.

Decorator-based example:

```python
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
```

Registry-based example:

```python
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
```

## Integrations

Built-in integrations use string aliases:

```python
AutowireConfig(
    domain_packages=["my_app.domains"],
    integrations=["queues"],
)
```

- `queues`: import task modules through `litestar_queues.discover_tasks`.
  Configure `QueuePlugin` separately in the Litestar app. If `litestar_queues`
  is not installed, Autowire raises `MissingDependencyError` (an `ImportError`
  subclass naming `litestar-autowire[queues]`).

Unknown string aliases raise `ValueError` so typos do not silently disable an
integration.

Listing `"queues"` is optional: Autowire detects `QueuePlugin` from
`litestar_queues` when it is registered on the application. Detected
integrations are named in the startup log, listed integrations always take
precedence, and `detect_integrations=False` turns detection off.

### Plugin order

`AutowirePlugin` works in any position in `plugins=[...]`. Plugins that read
route handlers while the application is being configured only see discovered
controllers when `AutowirePlugin` is listed before them, so listing it first is
a good default.

### Workers and commands

Processes that do not build the Litestar application can reuse the same
configuration object:

```python
from litestar_autowire import AutowireConfig

autowire = AutowireConfig(
    domain_packages=["my_app.domains"],
    exclude_features=("legacy",),
)

task_names = autowire.load_queue_tasks()
feature_packages = autowire.resolve_feature_packages()
```

`load_queue_tasks()` imports the same task modules as the `queues` integration,
`resolve_feature_packages()` returns the selected feature packages,
`discover(module_names, finder)` collects custom domain objects using the same
filters, and `build_di_registry()` constructs a standalone Litestar 3
`DIRegistry`.

Use `AutowireLoader` when another registry needs each discovered domain module
loaded during app initialization:

```python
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
```

The loader receives existing module paths such as
`my_app.domains.accounts.jobs`. Use the `pkg.module:func` form to make the
module import and callable lookup explicit. If the loader returns an integer,
Autowire adds it to the startup task count.

For custom behavior, pass an integration object:

```python
from litestar_autowire import AutowireConfig, AutowireContext


class InventoryIntegration:
    name = "inventory"

    def on_autowire(self, context: AutowireContext) -> None:
        context.app_config.state["autowire_domain_packages"] = context.config.domain_packages


config = AutowireConfig(
    domain_packages=["my_app.domains"],
    integrations=[InventoryIntegration()],
)
```

Custom integration names cannot reuse built-in names.

## Development

```bash
uv sync --all-extras --dev
make lint
make test
make docs
```
