"""Exceptions raised by Litestar Autowire."""

__all__ = ("MissingDependencyError",)


class MissingDependencyError(ImportError):
    """Raised when an optional integration extra is not installed."""

    def __init__(self, package: str, *, extra: str, feature: str) -> None:
        """Initialize the error with install instructions for the package extra."""
        self.package = package
        self.extra = extra
        msg = f"{feature} requires package {package!r}. Install it with `pip install 'litestar-autowire[{extra}]'`."
        super().__init__(msg)
