"""Build and verify release archives across supported Python versions."""

import argparse
import os
import subprocess
import tarfile
import tempfile
from email.parser import BytesParser
from email.policy import compat32
from pathlib import Path
from zipfile import ZipFile

__all__ = ("dependency_name", "inspect_sdist", "inspect_wheel", "main", "smoke_wheel")

ROOT = Path(__file__).parents[1]
EXPECTED_VERSION = "0.3.0"
SUPPORTED_PYTHONS = ("3.10", "3.11", "3.12", "3.13", "3.14")
BASE_DEPENDENCIES = frozenset({"litestar"})
EXTRA_DEPENDENCIES = frozenset({"dishka", "litestar-queues"})
REQUIRED_SDIST_SUFFIXES = (
    "/LICENSE",
    "/README.md",
    "/pyproject.toml",
    "/litestar_autowire/__init__.py",
    "/litestar_autowire/py.typed",
)
FORBIDDEN_SDIST_SEGMENTS = (
    "/.agents/",
    "/.env.mk",
    "/.github/",
    "/.npmrc",
    "/AGENTS.md",
    "/CLAUDE.md",
    "/GEMINI.md",
    "/tools/",
    "/uv.toml",
)

BASE_SMOKE_SCRIPT = r"""
import importlib
import os
import sys
import tempfile
from importlib.metadata import distributions, version
from importlib.resources import files
from pathlib import Path
from pkgutil import walk_packages

from litestar import Litestar
from litestar.testing import TestClient

import litestar_autowire
from litestar_autowire import AutowireConfig, AutowirePlugin, clear_autowire_cache

for module in walk_packages(litestar_autowire.__path__, "litestar_autowire."):
    if not any(part.startswith("_") for part in module.name.split(".")):
        importlib.import_module(module.name)

installed = {dist.metadata["Name"].lower().replace("_", "-") for dist in distributions()}
assert "dishka" not in installed
assert "litestar-queues" not in installed
assert "dishka" not in sys.modules
assert "litestar_queues" not in sys.modules
assert "pytest" not in sys.modules
assert litestar_autowire.__project__ == "litestar-autowire"
assert litestar_autowire.__version__ == os.environ["EXPECTED_PACKAGE_VERSION"]
expected_litestar = os.environ.get("EXPECTED_LITESTAR_VERSION")
if expected_litestar:
    assert version("litestar") == expected_litestar
assert files("litestar_autowire").joinpath("py.typed").is_file()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "smoke_pkg" / "domains" / "accounts").mkdir(parents=True)
    (root / "smoke_pkg" / "domains" / "legacy").mkdir(parents=True)
    (root / "smoke_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "smoke_pkg" / "domains" / "__init__.py").write_text("", encoding="utf-8")
    (root / "smoke_pkg" / "domains" / "accounts" / "__init__.py").write_text("", encoding="utf-8")
    (root / "smoke_pkg" / "domains" / "legacy" / "__init__.py").write_text(
        "raise RuntimeError('excluded feature must not be imported')\n",
        encoding="utf-8",
    )
    (root / "smoke_pkg" / "domains" / "accounts" / "controllers.py").write_text(
        "from litestar import Controller, get\n"
        "class AccountsController(Controller):\n"
        "    path = '/accounts'\n"
        "    @get('/', sync_to_thread=False)\n"
        "    def index(self) -> dict[str, str]:\n"
        "        return {'ok': 'yes'}\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(root))
    clear_autowire_cache()
    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("smoke_pkg.domains",),
                    exclude_features=("legacy",),
                )
            )
        ]
    )
    with TestClient(app=app) as client:
        response = client.get("/accounts/")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": "yes"}
    assert "smoke_pkg.domains.legacy" not in sys.modules
"""

