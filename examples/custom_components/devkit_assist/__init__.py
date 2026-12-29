"""A stable Home Assistant LLM API with replaceable, read-only calculators."""

import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

import probatio
from homeassistant.helpers import llm

from ._vendor.ha_devkit import DevKit, ReloadError

DOMAIN = "devkit_assist"
NAME = "DevKit Energy Lab"

_POWER = probatio.All(int, probatio.Range(min=0, max=100_000))
_INPUTS = {
    probatio.Required("watts"): _POWER,
    probatio.Required("minutes_per_day"): probatio.All(int, probatio.Range(min=0, max=1440)),
    probatio.Required("days"): probatio.All(int, probatio.Range(min=1, max=366)),
    probatio.Required("cents_per_kwh"): probatio.All(
        probatio.Any(int, float), probatio.Range(min=0, max=10_000)
    ),
}


class EnergyTool(llm.Tool):
    """Keep only the entry ID and a fixed handler name in the tool catalog."""

    integration = DOMAIN
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    handler: str

    def __init__(self, entry_id):
        self.entry_id = entry_id

    async def async_call(self, hass, tool_input, llm_context):
        try:
            args = self.parameters(tool_input.tool_args)
        except probatio.Invalid:
            return llm.ToolResult(data={"error": "Invalid calculator arguments"}, error=True)
        if any(isinstance(value, bool) or not isfinite(value) for value in args.values()):
            return llm.ToolResult(data={"error": "Expected finite numbers"}, error=True)

        try:
            data = await hass.data[DOMAIN].async_call(self.entry_id, self.handler, **args)
        except ReloadError:
            return llm.ToolResult(data={"error": "Calculator unavailable"}, error=True)
        return llm.ToolResult(data=data)


class Estimate(EnergyTool):
    name = "devkit_assist_estimate"
    title = "Estimate appliance energy"
    description = (
        "Estimate kWh and cost in cents for one appliance. Use whole watts, daily run "
        "minutes, days and the user's flat electricity rate in cents per kWh."
    )
    parameters = probatio.Schema(_INPUTS)
    handler = "async_estimate"


class Compare(EnergyTool):
    name = "devkit_assist_compare"
    title = "Compare appliances"
    description = (
        "Compare watts with replacement_watts for equal run times and a flat rate. "
        "Positive savings mean the replacement uses less energy."
    )
    parameters = probatio.Schema({**_INPUTS, probatio.Required("replacement_watts"): _POWER})
    handler = "async_compare"


@dataclass(slots=True, kw_only=True)
class EnergyAPI(llm.API):
    entry_id: str

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(
            api=self,
            api_prompt=(
                "Use these calculators for flat-rate estimates. Ask for missing inputs. "
                "Use the user's currency. Fixed fees and taxes are excluded."
            ),
            llm_context=llm_context,
            tools=[Estimate(self.entry_id), Compare(self.entry_id)],
        )


async def async_setup(hass, config):
    kit = DevKit(hass, DOMAIN, Path(__file__).parent / "logic")
    hass.data[DOMAIN] = kit
    if os.environ.get("DEVKIT_DEMO_DEV") == "1":
        kit.async_register_services()
    return True


async def async_setup_entry(hass, entry):
    api = EnergyAPI(hass=hass, id=DOMAIN, name=NAME, entry_id=entry.entry_id)
    entry.async_on_unload(llm.async_register_api(hass, api))
    await hass.data[DOMAIN].async_setup_entry(entry)
    return True


async def async_unload_entry(hass, entry):
    await hass.data[DOMAIN].async_unload_entry(entry)
    return True
