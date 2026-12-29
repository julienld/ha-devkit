"""End-to-end checks in a disposable Core with the built wheel and loopback HTTP."""

import asyncio
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import aiohttp
from homeassistant import bootstrap, runner
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.const import __version__
from homeassistant.exceptions import Unauthorized

DOMAIN = "devkit_demo"
URL = "http://127.0.0.1:8123/api"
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
"""


class CoreLab(unittest.TestCase):
    def test_real_core(self):
        self.assertIsNone(importlib.util.find_spec("ha_devkit"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_text(CONFIG)
            package = root / "custom_components" / DOMAIN
            shutil.copytree(Path("/tmp/examples") / DOMAIN, package)
            self.logic = package / "logic"
            with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
                loop.run(asyncio.wait_for(self.run_lab(root), timeout=120))

    async def run_lab(self, root):
        self.pid = os.getpid()
        print(f"Testing Core {__version__} with PID {self.pid}")
        h = self.hass = await bootstrap.async_setup_hass(
            runner.RuntimeConfig(config_dir=str(root), skip_pip=True, log_no_color=True)
        )
        self.assertIsNotNone(h)
        self.assertFalse(h.config.recovery_mode)
        await h.async_start()
        try:
            owner = await h.auth.async_create_user("Lab owner", group_ids=[GROUP_ID_ADMIN])
            user = await h.auth.async_create_user("Lab user")
            self.entries = []
            for name in ("A", "B"):
                result = await h.config_entries.flow.async_init(
                    DOMAIN, context={"source": "user"}, data={"name": name}
                )
                self.assertEqual(result["type"], "create_entry", result["type"])
                self.entries.append(result["result"])
            await h.async_block_till_done()
            self.kit = h.data[DOMAIN]
            if os.environ.get("DEVKIT_DEMO_DEV") != "1":
                for action in ("reload_code", "rollback_code", "code_status"):
                    self.assertFalse(h.services.has_service(DOMAIN, action))
                self.assertEqual(h.states.get("sensor.devkit_a").state, "v1")
                async with await self.client(owner) as client:
                    async with client.get(self.view(self.entries[0])) as resp:
                        self.assertEqual(resp.status, 404)
                for entry in self.entries:
                    self.assertTrue(await h.config_entries.async_unload(entry.entry_id))
                print("PASS production mode, no developer actions or HTTP endpoint")
                return

            async with await self.client(user) as client:
                async with client.post(f"{URL}/services/{DOMAIN}/reload_code", json={}) as resp:
                    self.assertIn(resp.status, (401, 403))
                async with client.get(self.view(self.entries[0])) as resp:
                    self.assertEqual(resp.status, 403)
            async with await self.client(owner) as self.http:
                await self.exercise()
        finally:
            await h.async_stop(force=True)

    async def client(self, user):
        token = await self.hass.auth.async_create_refresh_token(
            user, client_id="http://127.0.0.1/"
        )
        auth = self.hass.auth.async_create_access_token(token)
        return aiohttp.ClientSession(headers={"Authorization": "Bearer " + auth})

    def view(self, entry):
        return f"{URL}/{DOMAIN}/{entry.entry_id}"

    async def operation(self, action="reload_code", **fields):
        async with self.http.post(
            f"{URL}/services/{DOMAIN}/{action}?return_response", json=fields
        ) as response:
            self.assertEqual(response.status, 200, await response.text())
            return (await response.json())["service_response"]

    async def read(self, path):
        return await self.hass.async_add_executor_job((self.logic / path).read_text)

    async def edit(self, path, text, *, same_time=False):
        def write():
            target = self.logic / path
            old = target.stat()
            target.write_text(text)
            if same_time:
                os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))

        await self.hass.async_add_executor_job(write)

    async def check(self, value):
        h = self.hass
        await h.async_block_till_done()
        self.assertEqual(self.pid, os.getpid())
        self.assertEqual(h.state.value, "RUNNING")
        self.assertFalse(self.kit.restart_required)
        self.assertEqual(
            sorted(
                s.entity_id
                for s in h.states.async_all("sensor")
                if s.entity_id.startswith("sensor.devkit_")
            ),
            ["sensor.devkit_a", "sensor.devkit_b"],
        )
        expected = {}
        for entry in self.entries:
            self.assertEqual(entry.state.value, "loaded")
            entity_id = f"sensor.devkit_{entry.title.lower()}"
            state = h.states.get(entity_id)
            self.assertEqual(state.state, value)
            self.assertEqual(state.attributes["revision"], self.kit.revision)
            expected[entity_id] = state.attributes["pings"] + 1

        h.bus.async_fire("devkit_demo_ping")
        await h.async_block_till_done()
        self.assertEqual(h.bus.async_listeners()["devkit_demo_ping"], len(self.entries))
        for entry in self.entries:
            async with self.http.get(self.view(entry)) as resp:
                self.assertEqual(resp.status, 200)
                result = await resp.json()
                self.assertEqual(result["revision"], self.kit.revision)
                self.assertEqual(result["value"], value)
                self.assertEqual(result["pings"], expected[result["entity_id"]])
        self.assertEqual(
            sum(
                name.startswith("_ha_devkit_") and "." not in name
                for name in tuple(sys.modules)
            ),
            1,
        )

    async def exercise(self):
        from custom_components.devkit_demo._vendor.ha_devkit import ReloadError

        await self.check("v1")
        original = self.kit.revision
        status = await self.operation("code_status")
        self.assertEqual(status["revision"], original)
        self.assertEqual(status["api_version"], 1)
        self.assertEqual(status["protocol_version"], 1)
        self.assertIn("expected_revision", status["capabilities"])
        with self.assertRaises(Unauthorized):
            await self.hass.services.async_call(DOMAIN, "reload_code", blocking=True)
        same = await self.operation()
        self.assertFalse(same["changed"])
        await self.edit("reading.py", 'VALUE = "v2"\n', same_time=True)

        # An ordinary single entry reload should keep the active generation.
        self.assertTrue(await self.hass.config_entries.async_reload(self.entries[0].entry_id))
        await self.check("v1")
        with self.assertRaisesRegex(ReloadError, "expected revision"):
            await self.kit.async_reload(expected_revision=original)
        await self.check("v1")
        from custom_components.devkit_demo._vendor.ha_devkit._source import snapshot

        staged = await self.hass.async_add_executor_job(snapshot, self.logic)
        activated = await self.operation(expected_revision=staged.digest)
        self.assertTrue(activated["changed"])
        self.assertEqual(activated["previous_revision"], original)
        self.assertCountEqual(activated["entry_ids"], [e.entry_id for e in self.entries])
        await self.check("v2")
        print("PASS unchanged timestamp, two live entities, same HTTP view")

        init = await self.read("__init__.py")
        good = await self.read("reading.py")
        for bad in ("VALUE = (", "raise RuntimeError('import failed')"):
            await self.edit("reading.py", bad)
            with self.assertRaisesRegex(ReloadError, "Preflight"):
                await self.kit.async_reload()
            self.assertEqual(await self.read("reading.py"), bad)
            await self.check("v2")
        await self.edit("reading.py", good)
        # Core can swallow a platform exception. The bridge must still detect it.
        failing_platform = init.replace(
            "sensor = ProbeSensor(scope)",
            'raise RuntimeError("deliberate platform failure")',
        )
        await self.edit("__init__.py", failing_platform)
        with self.assertRaisesRegex(ReloadError, "restored in memory"):
            await self.kit.async_reload()
        await self.check("v2")
        print("PASS platform setup failure rolled back")
        broken = init.replace(
            'sensor = scope.data["sensor"]',
            'if scope.entry.title == "B":\n        raise RuntimeError("deliberate B failure")\n'
            '    sensor = scope.data["sensor"]',
        )
        await self.edit("__init__.py", broken)
        with self.assertRaisesRegex(ReloadError, "restored in memory"):
            await self.kit.async_reload()
        self.assertEqual(await self.read("__init__.py"), broken)
        await self.check("v2")
        print("PASS syntax, import, late setup failure and multi-entry recovery")
        await self.edit("__init__.py", init)
        rolled = await self.operation("rollback_code")
        self.assertEqual(rolled["revision"], original)
        await self.check("v1")
        self.assertEqual(await self.read("reading.py"), good)
        # Every revision owns one task per entry in addition to the listener.
        await self.edit(
            "__init__.py",
            init.replace(
                'scope.listen("devkit_demo_ping", on_ping)',
                'scope.listen("devkit_demo_ping", on_ping)\n'
                "    import asyncio\n"
                '    scope.spawn(asyncio.Event().wait(), name="demo:" + scope.entry.title)',
            ),
        )
        for i in range(3, 23):
            value = f"v{i}"
            await self.edit("reading.py", f'VALUE = "{value}"\n', same_time=True)
            await self.operation()
            await self.check(value)
            tasks = [t.get_name() for t in asyncio.all_tasks() if not t.done()]
            self.assertCountEqual(
                [n for n in tasks if n.startswith("demo:")], ["demo:A", "demo:B"]
            )
        print("PASS 20 consecutive revisions without extra callbacks or modules")

        # The last normal entry reload should not implicitly execute bad files.
        a, b = self.entries
        manager = self.hass.config_entries
        self.assertTrue(await manager.async_unload(b.entry_id))
        await self.edit("reading.py", "VALUE = (")
        self.assertTrue(await manager.async_reload(a.entry_id))
        self.assertEqual(self.hass.states.get("sensor.devkit_a").state, "v22")
        await self.operation("rollback_code")
        self.assertEqual(self.hass.states.get("sensor.devkit_a").state, "v21")
        self.assertEqual(b.state.value, "not_loaded")
        self.assertTrue(await manager.async_unload(a.entry_id))
        print("PASS single-entry config reload stayed pinned and inactive B stayed down")
        self.assertIsNone(self.kit.revision)
        self.assertFalse(any(t.get_name().startswith("demo:") for t in asyncio.all_tasks()))
        self.assertFalse(self.hass.bus.async_listeners().get("devkit_demo_ping"))
        self.assertFalse(any(k.startswith("_ha_devkit_") for k in tuple(sys.modules)))
