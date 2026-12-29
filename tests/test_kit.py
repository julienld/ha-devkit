"""Lifecycle races and failure boundaries without a Home Assistant dependency."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ha_reloadkit import ReloadError, ReloadKit
from ha_reloadkit._source import Generation

LOGIC = """
async def async_setup(scope):
    scope.data["value"] = "first"
    scope.hass.trace.append(("start", scope.entry.entry_id))

    def release():
        scope.hass.trace.append(("end", scope.entry.entry_id))
        if scope.hass.fail_close:
            raise RuntimeError("cannot close")
    scope.defer(release)

async def describe(scope):
    return scope.data["value"]

async def slow(scope):
    scope.hass.started.set()
    await scope.hass.resume.wait()
    return await describe(scope)
"""


class Host:
    def __init__(self):
        self.config_entries = self
        self.trace = []
        self.fail_close = False
        self.entries = {}
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.kit = None
        self.job = None

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)

    async_add_import_executor_job = async_add_executor_job

    def async_create_task(self, coro, name):
        self.job = asyncio.create_task(coro, name=name)
        return self.job

    def async_get_entry(self, key):
        return self.entries.get(key)

    async def async_setup(self, key):
        entry = self.entries[key]
        entry.state.value = "setup_in_progress"
        try:
            await self.kit.async_setup_entry(entry)
        except RuntimeError:
            entry.state.value = "setup_error"
            return False
        entry.state.value = "loaded"
        return True

    async def async_unload(self, key):
        entry = self.entries[key]
        if entry.state.value == "loaded":
            await self.kit.async_unload_entry(entry)
        entry.state.value = "not_loaded"
        return True


class KitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / "__init__.py"
        self.host = Host()
        self.kit = self.host.kit = ReloadKit(self.host, "demo", self.root, timeout=1)
        self.path.write_text(LOGIC)
        self.host.entries["A"] = SimpleNamespace(
            entry_id="A", domain="demo", state=SimpleNamespace(value="not_loaded")
        )
        self.assertTrue(await self.host.async_setup("A"))
        self.path.write_text(LOGIC.replace("first", "second"))

    async def asyncTearDown(self):
        self.host.resume.set()
        if self.host.job and not self.host.job.done():
            await self.host.job
        if not self.kit.restart_required:
            await self.host.async_unload("A")
        # A blocked kit intentionally keeps its namespace until process restart.
        for finder in list(sys.meta_path):
            if isinstance(finder, Generation) and str(self.root) in finder.module.__file__:
                finder.close()

    async def test_noop_and_rollback(self):
        first = self.kit.revision
        with self.assertRaisesRegex(ReloadError, "previous revision"):
            await self.kit.async_rollback()
        result = await self.kit.async_reload()
        self.assertEqual(result.previous_revision, first)
        self.assertNotEqual(result.revision, first)
        self.assertFalse((await self.kit.async_reload()).changed)
        self.assertEqual(self.host.trace, [("start", "A"), ("end", "A"), ("start", "A")])
        self.path.unlink()
        self.assertEqual((await self.kit.async_rollback()).revision, first)
        self.assertEqual(await self.kit.async_call("A", "describe"), "first")

    async def test_pending_dispatch_drains_and_disconnect_does_not_cancel_swap(self):
        slow = asyncio.create_task(self.kit.async_call("A", "slow"))
        await self.host.started.wait()
        draining = asyncio.Event()
        drain = self.kit._drain

        async def observe(keys):
            draining.set()
            await drain(keys)

        self.kit._drain = observe
        reload = asyncio.create_task(self.kit.async_reload())
        await asyncio.wait_for(draining.wait(), timeout=1)
        with self.assertRaisesRegex(ReloadError, "progress"):
            await self.kit.async_reload()
        with self.assertRaisesRegex(ReloadError, "unavailable"):
            await self.kit.async_call("A", "describe")
        reload.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await reload
        self.assertTrue(self.kit.status()["busy"])
        self.host.resume.set()
        self.assertEqual(await slow, "first")
        self.assertTrue((await self.host.job).changed)
        self.assertEqual(await self.kit.async_call("A", "describe"), "second")

    async def test_preflight_rejects_wrong_digest_before_import(self):
        self.path.write_text("raise AssertionError('executed unapproved files')")
        with self.assertRaisesRegex(ReloadError, "expected revision"):
            await self.kit.async_reload(expected_revision="incorrect")
        self.assertEqual(self.host.trace, [("start", "A")])

    async def test_bad_hook_does_not_leave_a_finder(self):
        self.path.write_text("def __getattr__(name): raise ValueError(name)")
        before = list(sys.meta_path)
        with self.assertRaisesRegex(ReloadError, "Preflight"):
            await self.kit.async_reload()
        self.assertEqual(list(sys.meta_path), before)
        self.assertEqual(await self.kit.async_call("A", "describe"), "first")

    async def test_cancelled_initial_import_releases_the_generation(self):
        await self.host.async_unload("A")
        before = list(sys.meta_path)
        loop = asyncio.get_running_loop()
        pending = loop.create_future()

        def submit(fn):
            loop.call_soon(self.host.started.set)
            return pending

        self.host.async_add_import_executor_job = submit
        start = asyncio.create_task(self.host.async_setup("A"))
        await self.host.started.wait()
        start.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await start
        from ha_reloadkit._source import snapshot

        pending.set_result(snapshot(self.root).load())
        await asyncio.sleep(0)
        self.assertEqual(list(sys.meta_path), before)

    async def test_invalid_hook_does_not_stop_the_old_revision(self):
        self.path.write_text("def async_setup(scope): pass")
        with self.assertRaisesRegex(ReloadError, "Missing coroutine"):
            await self.kit.async_reload()
        self.assertEqual(await self.kit.async_call("A", "describe"), "first")
        self.assertEqual(self.host.trace, [("start", "A")])

    async def test_unsafe_teardown_blocks_further_swaps(self):
        self.host.fail_close = True
        with self.assertLogs("ha_reloadkit", level="ERROR"):
            with self.assertRaisesRegex(ReloadError, "restart Core"):
                await self.kit.async_reload()
        self.assertTrue(self.kit.restart_required)
        self.assertIsNone(self.kit.revision)
        with self.assertRaisesRegex(ReloadError, "restart Core"):
            await self.kit.async_reload()
        with self.assertRaisesRegex(ReloadError, "restart Core"):
            await self.kit.async_call("A", "describe")
        self.assertEqual(self.host.trace, [("start", "A"), ("end", "A")])