EXTRAS_SMOKE_SCRIPT = r"""
import sys
import tempfile
from pathlib import Path

from dishka.integrations.litestar import DishkaRouter
from litestar import Litestar
from litestar_queues import get_task_registry

from litestar_autowire import AutowireConfig, AutowirePlugin, clear_autowire_cache

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "extras_pkg" / "domains" / "accounts").mkdir(parents=True)
    (root / "extras_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "extras_pkg" / "domains" / "__init__.py").write_text("", encoding="utf-8")
    (root / "extras_pkg" / "domains" / "accounts" / "__init__.py").write_text("", encoding="utf-8")
    (root / "extras_pkg" / "domains" / "accounts" / "controllers.py").write_text(
        "from litestar import Controller, get\n"
        "class AccountsController(Controller):\n"
        "    path = '/accounts'\n"
        "    @get('/')\n"
        "    async def index(self) -> dict[str, str]:\n"
        "        return {'ok': 'yes'}\n",
        encoding="utf-8",
    )
    (root / "extras_pkg" / "domains" / "accounts" / "jobs.py").write_text(
        "from litestar_queues import task\n"
        "@task('accounts.smoke')\n"
        "async def smoke_task() -> None:\n"
        "    return None\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(root))
    clear_autowire_cache()
    app = Litestar(
        plugins=[
            AutowirePlugin(
                AutowireConfig(
                    domain_packages=("extras_pkg.domains",),
                    integrations=["dishka", "queues"],
                )
            )
        ]
    )
    assert app is not None
    assert DishkaRouter is not None
    assert "accounts.smoke" in get_task_registry()
"""


def _require(*, condition: bool, detail: object) -> None:
    if not condition:
        raise RuntimeError(str(detail))


def _run(*command: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, cwd=cwd, env=env, check=True, text=True, capture_output=True)
    except subprocess.CalledProcessError as error:
        message = f"Command failed: {' '.join(command)}\n{error.stdout}\n{error.stderr}"
        raise RuntimeError(message) from error


def dependency_name(requirement: str) -> str:
    """Extract a normalized distribution name from one ``Requires-Dist`` header."""
    head = requirement.split(";", 1)[0].strip()
    name = head.split("[", 1)[0].split(" ", 1)[0]
    for operator in ("<", ">", "=", "!", "~"):
        name = name.split(operator, 1)[0]
    return name.lower().replace("_", "-")


def inspect_wheel(wheel: Path) -> None:
    """Validate built wheel contents and package dependency markers."""
    with ZipFile(wheel) as archive:
        names = tuple(archive.namelist())
        metadata_path = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser(policy=compat32).parsebytes(archive.read(metadata_path))

    _require(condition="litestar_autowire/py.typed" in names, detail="wheel is missing litestar_autowire/py.typed")
    forbidden_assets = tuple(
        name
        for name in names
        if name.startswith(("tests/", ".agents/", "tools/")) or "/tests/" in name or name.endswith("AGENTS.md")
    )
    _require(condition=not forbidden_assets, detail=f"Forbidden assets in wheel: {forbidden_assets}")
    _require(condition=metadata["Name"] == "litestar-autowire", detail=metadata["Name"])
    _require(condition=metadata["Version"] == EXPECTED_VERSION, detail=metadata["Version"])

    requirements = tuple(metadata.get_all("Requires-Dist", []))
    base_deps = frozenset(dependency_name(req) for req in requirements if "; extra ==" not in req)
    extra_deps = frozenset(dependency_name(req) for req in requirements if "; extra ==" in req)
    _require(condition=base_deps == BASE_DEPENDENCIES, detail=f"Unexpected base dependencies: {requirements}")
    _require(condition=extra_deps == EXTRA_DEPENDENCIES, detail=f"Unexpected extra dependencies: {requirements}")


def inspect_sdist(source_archive: Path, workspace: Path) -> None:
    """Validate source archive contents and verify it builds into a wheel."""
    with tarfile.open(source_archive, mode="r:gz") as archive:
        names = tuple(archive.getnames())

    for required_suffix in REQUIRED_SDIST_SUFFIXES:
        _require(
            condition=any(f"/{name}".endswith(required_suffix) for name in names),
            detail=f"Missing required file in sdist: {required_suffix}",
        )

    leaked = tuple(
        name
        for name in names
        if any(
            segment in f"/{name}" or f"/{name}".endswith(segment.rstrip("/")) for segment in FORBIDDEN_SDIST_SEGMENTS
        )
    )
    _require(condition=not leaked, detail=f"Forbidden files in sdist: {leaked}")

    sdist_unpack = workspace / "sdist-unpack"
    sdist_unpack.mkdir()
    with tarfile.open(source_archive, mode="r:gz") as archive:
        archive.extractall(sdist_unpack, filter="data")
    extracted_roots = tuple(path for path in sdist_unpack.iterdir() if path.is_dir())
    _require(condition=len(extracted_roots) == 1, detail=extracted_roots)
    rebuilt_dir = workspace / "sdist-rebuilt"
    _run("uv", "build", "--wheel", "--out-dir", str(rebuilt_dir), cwd=extracted_roots[0])
    rebuilt_wheels = tuple(rebuilt_dir.glob("litestar_autowire-*.whl"))
    _require(condition=len(rebuilt_wheels) == 1, detail=rebuilt_wheels)
    inspect_wheel(rebuilt_wheels[0])


