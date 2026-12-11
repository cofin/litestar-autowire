"""Verify optional-dependency and test-kit import boundaries for litestar-autowire."""

import subprocess
import sys
import tempfile
from pathlib import Path

__all__ = ("eager_import_failure", "main", "self_test")

BOUNDARY_SCRIPT = """
import importlib
import sys
from pkgutil import walk_packages

import litestar_autowire

for mod in walk_packages(litestar_autowire.__path__, "litestar_autowire."):
    importlib.import_module(mod.name)

forbidden = ("dishka", "litestar_queues", "pytest")
loaded = [name for name in forbidden if name in sys.modules]
assert not loaded, f"Unexpected eager imports: {loaded}"
"""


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
        (stub / "dishka").mkdir(parents=True)
        (stub / "dishka" / "__init__.py").write_text("", encoding="utf-8")
        (stub / "litestar_autowire").mkdir(parents=True)
        (stub / "litestar_autowire" / "__init__.py").write_text("import dishka\n", encoding="utf-8")
        prelude = f"import sys; sys.path.insert(0, {str(stub)!r}); "
        failure = eager_import_failure(prelude)
    if not failure:
        sys.stderr.write("Self-test failed: eager optional import was not caught.\n")
        return 1
    sys.stdout.write("Self-test passed: eager optional import caught.\n")
    return 0


def main(argv: list[str]) -> int:
    """Run import-boundary checks across the package."""
    if "--self-test" in argv[1:]:
        return self_test()

    failure = eager_import_failure()
    if failure:
        sys.stderr.write("Optional dependency import boundary violation:\n")
        sys.stderr.write(f"{failure}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
