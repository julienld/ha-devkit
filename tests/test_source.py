"""Regression tests for isolated, repeatable imports of a logic package."""

import os
import py_compile
import sys
import unittest
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch
from uuid import UUID

from ha_reloadkit._source import Generation, Snapshot, snapshot


class SourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.write("__init__.py", "")

    def write(self, filename: str, source: str) -> Path:
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def load(self, source: Snapshot) -> Generation:
        generation = source.load()
        self.addCleanup(generation.close)
        return generation

    def test_same_size_and_timestamp_with_stale_bytecode(self) -> None:
        self.write("__init__.py", "from .logic import value")
        path = self.write("logic.py", "value = 1")
        py_compile.compile(
            str(path),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
        )
        first = snapshot(self.root)
        old = self.load(first)
        stamp = path.stat()
        self.write("logic.py", "value = 2")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        second = snapshot(self.root)
        new = self.load(second)
        self.assertNotEqual(first.digest, second.digest)
        self.assertEqual(old.module.value, 1)
        self.assertEqual(new.module.value, 2)
        old.close()
        old.close()
        self.assertNotIn(old.module.__name__, sys.modules)
        self.assertNotIn(old.module.__name__ + ".logic", sys.modules)
        self.assertIs(import_module(new.module.__name__), new.module)

    def test_nested_lazy_import_and_rollback_after_deletion(self) -> None:
        self.write(
            "__init__.py",
            "cache = []\ndef read():\n    from .nested import value\n    return value",
        )
        self.write("nested/__init__.py", "from .data import value")
        self.write("nested/data.py", "from ..base import value")
        path = self.write("base.py", "value = 'a'")
        saved = snapshot(self.root)
        old = self.load(saved)
        old.module.cache.append(1)
        self.write("base.py", "value = 'b'")
        new = self.load(snapshot(self.root))
        path.unlink()
        self.assertEqual(old.module.read(), "a")
        self.assertEqual(new.module.read(), "b")
        old.close()
        restored = self.load(saved)
        self.assertEqual(restored.module.read(), "a")
        self.assertEqual(restored.module.cache, [])
        self.assertNotEqual(restored.module.__name__, old.module.__name__)

    def test_file_added_after_capture_cannot_leak_into_lazy_import(self) -> None:
        old = self.load(snapshot(self.root))
        self.write("late.py", "value = 3")
        with self.assertRaises(ModuleNotFoundError):
            import_module(".late", old.module.__name__)
        new = self.load(snapshot(self.root))
        self.assertEqual(import_module(".late", new.module.__name__).value, 3)

    def test_digest_depends_only_on_relative_python_paths_and_bytes(self) -> None:
        path = self.write("logic.py", "answer = 42")
        digest = snapshot(self.root).digest
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.write("ignored.txt", "notes")
        self.write("__pycache__/junk.py", "value = (")
        self.assertEqual(snapshot(self.root).digest, digest)
        with TemporaryDirectory() as other:
            copy = Path(other)
            (copy / "__init__.py").write_bytes(b"")
            (copy / "logic.py").write_bytes(path.read_bytes())
            self.assertEqual(snapshot(copy).digest, digest)
        path.rename(self.root / "renamed.py")
        self.assertNotEqual(snapshot(self.root).digest, digest)

    def test_syntax_error_in_unused_module_before_execution(self) -> None:
        self.write("__init__.py", "raise AssertionError('too early')")
        path = self.write("unused.py", "def broken(")
        with self.assertRaises(SyntaxError) as error:
            snapshot(self.root)
        self.assertEqual(error.exception.filename, str(path))

    def test_import_failure_releases_children_and_finder(self) -> None:
        self.write("__init__.py", "from . import util\nraise RuntimeError(__name__)")
        self.write("util.py", "name = 'child'")
        finders = list(sys.meta_path)
        with self.assertRaises(RuntimeError) as error:
            snapshot(self.root).load()
        self.assertEqual(sys.meta_path, finders)
        self.assertNotIn(str(error.exception), sys.modules)
        self.assertNotIn(str(error.exception) + ".util", sys.modules)

    def test_namespace_collision_preserves_other_imports(self) -> None:
        with patch("ha_reloadkit._source.uuid4", return_value=UUID(int=1)):
            first = self.load(snapshot(self.root))
            with self.assertRaises(ImportError):
                snapshot(self.root).load()
            name = first.module.__name__
            self.assertIs(sys.modules[name], first.module)
            replacement = ModuleType(name)
            sys.modules[name] = replacement
            self.addCleanup(sys.modules.pop, name, None)
            first.close()
            self.assertIs(sys.modules[name], replacement)

    def test_missing_package_markers(self) -> None:
        self.write("nested/logic.py", "")
        with self.assertRaisesRegex(ValueError, "__init__"):
            snapshot(self.root)
        self.write("nested/__init__.py", "")
        (self.root / "__init__.py").unlink()
        with self.assertRaisesRegex(ValueError, "__init__"):
            snapshot(self.root)

    def test_ambiguous_or_invalid_names(self) -> None:
        self.write("nested/__init__.py", "")
        self.write("nested.py", "")
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            snapshot(self.root)
        (self.root / "nested.py").unlink()
        self.write("nested.other.py", "")
        with self.assertRaisesRegex(ValueError, "Invalid module"):
            snapshot(self.root)

    def test_directory_link_is_rejected_before_recursion(self) -> None:
        try:
            (self.root / "loop").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Cannot create a symlink here: {exc}")
        with self.assertRaisesRegex(ValueError, "loop"):
            snapshot(self.root)

    def test_hard_link_is_rejected(self) -> None:
        try:
            (self.root / "copy.py").hardlink_to(self.root / "__init__.py")
        except OSError as exc:
            self.skipTest(f"Cannot create a hard link here: {exc}")
        with self.assertRaisesRegex(ValueError, "regular"):
            snapshot(self.root)
