"""Dilute tests."""

from typing import TypeVar

T = TypeVar("T")


def present(value: T | None) -> T:
    """Require a calculated result before comparing its amount or weights."""
    if value is None:
        raise AssertionError("Expected a calculated result, got None")
    return value
