"""Permanent Home Assistant adapter for the DevKit demo."""

import os
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.helpers.http import HomeAssistantView

from ._vendor.ha_devkit import DevKit, ReloadError

DOMAIN = "devkit_demo"


class DemoView(HomeAssistantView):
    """One authenticated, read-only view for the lifetime of this process."""

    url = "/api/devkit_demo/{entry_id}"
    name = "api:devkit_demo"

    def __init__(self, kit):
        self.kit = kit

    async def get(self, request, entry_id):
        if not request["hass_user"].is_admin:
            return self.json_message("Administrator required", 403)
        try:
            return self.json(await self.kit.async_call(entry_id, "async_describe"))
        except ReloadError:
            return self.json_message("Entry unavailable", 503)


async def async_setup(hass, config):
    kit = DevKit(hass, DOMAIN, Path(__file__).parent / "logic", platforms=[Platform.SENSOR])
    hass.data[DOMAIN] = kit
    if os.environ.get("DEVKIT_DEMO_DEV") == "1":
        kit.async_register_services()
        hass.http.register_view(DemoView(kit))
    return True


async def async_setup_entry(hass, entry):
    await hass.data[DOMAIN].async_setup_entry(entry)
    return True


async def async_unload_entry(hass, entry):
    await hass.data[DOMAIN].async_unload_entry(entry)
    return True
