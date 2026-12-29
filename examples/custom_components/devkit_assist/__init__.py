"""One catalog for Home Assistant and ha-mcp."""

import os
from pathlib import Path

from ._vendor.ha_devkit import ToolAPI

DOMAIN = "devkit_assist"
NAME = "DevKit Energy Lab"

api = ToolAPI(
    NAME,
    prompt="Use a flat rate in cents per kWh. Ask for missing inputs. Exclude fees and tax.",
    requires_admin=False,
)
async_setup, async_setup_entry, async_unload_entry = api.integration(
    DOMAIN, Path(__file__).parent / "logic", development=os.getenv("DEVKIT_DEMO_DEV") == "1"
)
