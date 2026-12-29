"""Permanent bridge for the sensor platform."""

from . import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    await hass.data[DOMAIN].async_setup_platform(entry, "sensor", async_add_entities)
