"""Resources owned by one config entry during one revision."""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

from ._tools import Toolbox

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import Event, HomeAssistant


class ScopeError(RuntimeError):
    """The scope is closed or cannot guarantee a clean handover."""


class Scope:
    """Manage loop-bound resources for a single activation.

    Synchronous callbacks must be nonblocking. A failed close is permanent:
    replacing code while a previous task might still run is unsafe.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        timeout: float = 10.0,
        revision: str = "",
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        self.hass = hass
        self.entry = entry
        self.revision = revision
        self.data: dict[str, Any] = {}
        self.tools = Toolbox()
        self.tool = self.tools.tool
        self._timeout = timeout
        self._closed = False
        self._closing: asyncio.Task[None] | None = None
        self._unsubscribers: list[Callable[[], None]] = []
        self._tasks: set[asyncio.Task[Any]] = set()
        self._cleanup_jobs: set[asyncio.Future[Any]] = set()
        self._cleanups: list[Callable[[], object]] = []

    @property
    def closed(self) -> bool:
        """True from the moment teardown starts, including after a failure."""
        return self._closed

    def _check_open(self) -> None:
        if self.closed:
            raise ScopeError("Scope is closed")

    def defer(self, callback: Callable[[], object]) -> None:
        """Run a sync or async cleanup in reverse registration order on close."""
        self._check_open()
        self._cleanups.append(callback)

    def spawn[T](self, coro: Coroutine[Any, Any, T], *, name: str) -> asyncio.Task[T]:
        """Start a task owned by both this revision and the HA config entry."""
        try:
            self._check_open()
            task = self.entry.async_create_background_task(
                self.hass, coro, name, eager_start=False
            )
        except BaseException:
            coro.close()
            raise
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def listen(self, event_type: str, callback: Callable[[Event], object]) -> None:
        """Subscribe to bus events until close, tracking in-flight callbacks."""
        self._check_open()

        async def deliver(event: Event) -> None:
            if not self.closed:
                result = callback(event)
                if inspect.isawaitable(result):
                    await result

        async def dispatch(event: Event) -> None:
            # The bus may already have scheduled this call before unsubscribe.
            if not self.closed:
                await self.spawn(deliver(event), name=f"devkit: {event_type}")

        self._unsubscribers.append(self.hass.bus.async_listen(event_type, dispatch))

    async def async_close(self) -> None:
        """Stop delivery, cancel tasks and release resources exactly once.

        Concurrent callers share the outcome. Cancelling a caller never cancels
        the underlying teardown. The timeout is shared by all cleanup steps.
        """
        current = asyncio.current_task()
        if current in self._tasks or current in self._cleanup_jobs:
            raise ScopeError("A managed task cannot close its own scope")
        if self._closing is None:
            # Cancel before yielding, so a task queued just before close cannot start.
            self._closed = True
            self.tools._retire()
            failures: list[BaseException] = []
            while self._unsubscribers:
                try:
                    self._unsubscribers.pop()()
                except (Exception, asyncio.CancelledError) as exc:
                    failures.append(exc)
            tasks = {task for task in self._tasks if not task.done()}
            for task in tasks:
                task.cancel()
            self._closing = asyncio.create_task(
                self._finish(tasks, failures), name="devkit: close"
            )
        await asyncio.shield(self._closing)

    async def _finish(
        self, tasks: set[asyncio.Task[Any]], failures: list[BaseException]
    ) -> None:
        # Publish _closing even under an eager task factory before user callbacks run.
        await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        if tasks:
            # wait_for would wait indefinitely for a task suppressing cancellation.
            done, pending = await asyncio.wait(tasks, timeout=deadline - loop.time())
            for task in done:
                if not task.cancelled() and (error := task.exception()) is not None:
                    failures.append(error)
            if pending:
                failures.append(TimeoutError(f"{len(pending)} task(s) still running"))

        while self._cleanups:
            try:
                result = self._cleanups.pop()()
                if inspect.isawaitable(result):
                    job = asyncio.ensure_future(result)
                    self._cleanup_jobs.add(job)
                    job.add_done_callback(self._cleanup_jobs.discard)
                    _, pending_jobs = await asyncio.wait({job}, timeout=deadline - loop.time())
                    if pending_jobs:
                        job.cancel()
                        raise TimeoutError("Cleanup still running")
                    job.result()
            except (Exception, asyncio.CancelledError) as exc:
                failures.append(exc)

        if failures:
            timed_out = any(isinstance(exc, TimeoutError) for exc in failures)
            reason = "timed out" if timed_out else "failed"
            raise ScopeError(
                f"Scope shutdown {reason} with {len(failures)} error(s)"
            ) from failures[0]
