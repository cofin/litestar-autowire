"""Shared internal helpers for Litestar Autowire."""

from collections.abc import Iterable

__all__ = (
    "is_requested_module_missing",
    "normalize_optional_str_tuple",
    "normalize_str_tuple",
    "validate_feature_filter",
)


def is_requested_module_missing(module_path: str, exc: ModuleNotFoundError) -> bool:
    """Return whether ``exc`` indicates ``module_path`` itself is absent."""
    missing_name = exc.name
    if not missing_name:
        return False
    return module_path == missing_name or module_path.startswith(f"{missing_name}.")


def normalize_str_tuple(value: Iterable[str] | str) -> tuple[str, ...]:
    """Normalize a string or iterable of strings into a deduplicated tuple."""
    if isinstance(value, str):
        return (value,)
    return tuple(dict.fromkeys(value))


def normalize_optional_str_tuple(value: Iterable[str] | str | None) -> tuple[str, ...] | None:
    """Normalize an optional string or iterable of strings into a deduplicated tuple."""
    if value is None:
        return None
    return normalize_str_tuple(value)


def validate_feature_filter(feature_filter: object) -> None:
    """Validate that ``feature_filter`` is ``None`` or callable."""
    if feature_filter is not None and not callable(feature_filter):
        msg = "feature_filter must be a callable accepting a feature name and returning a bool."
        raise TypeError(msg)
