"""Add a named demo entry without external devices or credentials."""

import voluptuous as vol
from homeassistant import config_entries

from . import DOMAIN


class DemoFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is not None and (name := user_input["name"].strip()):
            await self.async_set_unique_id(name.casefold())
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=name, data={})
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("name"): str})
        )
