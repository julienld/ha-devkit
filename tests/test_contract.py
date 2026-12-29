"""Exercise the public v1 surface as an integration and an agent would."""

import inspect
import unittest
from pathlib import Path

from ha_devkit import (
    API_VERSION,
    PROTOCOL_VERSION,
    DevKit,
    ReloadError,
    ReloadResult,
    Scope,
    ScopeError,
    __version__,
)


class PublicContract(unittest.TestCase):
    def test_v1_adapter_calls(self):
        self.assertEqual(API_VERSION, 1)
        host, entry = object(), object()
        kit = DevKit(host, "demo", Path("logic"), platforms=["sensor"], timeout=5)
        # Signature binding tolerates new optional parameters.
        inspect.signature(kit.async_setup_entry).bind(entry)
        inspect.signature(kit.async_unload_entry).bind(entry)
        inspect.signature(kit.async_setup_platform).bind(entry, "sensor", object())
        inspect.signature(kit.async_call).bind("entry", "async_run", 1, limit=2)
        inspect.signature(kit.async_reload).bind()
        inspect.signature(kit.async_reload).bind(expected_revision="x")
        inspect.signature(kit.async_rollback).bind()
        inspect.signature(kit.async_register_services).bind()
        result = ReloadResult("b", "a", ("entry",), True)
        self.assertEqual(result.previous_revision, "a")
        self.assertEqual(result.revision, "b")
        self.assertEqual(result.entry_ids, ("entry",))
        self.assertTrue(result.changed)
        self.assertTrue(issubclass(ReloadError, RuntimeError))

        scope = Scope(host, entry, timeout=5, revision="x")
        self.assertIs(scope.entry, entry)
        self.assertIs(scope.hass, host)
        self.assertEqual(scope.data, {})
        self.assertFalse(scope.closed)
        self.assertEqual(scope.revision, "x")
        self.assertTrue(issubclass(ScopeError, RuntimeError))
        inspect.signature(scope.defer).bind(object())
        inspect.signature(scope.listen).bind("ping", object())
        inspect.signature(scope.spawn).bind(object(), name="demo")
        inspect.signature(scope.async_close).bind()

    def test_v1_status_can_be_extended(self):
        self.assertEqual(PROTOCOL_VERSION, 1)
        kit = DevKit(object(), "demo", Path("logic"))
        status = kit.status()
        self.assertEqual(status["devkit_version"], __version__)
        self.assertEqual(status["api_version"], 1)
        self.assertEqual(status["protocol_version"], 1)
        self.assertIsInstance(status["capabilities"], list)
        self.assertLessEqual(
            {"reload", "rollback", "health_check", "expected_revision"},
            set(status["capabilities"]),
        )
        self.assertIsNone(status["previous_revision"])
        self.assertIsNone(status["revision"])
        self.assertIs(status["busy"], False)
        self.assertIs(status["restart_required"], False)
        self.assertEqual(status["entries"], {})
