"""Exercise scope ownership without starting Home Assistant."""

import asyncio
import inspect
import unittest
from types import SimpleNamespace

from ha_reloadkit._scope import Scope, ScopeError


class Bus:
    def __init__(self):
        self.listeners = {}

    def async_listen(self, event_type, listener):
        listeners = self.listeners.setdefault(event_type, [])
        listeners.append(listener)
        return lambda: listeners.remove(listener)

    async def fire(self, event_type):
        event = SimpleNamespace(event_type=event_type)
        for listener in list(self.listeners[event_type]):
            await listener(event)


class Entry:
    def async_create_background_task(self, hass, coro, name, *, eager_start):
        if eager_start:
            raise AssertionError("The scope must own tasks before they can run")
        return asyncio.create_task(coro, name=name)


class TestScope(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = SimpleNamespace(bus=Bus())
        self.entry = Entry()
        self.scope = Scope(self.hass, self.entry, revision="first")

    async def test_separate_activations_and_late_event(self):
        events = []
        second = Scope(self.hass, self.entry, revision="second")
        self.scope.data["n"] = 10
        self.assertEqual(second.data, {})
        self.assertIs(self.scope.entry, self.entry)
        self.assertIs(self.scope.hass, self.hass)

        async def second_handler(event):
            await asyncio.sleep(0)
            events.append((second.revision, event.event_type))

        self.scope.listen("ping", lambda e: events.append((self.scope.revision, e.event_type)))
        second.listen("ping", second_handler)
        await self.hass.bus.fire("ping")
        already_queued = self.hass.bus.listeners["ping"][0]
        await self.scope.async_close()
        await already_queued(SimpleNamespace(event_type="ping"))
        await self.hass.bus.fire("ping")
        self.assertEqual(events, [("first", "ping"), ("second", "ping"), ("second", "ping")])
        await second.async_close()
        self.assertEqual(self.hass.bus.listeners["ping"], [])

    async def test_task_queued_before_close_never_starts(self):
        started = []

        async def work():
            started.append(True)

        task = self.scope.spawn(work(), name="queued")
        await self.scope.async_close()
        self.assertTrue(task.cancelled())
        self.assertFalse(started)

    async def test_in_flight_callback_cancelled_before_cleanup(self):
        started = asyncio.Event()
        order = []

        async def on_event(event):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.assertFalse(self.hass.bus.listeners["ping"])
                order.append("cancelled")

        async def disconnect():
            await asyncio.sleep(0)
            order.append("disconnect")

        self.scope.defer(lambda: order.append("released"))
        self.scope.defer(disconnect)
        self.scope.listen("ping", on_event)
        delivery = asyncio.create_task(self.hass.bus.fire("ping"))
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.gather(self.scope.async_close(), self.scope.async_close())
        await self.scope.async_close()
        self.assertTrue(self.scope.closed)
        self.assertEqual(order, ["cancelled", "disconnect", "released"])
        await asyncio.gather(delivery, return_exceptions=True)

    async def test_cancelled_waiter_does_not_interrupt_close(self):
        started = asyncio.Event()
        release = asyncio.Event()
        done = []

        async def cleanup():
            started.set()
            await release.wait()
            done.append(True)

        self.scope.defer(cleanup)
        waiter = asyncio.create_task(self.scope.async_close())
        await asyncio.wait_for(started.wait(), 1)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        with self.assertRaises(ScopeError):
            self.scope.listen("test", lambda event: None)
        with self.assertRaises(ScopeError):
            self.scope.defer(cleanup)
        late = cleanup()
        with self.assertRaises(ScopeError):
            self.scope.spawn(late, name="late")
        self.assertEqual(inspect.getcoroutinestate(late), inspect.CORO_CLOSED)
        release.set()
        await self.scope.async_close()
        self.assertEqual(done, [True])

    async def test_cleanup_errors_are_sticky_and_do_not_skip_other_cleanup(self):
        calls = []

        def fail():
            calls.append(1)
            raise ValueError("disconnected")

        async def fail_async():
            calls.append(2)
            raise asyncio.CancelledError

        self.scope.defer(lambda: calls.append(3))
        self.scope.defer(fail_async)
        self.scope.defer(fail)
        for _ in range(2):
            with self.assertRaises(ScopeError):
                await self.scope.async_close()
        self.assertEqual(calls, [1, 2, 3])

    async def test_task_ignoring_cancellation_blocks_handover(self):
        scope = Scope(self.hass, self.entry, timeout=0.02)
        started = asyncio.Event()
        release = asyncio.Event()

        async def work():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()

        task = scope.spawn(work(), name="stubborn")
        await asyncio.wait_for(started.wait(), 1)
        try:
            with self.assertRaisesRegex(ScopeError, "timed out"):
                await asyncio.wait_for(scope.async_close(), 1)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task
        with self.assertRaises(ScopeError):
            await scope.async_close()

    async def test_cleanup_deadline_cancels_slow_job(self):
        scope = Scope(self.hass, self.entry, timeout=0.02)
        stopped = asyncio.Event()

        async def cleanup():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        scope.defer(cleanup)
        with self.assertRaisesRegex(ScopeError, "timed out"):
            await asyncio.wait_for(scope.async_close(), 1)
        await asyncio.wait_for(stopped.wait(), 1)

    async def test_invalid_timeout(self):
        for value in [0, -1, float("inf"), float("nan")]:
            with self.subTest(timeout=value), self.assertRaises(ValueError):
                Scope(self.hass, self.entry, timeout=value)
