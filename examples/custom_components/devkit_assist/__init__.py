"""Publish one DevKit catalog to Home Assistant and its LLM API clients."""

import os
from pathlib import Path

from ._vendor.ha_devkit import DevKit, ToolAPI

DOMAIN = "devkit_assist"
NAME = "DevKit Energy Lab"


async def async_setup(hass, config):
    api = ToolAPI(
        NAME,
        prompt="Use a flat rate in cents per kWh. Ask for missing inputs. Exclude fees and tax.",
        requires_admin=False,
    )
    kit = DevKit(hass, DOMAIN, Path(__file__).parent / "logic", llm_api=api)
    hass.data[DOMAIN] = kit
    if os.environ.get("DEVKIT_DEMO_DEV") == "1":
        kit.async_register_services()
    return True


async def async_setup_entry(hass, entry):
    await hass.data[DOMAIN].async_setup_entry(entry)
    return True


async def async_unload_entry(hass, entry):
    await hass.data[DOMAIN].async_unload_entry(entry)
    return True