def smoke_wheel(
    wheel: Path, python_version: str, workspace: Path, clean_environment: dict[str, str], *, lower_bound: bool = False
) -> None:
    """Install and exercise one wheel in isolated base and extras environments."""
    suffix = "-lower-bound" if lower_bound else ""
    environment = workspace / f"python-{python_version}{suffix}"
    _run("uv", "venv", "--python", python_version, str(environment))
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    install_args = [str(wheel), "httpx"]
    smoke_env = dict(clean_environment)
    smoke_env["EXPECTED_PACKAGE_VERSION"] = EXPECTED_VERSION
    if lower_bound:
        install_args.append("litestar==2.23.0")
        smoke_env["EXPECTED_LITESTAR_VERSION"] = "2.23.0"
    _run("uv", "pip", "install", "--python", str(python), *install_args)
    _run(str(python), "-I", "-c", BASE_SMOKE_SCRIPT, cwd=workspace, env=smoke_env)
    if not lower_bound:
        _run("uv", "pip", "install", "--python", str(python), f"{wheel}[dishka,queues]")
        _run(str(python), "-I", "-c", EXTRAS_SMOKE_SCRIPT, cwd=workspace, env=smoke_env)


def _verify_release_tag() -> None:
    event_name = os.environ.get("RELEASE_EVENT_NAME")
    ref_name = os.environ.get("RELEASE_REF_NAME")
    if event_name == "release":
        expected_tag = f"v{EXPECTED_VERSION}"
        _require(
            condition=ref_name == expected_tag,
            detail=f"Release tag {ref_name!r} does not match expected version tag {expected_tag!r}",
        )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify built litestar-autowire release archives.")
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=None,
        help="Verify existing wheel and sdist artifacts in this directory instead of building fresh ones.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Build or load distributions and execute the isolated release verification matrix."""
    args = _parse_args(argv)
    _verify_release_tag()

    requested_pythons = tuple(
        version.strip() for version in os.environ.get("RELEASE_PYTHONS", ",".join(SUPPORTED_PYTHONS)).split(",")
    )
    if not requested_pythons or not set(requested_pythons).issubset(SUPPORTED_PYTHONS):
        message = f"RELEASE_PYTHONS must select from {', '.join(SUPPORTED_PYTHONS)}"
        raise ValueError(message)

    with tempfile.TemporaryDirectory(prefix="litestar-autowire-release-") as temporary:
        workspace = Path(temporary)
        distributions = args.dist_dir.resolve() if args.dist_dir is not None else workspace / "dist"
        if args.dist_dir is None:
            _run("uv", "build", "--wheel", "--sdist", "--out-dir", str(distributions))
        wheels = tuple(distributions.glob("litestar_autowire-*.whl"))
        source_archives = tuple(distributions.glob("litestar_autowire-*.tar.gz"))
        _require(condition=len(wheels) == 1, detail=wheels)
        _require(condition=len(source_archives) == 1, detail=source_archives)
        inspect_wheel(wheels[0])
        inspect_sdist(source_archives[0], workspace)
        clean_environment = dict(os.environ)
        clean_environment.pop("PYTHONPATH", None)
        for python_version in requested_pythons:
            smoke_wheel(wheels[0], python_version, workspace, clean_environment)
        smoke_wheel(wheels[0], "3.10", workspace, clean_environment, lower_bound=True)


if __name__ == "__main__":
    main()
