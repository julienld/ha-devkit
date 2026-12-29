"""Confirm the installation of one local calculator API."""

import probatio
from homeassistant.config_entries import ConfigFlow

from . import DOMAIN, NAME


class EnergyFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=probatio.Schema({}))
        return self.async_create_entry(title=NAME, data={})
