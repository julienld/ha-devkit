"""Coordinate a domain-wide change using Home Assistant's config entry lifecycle."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._scope import Scope
from ._source import Generation, Snapshot, snapshot
from ._tools import ToolAPI
from ._version import API_VERSION, CAPABILITIES, PROTOCOL_VERSION, __version__

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable
    from pathlib import Path

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class ReloadError(RuntimeError):
    """An operation could not safely complete."""


@dataclass(frozen=True, slots=True)
class ReloadResult:
    """An acknowledged revision and the entries that run it."""

    revision: str
    previous_revision: str
    entry_ids: tuple[str, ...]
    changed: bool


@dataclass(slots=True)
class _Revision:
    source: Snapshot
    generation: Generation


def _discard_import(future: asyncio.Future[Generation]) -> None:
    if not future.cancelled() and future.exception() is None:
        future.result().close()


class DevKit:
    """One per integration domain, held by the stable code in hass.data.

    The reloadable package exports async_setup(scope), optionally
    async_setup_platform(scope, platform, async_add_entities) and
    async_check(scope). Create resources inside the hooks, never at import.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        domain: str,
        root: Path,
        *,
        platforms: Iterable[str] = (),
        timeout: float = 10.0,
        llm_api: ToolAPI | None = None,
    ) -> None:
        if not domain.isidentifier() or domain.lower() != domain:
            raise ValueError("Expected a lowercase domain")
        if isinstance(platforms, str):
            raise TypeError("Pass a sequence of platform names")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        self.hass = hass
        self.domain = domain
        self._root = root
        self._platforms = tuple(dict.fromkeys(platforms))
        self._timeout = timeout
        self._llm_api = llm_api
        self._current: _Revision | None = None
        self._pinned: Snapshot | None = None
        self._previous: Snapshot | None = None
        self._scopes: dict[str, Scope] = {}
        self._ready: dict[str, set[str]] = {}
        self._entry_lock = asyncio.Lock()
        self._busy = False
        self._switching = False
        self._expected: tuple[str, str] | None = None
        self._blocked = False
        self._calls: dict[str, set[asyncio.Future[None]]] = {}
        self._closing: set[str] = set()
        self._registered = False

    @property
    def revision(self) -> str | None:
        """Digest of the live source, or None when inactive or inconsistent."""
        if self._blocked or self._switching or self._current is None:
            return None
        return self._current.source.digest

    @property
    def restart_required(self) -> bool:
        """An incomplete teardown or recovery has made another swap unsafe."""
        return self._blocked

    def status(self) -> dict[str, Any]:
        """Report live state without importing or reading files."""
        capabilities = list(CAPABILITIES)
        if self._llm_api is not None:
            capabilities.append("llm_tools")
            if self._registered:
                capabilities.append("tool_catalog")
        return {
            "devkit_version": __version__,
            "api_version": API_VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "capabilities": capabilities,
            "revision": self.revision,
            "previous_revision": self._previous.digest if self._previous else None,
            "busy": self._busy or self._entry_lock.locked(),
            "restart_required": self._blocked,
            "entries": {key: s.entry.state.value for key, s in self._scopes.items()},
        }

    def tool_catalog(self, entry_id: str | None = None) -> dict[str, Any]:
        """Get the complete MCP descriptors, including optional output schemas."""
        self._ensure_safe()
        if self._llm_api is None or self._switching or self._entry_lock.locked():
            raise ReloadError("Tool catalog unavailable")
        if entry_id is None:
            if len(self._scopes) != 1:
                raise ReloadError("Specify one active entry_id")
            entry_id = next(iter(self._scopes))
        scope = self._scopes.get(entry_id)
        if scope is None or scope.closed or scope.entry.state.value != "loaded":
            raise ReloadError("Entry unavailable")
        return {
            "api": self._llm_api.api_id(self.domain, entry_id),
            "entry_id": entry_id,
            "revision": scope.revision,
            "tools": scope.tools.mcp_tools(),
        }

    def async_register_services(self) -> None:
        """Opt into admin actions. Call only in a development environment."""
        if not self._registered:
            from ._services import register

            register(self)
            self._registered = True

    def _ensure_safe(self) -> None:
        if self._blocked:
            raise ReloadError("Incomplete cleanup or recovery. Repair files and restart Core.")

    async def _load(self, source: Snapshot) -> _Revision:
        future = asyncio.ensure_future(self.hass.async_add_import_executor_job(source.load))
        try:
            generation = await asyncio.shield(future)
        except asyncio.CancelledError:
            # A running import thread cannot be cancelled along with its caller.
            future.add_done_callback(_discard_import)
            raise
        try:
            required = ["async_setup"]
            if self._platforms:
                required.append("async_setup_platform")
            if hasattr(generation.module, "async_check"):
                required.append("async_check")
            for name in required:
                if not inspect.iscoroutinefunction(getattr(generation.module, name, None)):
                    raise ReloadError(f"Missing coroutine {name} in logic package")
            return _Revision(source, generation)
        except BaseException:
            generation.close()
            raise

    async def _read(self) -> Snapshot:
        return await self.hass.async_add_executor_job(snapshot, self._root)

    def _release_idle(self) -> None:
        if not self._scopes and self._current and not self._switching and not self._blocked:
            self._current.generation.close()
            self._current = None

    async def async_setup_entry(self, entry: ConfigEntry) -> None:
        """Start one entry. Forward all configured platforms before the health check."""
        if entry.domain != self.domain:
            raise ReloadError("Wrong integration domain")
        key = entry.entry_id
        async with self._entry_lock:
            self._ensure_safe()
            if self._switching and self._expected != ("setup", key):
                from homeassistant.exceptions import ConfigEntryNotReady

                raise ConfigEntryNotReady("Code change in progress")
            if key in self._scopes:
                raise ReloadError("Entry already running")
            if self._current is None:
                self._current = await self._load(self._pinned or await self._read())
            rev = self._current
            module = rev.generation.module
            scope = Scope(self.hass, entry, revision=rev.source.digest, timeout=self._timeout)
            self._scopes[key] = scope
            self._ready[key] = set()
            forwarded = False
            try:
                if await module.async_setup(scope) is False:
                    raise ReloadError("async_setup rejected this revision")
                if self._platforms:
                    forwarded = True
                    await self.hass.config_entries.async_forward_entry_setups(
                        entry, self._platforms
                    )
                    missing = set(self._platforms) - self._ready[key]
                    if missing:
                        raise ReloadError(f"Platform did not start: {sorted(missing)}")
                if hasattr(module, "async_check") and await module.async_check(scope) is False:
                    raise ReloadError("Health check rejected this revision")
                if self._llm_api is not None:
                    from ._llm import register

                    register(self, scope, self._llm_api)
                if not self._switching:
                    self._pinned = rev.source
            except BaseException:
                await self._stop(scope, forwarded)
                self._release_idle()
                raise

    async def async_setup_platform(
        self, entry: ConfigEntry, platform: str, async_add_entities: Any
    ) -> None:
        """Entry point called by each stable platform file."""
        scope = self._scopes.get(entry.entry_id)
        if not self._current or not scope or scope.entry is not entry or scope.closed:
            raise ReloadError("No active scope for this platform")
        if platform not in self._platforms:
            raise ReloadError("Unexpected platform")
        hook = self._current.generation.module.async_setup_platform
        if await hook(scope, platform, async_add_entities) is False:
            raise ReloadError(f"Platform rejected setup: {platform}")
        self._ready[entry.entry_id].add(platform)

    async def async_call(
        self, entry_id: str, handler: str, /, *args: Any, **kwargs: Any
    ) -> Any:
        """Dispatch a stable service or view to a fixed, trusted handler name."""
        async with self._dispatch(entry_id) as scope:
            assert self._current is not None
            fn = getattr(self._current.generation.module, handler)
            return await fn(scope, *args, **kwargs)

    @asynccontextmanager
    async def _dispatch(self, entry_id: str) -> AsyncIterator[Scope]:
        """Keep the current scope alive while a service, view or tool is using it."""
        self._ensure_safe()
        scope = self._scopes.get(entry_id)
        if (
            self._switching
            or not self._current
            or not scope
            or scope.closed
            or entry_id in self._closing
            or scope.entry.state.value != "loaded"
        ):
            raise ReloadError("Entry unavailable")
        done = asyncio.get_running_loop().create_future()
        calls = self._calls.setdefault(entry_id, set())
        calls.add(done)
        try:
            yield scope
        finally:
            done.set_result(None)
            calls.discard(done)
            if not calls:
                self._calls.pop(entry_id, None)

    async def _drain(self, keys: Iterable[str]) -> None:
        calls = {f for k in keys for f in self._calls.get(k, ())}
        if calls:
            _, pending = await asyncio.wait(calls, timeout=self._timeout)
            if pending:
                raise ReloadError("Timed out waiting for active calls")

    async def _stop(self, scope: Scope, forwarded: bool) -> None:
        entry = scope.entry
        key = entry.entry_id
        self._closing.add(key)
        try:
            await self._drain([key])
            if forwarded and self._platforms:

                async def unload_platforms() -> None:
                    if not await self.hass.config_entries.async_unload_platforms(
                        entry, self._platforms
                    ):
                        raise ReloadError("Failed to unload platforms")

                # LIFO: stop event delivery and tasks, unload entities, then
                # release the clients they might still need during removal.
                scope.defer(unload_platforms)
            await scope.async_close()
        except BaseException:
            self._blocked = True
            raise
        else:
            self._scopes.pop(key)
            self._ready.pop(key)
        finally:
            self._closing.discard(key)

    async def async_unload_entry(self, entry: ConfigEntry) -> None:
        """Tear down the entry, releasing the last generation after a normal unload."""
        key = entry.entry_id
        async with self._entry_lock:
            if self._switching and self._expected != ("unload", key):
                self._blocked = True
                raise ReloadError("Concurrent entry unload during code change")
            scope = self._scopes.get(key)
            if not scope or scope.entry is not entry:
                raise ReloadError("Entry does not belong to this runtime")
            await self._stop(scope, True)
            self._release_idle()

    async def async_reload(self, *, expected_revision: str | None = None) -> ReloadResult:
        """Activate the current files. Identical content is a no-op."""
        return await self._request(rollback=False, expected=expected_revision)

    async def async_rollback(self) -> ReloadResult:
        """Rebuild the previous working revision without touching the filesystem."""
        return await self._request(rollback=True, expected=None)

    async def _request(self, *, rollback: bool, expected: str | None) -> ReloadResult:
        self._ensure_safe()
        if self._busy or self._entry_lock.locked():
            raise ReloadError("Another operation is in progress")
        if not self._scopes or not self._current:
            raise ReloadError("No active entries")
        self._busy = True
        # A disconnect must not interrupt a swap with entries already unloaded.
        task = self.hass.async_create_task(
            self._change(rollback, expected), f"{self.domain} code change"
        )
        return await asyncio.shield(task)

    def _cohort(self) -> tuple[str, ...]:
        if self._entry_lock.locked() or not self._scopes:
            raise ReloadError("Entry lifecycle changed during preflight")
        for key, scope in self._scopes.items():
            if (
                self.hass.config_entries.async_get_entry(key) is not scope.entry
                or scope.entry.state.value != "loaded"
                or scope.closed
            ):
                raise ReloadError("Wait for all active entries to be loaded")
        return tuple(self._scopes)

    async def _entry_action(self, action: str, key: str) -> None:
        self._ensure_safe()
        manager = self.hass.config_entries
        self._expected = (action, key)
        try:
            if action == "setup":
                ok = await manager.async_setup(key)
                entry = manager.async_get_entry(key)
                if (
                    not ok
                    or key not in self._scopes
                    or not entry
                    or entry.state.value != "loaded"
                ):
                    raise ReloadError("Entry did not reach loaded state")
            elif not await manager.async_unload(key) or key in self._scopes:
                self._blocked = True
                raise ReloadError("Entry refused to unload")
            self._ensure_safe()
        finally:
            self._expected = None

    async def _restore(self, old: _Revision, keys: tuple[str, ...]) -> None:
        """Clean partial startups (including retry states) before using the old code."""
        self._ensure_safe()
        if self._current is not old:
            for key in keys:
                entry = self.hass.config_entries.async_get_entry(key)
                if entry is None:
                    raise ReloadError("Entry removed during recovery")
                if entry.state.value != "not_loaded":
                    await self._entry_action("unload", key)
            self._current = old
        for key in keys:
            if key not in self._scopes:
                await self._entry_action("setup", key)
        self._cohort()

    async def _change(self, rollback: bool, expected: str | None) -> ReloadResult:
        candidate = None
        try:
            old = self._current
            if old is None:
                raise ReloadError("Entry lifecycle changed before preflight")
            old_digest = old.source.digest
            source = self._previous if rollback else await self._read()
            if source is None:
                raise ReloadError("No previous revision available")
            if expected is not None and source.digest != expected:
                raise ReloadError("Files do not match expected revision")
            if source.digest != old_digest:
                candidate = await self._load(source)
            keys = self._cohort()
            if self._current is not old:
                raise ReloadError("Running revision changed during preflight")
            if candidate is None:
                return ReloadResult(old_digest, old_digest, keys, False)

            self._switching = True
            await self._drain(keys)
            self._ensure_safe()
            try:
                for key in keys:
                    await self._entry_action("unload", key)
                self._current = candidate
                for key in keys:
                    await self._entry_action("setup", key)
                self._cohort()
            except (Exception, asyncio.CancelledError) as cause:
                try:
                    await self._restore(old, keys)
                except (Exception, asyncio.CancelledError) as recovery:
                    self._blocked = True
                    _LOGGER.exception("Recovery failed for %s", self.domain)
                    raise ReloadError(
                        "Recovery incomplete. Repair files and restart Core."
                    ) from recovery
                raise ReloadError(
                    "Activation failed. Previous revision restored in memory. "
                    "Check the files on disk."
                ) from cause
            self._pinned = source
            self._previous = old.source
            old.generation.close()
            return ReloadResult(source.digest, old_digest, keys, True)
        except ReloadError:
            raise
        except Exception as exc:
            raise ReloadError(f"Preflight failed ({type(exc).__name__})") from exc
        finally:
            if candidate is not None and self._current is not candidate:
                candidate.generation.close()
            self._switching = False
            self._busy = False
