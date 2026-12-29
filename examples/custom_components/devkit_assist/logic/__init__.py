"""Reloadable implementations of both tools."""

from .energy import estimate


async def async_setup(scope):
    """This example needs no persistent resources."""


async def async_estimate(scope, **inputs):
    return estimate(**inputs)


async def async_compare(scope, *, watts, replacement_watts, **inputs):
    difference = estimate(watts=watts - replacement_watts, **inputs)
    return {
        "saved_kwh": difference["kwh"],
        "saved_cents": difference["cost_cents"],
    }
