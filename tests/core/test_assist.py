"""Exercise the real Home Assistant LLM API without contacting a model."""

import asyncio
import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from homeassistant import bootstrap, runner
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.const import __version__
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

DOMAIN = "devkit_assist"
ESTIMATE = "devkit_assist_estimate"
COMPARE = "devkit_assist_compare"
INPUTS = {"watts": 250, "minutes_per_day": 30, "days": 1, "cents_per_kwh": 12}
CONFIG = """homeassistant:
  name: Lab
  time_zone: UTC
  latitude: 0
  longitude: 0
  elevation: 0
  unit_system: metric
http:
  server_host: 127.0.0.1
api:
config:
conversation:
"""


async def call(api, name, **inputs):
    return await api.async_call_tool(llm.ToolInput(tool_name=name, tool_args=inputs))


class AssistLab(unittest.TestCase):
    def test_assist(self):
        self.assertIsNone(importlib.util.find_spec("ha_devkit"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_text(CONFIG)
            component = root / "custom_components" / DOMAIN
            shutil.copytree(Path("/tmp/examples") / DOMAIN, component)
            with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
                loop.run(asyncio.wait_for(self.run_lab(root, component), timeout=120))

    async def run_lab(self, root, component):
        h = await bootstrap.async_setup_hass(
            runner.RuntimeConfig(config_dir=str(root), skip_pip=True, log_no_color=True)
        )
        self.assertIsNotNone(h)
        self.assertFalse(h.config.recovery_mode)
        await h.async_start()
        try:
            result = await h.config_entries.flow.async_init(
                DOMAIN, context={"source": "user"}, data={}
            )
            self.assertEqual(result["type"], "create_entry")
            entry = result["result"]
            self.assertEqual(entry.state.value, "loaded")
            await self.exercise(h, entry, component)
        finally:
            await h.async_stop(force=True)

    async def exercise(self, h, entry, component):
        pid = os.getpid()
        owner = await h.auth.async_create_user("Lab owner", group_ids=[GROUP_ID_ADMIN])
        # No administrator context is passed to the calculators.
        context = llm.LLMContext(
            platform="test",
            context=None,
            language="en",
            assistant="conversation",
            device_id=None,
        )

        def registrations():
            return [api for api in llm.async_get_apis(h) if api.id == DOMAIN]

        async def action(name):
            return await h.services.async_call(
                DOMAIN,
                name,
                {},
                blocking=True,
                return_response=True,
                context=Context(user_id=owner.id),
            )

        self.assertEqual(len(registrations()), 1)
        catalog = await llm.async_get_api(h, DOMAIN, context)
        self.assertCountEqual([tool.name for tool in catalog.tools], [ESTIMATE, COMPARE])
        for tool in catalog.tools:
            self.assertTrue(tool.annotations.read_only)
            self.assertFalse(tool.annotations.open_world)
            self.assertFalse(tool.annotations.destructive)
            self.assertEqual(tool.integration, DOMAIN)

        example = {"watts": 120, "minutes_per_day": 240, "days": 30, "cents_per_kwh": 15}
        fan = await call(catalog, ESTIMATE, **example)
        replacement = await call(catalog, COMPARE, **example, replacement_watts=60)
        self.assertEqual(fan.data, {"kwh": 14.4, "cost_cents": 216})
        self.assertEqual(replacement.data, {"saved_kwh": 7.2, "saved_cents": 108})
        print("PASS 30-day demo", fan.data, replacement.data)
        initial = await call(catalog, ESTIMATE, **INPUTS)
        self.assertFalse(initial.error)
        self.assertEqual(initial.data, {"kwh": 0.125, "cost_cents": 2})
        saving = await call(catalog, COMPARE, **INPUTS, replacement_watts=50)
        self.assertEqual(saving.data, {"saved_kwh": 0.1, "saved_cents": 1})
        increase = await call(catalog, COMPARE, **INPUTS, replacement_watts=500)
        self.assertEqual(increase.data, {"saved_kwh": -0.125, "saved_cents": -2})

        for invalid in ({"minutes_per_day": 1441}, {"watts": -1}, {"days": True}, {"code": 1}):
            self.assertTrue((await call(catalog, ESTIMATE, **(INPUTS | invalid))).error)
        with self.assertRaises(HomeAssistantError):
            await call(catalog, "reload_code")

        path = component / "logic" / "energy.py"
        before = await h.async_add_executor_job(path.read_text)
        await h.async_add_executor_job(
            path.write_text, before.replace("KWH_PLACES = 3", "KWH_PLACES = 1")
        )
        change = await action("reload_code")
        self.assertTrue(change["changed"])
        self.assertEqual(len(registrations()), 1)
        # A conversation started before the edit still has the original tool objects.
        fresh = await llm.async_get_api(h, DOMAIN, context)
        for instance in (catalog, fresh):
            updated = await call(instance, ESTIMATE, **INPUTS)
            self.assertEqual(updated.data, {"kwh": 0.1, "cost_cents": 2})
            changed = await call(instance, COMPARE, **INPUTS, replacement_watts=500)
            self.assertEqual(changed.data, {"saved_kwh": -0.1, "saved_cents": -2})

        rollback = await action("rollback_code")
        self.assertEqual(rollback["revision"], change["previous_revision"])
        self.assertEqual(len(registrations()), 1)
        self.assertEqual((await call(catalog, ESTIMATE, **INPUTS)).data, initial.data)
        self.assertEqual(pid, os.getpid())
        self.assertTrue(await h.config_entries.async_unload(entry.entry_id))
        self.assertEqual(registrations(), [])
        self.assertTrue((await call(catalog, ESTIMATE, **INPUTS)).error)
        with self.assertRaises(HomeAssistantError):
            await llm.async_get_api(h, DOMAIN, context)
        print(f"PASS Core {__version__}, two LLM tools, cached catalog, rollback and unload")
