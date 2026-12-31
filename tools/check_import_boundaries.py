"""Verify optional-dependency and CLI import boundaries for litestar-autowire."""

import importlib
import subprocess
import sys
import tempfile
from importlib.metadata import distributions
from importlib.resources import files
from pathlib import Path
from pkgutil import walk_packages

__all__ = ("check_current_environment", "eager_import_failure", "main", "self_test")

FORBIDDEN_IMPORTS = ("click", "dishka", "litestar_queues", "pytest", "rich", "rich_click", "svcs", "uvicorn")
FORBIDDEN_INSTALLED_ALWAYS = ("dishka", "litestar-queues", "svcs")
FORBIDDEN_INSTALLED_V3 = ("click", "rich", "rich-click", "uvicorn")

BOUNDARY_SCRIPT = """
import importlib
import sys
from pkgutil import walk_packages

from litestar import Litestar
from litestar.handlers import BaseRouteHandler

import litestar_autowire
from litestar_autowire import AutowirePlugin

for mod in walk_packages(litestar_autowire.__path__, "litestar_autowire."):
    if not any(part.startswith("_") for part in mod.name.split(".")):
        importlib.import_module(mod.name)

Litestar(plugins=[AutowirePlugin()])

forbidden = ("click", "dishka", "litestar_queues", "pytest", "rich", "rich_click", "svcs", "uvicorn")
loaded = [name for name in forbidden if name in sys.modules]
if not hasattr(BaseRouteHandler, "ownership_layers") and "litestar_autowire._v2" in sys.modules:
    loaded.append("litestar_autowire._v2")
if loaded:
    raise SystemExit(f"Unexpected eager imports: {loaded}")
"""


def check_current_environment(*, check_installed: bool = False) -> str:
    """Verify the active interpreter imports and builds an app cleanly."""
    litestar_mod = importlib.import_module("litestar")
    handlers_mod = importlib.import_module("litestar.handlers")
    autowire_mod = importlib.import_module("litestar_autowire")

    for mod in walk_packages(autowire_mod.__path__, "litestar_autowire."):
        if not any(part.startswith("_") for part in mod.name.split(".")):
            importlib.import_module(mod.name)

    litestar_mod.Litestar(plugins=[autowire_mod.AutowirePlugin()])

    if not files("litestar_autowire").joinpath("py.typed").is_file():
        return "Package is missing litestar_autowire/py.typed"

    loaded = [name for name in FORBIDDEN_IMPORTS if name in sys.modules]
    if not hasattr(handlers_mod.BaseRouteHandler, "ownership_layers") and "litestar_autowire._v2" in sys.modules:
        loaded.append("litestar_autowire._v2")
    if loaded:
        return f"Unexpected eager imports: {loaded}"

    if check_installed:
        installed = {dist.metadata["Name"].lower().replace("_", "-") for dist in distributions()}
        forbidden_dists: list[str] = list(FORBIDDEN_INSTALLED_ALWAYS)
        if not hasattr(handlers_mod.BaseRouteHandler, "ownership_layers"):
            forbidden_dists.extend(FORBIDDEN_INSTALLED_V3)
        leaked = [name for name in forbidden_dists if name in installed]
        if leaked:
            return f"Unexpected installed packages in bare environment: {leaked}"

    return ""


def eager_import_failure(prelude: str = "") -> str:
    """Verify importing ``litestar_autowire`` does not eagerly load optional dependencies.

    Args:
        prelude: Optional statements executed before the boundary check.

    Returns:
        Error output from the isolated interpreter, or an empty string on success.
    """
    result = subprocess.run(
        [sys.executable, "-I", "-c", prelude + BOUNDARY_SCRIPT], check=False, capture_output=True, text=True
    )
    return "" if result.returncode == 0 else (result.stderr or "Import boundary check failed without output")


def self_test() -> int:
    """Confirm the boundary check catches an eager optional dependency import."""
    with tempfile.TemporaryDirectory(prefix="litestar-autowire-boundaries-") as temporary:
        stub = Path(temporary) / "stub"
        (stub / "click").mkdir(parents=True)
        (stub / "click" / "__init__.py").write_text("", encoding="utf-8")
        (stub / "litestar_autowire").mkdir(parents=True)
        (stub / "litestar_autowire" / "__init__.py").write_text("import click\n", encoding="utf-8")
        prelude = f"import sys; sys.path.insert(0, {str(stub)!r}); "
        failure = eager_import_failure(prelude)
    if not failure:
        sys.stderr.write("Self-test failed: eager optional import was not caught.\n")
        return 1
    sys.stdout.write("Self-test passed: eager optional import caught.\n")
    return 0


def main(argv: list[str]) -> int:
    """Run import-boundary checks across the package."""
    args = argv[1:]
    if "--self-test" in args:
        return self_test()

    failure = check_current_environment(check_installed=True) if "--installed" in args else eager_import_failure()

    if failure:
        sys.stderr.write("Optional dependency import boundary violation:\n")
        sys.stderr.write(f"{failure}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
