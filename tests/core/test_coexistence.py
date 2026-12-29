"""Run two independently vendored DevKit builds in one disposable Core."""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from homeassistant import bootstrap, runner
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.const import __version__
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

import ha_devkit

PREVIOUS = os.environ.get("DEVKIT_PREVIOUS") == "1"
DEMO = "devkit_demo"
DOMAINS = {"a": "devkit_alpha", "b": "devkit_bravo"}
BUILDS = {"a": ("0.3.0", 1), "b": ("0.3.0+compat.b", 2)}
CONFIG = """homeassistant:
  name: Coexistence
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


def install(root, key):
    """Rename only the fixture. Keep the two libraries byte-for-byte intact."""
    domain = DOMAINS[key]
    target = root / "custom_components" / domain
    demo = Path("/tmp/examples") / DEMO
    shutil.copytree(demo, target, ignore=shutil.ignore_patterns("_vendor", "__pycache__"))
    for path in target.rglob("*"):
        if path.suffix in {".py", ".json", ".yaml"}:
            path.write_text(path.read_text().replace(DEMO, domain))
    vendor = target / "_vendor"
    shutil.copytree(
        demo / "_vendor", vendor, ignore=shutil.ignore_patterns("ha_devkit", "__pycache__")
    )
    source = demo / "_vendor" if key == "a" else Path("/tmp/compat_target/_vendor")
    if key == "b" and PREVIOUS:
        # Only the host adapter translates the class name from the 0.1 release.
        source = Path("/tmp/previous")
        adapter = target / "__init__.py"
        adapter.write_text(
            adapter.read_text().replace(
                "import DevKit, ReloadError", "import ReloadKit as DevKit, ReloadError"
            )
        )
    shutil.copytree(source / "ha_devkit", vendor / "ha_devkit")

    # Give every activation a long-lived producer and a controllable late failure.
    logic = target / "logic" / "__init__.py"
    code = logic.read_text().replace(
        "async def async_setup(scope):",
        "async def async_setup(scope):\n"
        "    import asyncio\n"
        f'    scope.spawn(asyncio.Event().wait(), name="fixture:{domain}")',
    )
    logic.write_text(
        code.replace(
            "async def async_check(scope):",
            "async def async_check(scope):\n"
            '    if VALUE == "bad":\n'
            '        raise RuntimeError("deliberate late failure")',
        )
    )
    reading = target / "logic" / "reading.py"
    reading.write_text(f'VALUE = "{key}1"\n')
    return reading


def global_modules():
    return {
        name: module
        for name, module in sys.modules.copy().items()
        if name == "ha_devkit" or name.startswith("ha_devkit.")
    }


@unittest.skipUnless(os.getenv("DEVKIT_ORDER"), "Run the Docker coexistence scenario")
class Coexistence(unittest.TestCase):
    def test_two_builds(self):
        self.order = os.environ["DEVKIT_ORDER"]
        self.assertIn(self.order, ("ab", "ba"))
        self.assertEqual(os.environ["DEVKIT_DEMO_DEV"], "1")
        self.global_modules = global_modules()
        self.global_class = ha_devkit.DevKit
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_text(CONFIG)
            self.files = {key: install(root, key) for key in self.order}
            with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
                loop.run(asyncio.wait_for(self.run_lab(root), timeout=120))

    async def run_lab(self, root):
        pair = "0.3.0 + 0.1.0" if PREVIOUS else "0.3.0 + simulated protocol 2"
        print(f"Core {__version__}, PID {os.getpid()}, activation order {self.order}, {pair}")
        self.hass = h = await bootstrap.async_setup_hass(
            runner.RuntimeConfig(config_dir=str(root), skip_pip=True, log_no_color=True)
        )
        self.assertIsNotNone(h)
        self.assertFalse(h.config.recovery_mode)
        await h.async_start()
        try:
            owner = await h.auth.async_create_user("Lab owner", group_ids=[GROUP_ID_ADMIN])
            self.owner = owner.id
            self.entries = {}
            self.values = {}
            for key in self.order:
                domain = DOMAINS[key]
                flow = await h.config_entries.flow.async_init(
                    domain, context={"source": "user"}, data={"name": key.upper()}
                )
                self.assertEqual(flow["type"], "create_entry")
                await h.async_block_till_done()
                self.entries[key] = flow["result"]
                self.values[key] = key + "1"
                private = sys.modules[f"custom_components.{domain}._vendor.ha_devkit"]
                cls = private.ReloadKit if key == "b" and PREVIOUS else private.DevKit
                self.assertIs(type(h.data[domain]), cls)
                self.assertIsNot(cls, self.global_class)
                for service in ("reload_code", "rollback_code", "code_status"):
                    self.assertTrue(h.services.has_service(domain, service))
                await self.check()
            self.assertIsNot(type(h.data[DOMAINS["a"]]), type(h.data[DOMAINS["b"]]))
            await self.exercise()
        finally:
            await h.async_stop(force=True)

    async def action(self, key, service="code_status"):
        return await self.hass.services.async_call(
            DOMAINS[key],
            service,
            blocking=True,
            return_response=True,
            context=Context(user_id=self.owner),
        )

    def state(self, key):
        return self.hass.states.get(f"sensor.devkit_{key}")

    def workers(self):
        return [t for t in asyncio.all_tasks() if t.get_name().startswith("fixture:")]

    async def check(self):
        h = self.hass
        await h.async_block_till_done()
        self.assertEqual(h.state.value, "RUNNING")
        self.assertEqual(global_modules(), self.global_modules)
        self.assertIs(ha_devkit.DevKit, self.global_class)
        self.assertEqual((ha_devkit.__version__, ha_devkit.PROTOCOL_VERSION), BUILDS["a"])
        self.assertCountEqual(
            [t.get_name() for t in self.workers()],
            [f"fixture:{DOMAINS[k]}" for k in self.values],
        )
        roots = {
            n.partition(".")[0]
            for n in tuple(sys.modules)
            if n.startswith(("_ha_devkit_", "_ha_reloadkit_"))
        }
        self.assertEqual(len(roots), len(self.values))
        finders = [
            type(f).__module__
            for f in sys.meta_path
            if type(f).__module__.endswith("._vendor.ha_devkit._source")
        ]
        self.assertCountEqual(
            finders,
            [f"custom_components.{DOMAINS[k]}._vendor.ha_devkit._source" for k in self.values],
        )
        for key, entry in self.entries.items():
            status = await self.action(key)
            if key == "b" and PREVIOUS:
                self.assertNotIn("protocol_version", status)
            else:
                build, protocol = BUILDS[key]
                self.assertEqual(status["devkit_version"], build)
                self.assertEqual(status["api_version"], 1)
                self.assertEqual(status["protocol_version"], protocol)
                self.assertCountEqual(
                    status["capabilities"],
                    ["reload", "rollback", "health_check", "expected_revision"],
                )
            self.assertFalse(status["busy"])
            self.assertFalse(status["restart_required"])
            event = DOMAINS[key] + "_ping"
            if key not in self.values:
                self.assertEqual(status["entries"], {})
                self.assertIsNone(status["revision"])
                self.assertFalse(h.bus.async_listeners().get(event))
                continue
            self.assertEqual(status["entries"], {entry.entry_id: "loaded"})
            self.assertRegex(status["revision"], "^[a-f0-9]{64}$")
            state = self.state(key)
            self.assertEqual(state.state, self.values[key])
            self.assertEqual(state.attributes["revision"], status["revision"])
            self.assertEqual(h.bus.async_listeners().get(event), 1)
            counts = {k: self.state(k).attributes["pings"] for k in self.values}
            h.bus.async_fire(event)
            await h.async_block_till_done()
            for k, before in counts.items():
                self.assertEqual(self.state(k).attributes["pings"], before + (key == k))

    @asynccontextmanager
    async def untouched(self, key):
        """An unchanged revision alone could hide a restart of the other domain."""
        status = await self.action(key)
        state = self.state(key)
        (worker,) = (t for t in self.workers() if t.get_name() == f"fixture:{DOMAINS[key]}")
        yield
        await self.hass.async_block_till_done()
        self.assertEqual(await self.action(key), status)
        self.assertIs(self.state(key), state)
        self.assertIn(worker, self.workers())

    async def edit(self, key, value):
        await self.hass.async_add_executor_job(
            self.files[key].write_text, f'VALUE = "{value}"\n'
        )

    async def exercise(self):
        first, second = self.order
        original = {k: (await self.action(k))["revision"] for k in self.order}
        for key, peer in ((first, second), (second, first)):
            async with self.untouched(peer):
                await self.edit(key, key + "2")
                result = await self.action(key, "reload_code")
                self.assertTrue(result["changed"])
                self.assertEqual(result["previous_revision"], original[key])
                self.assertEqual(result["entry_ids"], [self.entries[key].entry_id])
                self.values[key] = key + "2"
            await self.check()
            async with self.untouched(peer):
                await self.edit(key, "bad")
                with self.assertRaisesRegex(HomeAssistantError, "restored in memory"):
                    await self.action(key, "reload_code")
                self.assertEqual((await self.action(key))["revision"], result["revision"])
            await self.check()
            async with self.untouched(peer):
                rolled = await self.action(key, "rollback_code")
                self.assertEqual(rolled["revision"], original[key])
                self.values[key] = key + "1"
            await self.check()

        for key in self.order:
            await self.edit(key, key + "3")
        await asyncio.gather(*(self.action(k, "reload_code") for k in self.order))
        self.values = {k: k + "3" for k in self.order}
        await self.check()
        async with self.untouched(second):
            await self.unload(first)
        await self.check()
        await self.unload(second)
        await self.check()
        print("PASS isolated builds, reload, failure, rollback, parallel activation and unload")

    async def unload(self, key):
        self.assertTrue(await self.hass.config_entries.async_unload(self.entries[key].entry_id))
        del self.values[key]
