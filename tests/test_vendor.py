"""Exercise the CLI on real source trees without contacting a registry."""

import hashlib
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ha_devkit
from ha_devkit._vendor import vendor


class VendorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text('{"domain":"test_component"}')
        self.target = self.root / "_vendor" / "ha_devkit"

    def invoke(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "-m", "ha_devkit", "vendor", str(self.root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr + result.stdout)
        output = json.loads(result.stdout)
        self.assertEqual(output["ok"], success)
        return output

    def test_install_check_and_noop(self):
        self.invoke("--check", success=False)
        self.assertFalse(self.target.parent.exists())
        result = self.invoke()
        self.assertTrue(result["changed"])
        marker = self.target.parent / "__init__.py"
        self.assertTrue(marker.is_file())
        record = self.target / "VENDOR.json"
        stamp = record.stat().st_mtime_ns
        data = json.loads(record.read_bytes())
        self.assertEqual(data["version"], ha_devkit.__version__)
        self.assertEqual(data["api_version"], ha_devkit.API_VERSION)
        self.assertEqual(data["protocol_version"], ha_devkit.PROTOCOL_VERSION)
        self.assertEqual(data["source"], "https://github.com/julienld/ha-devkit")
        self.assertIn("MIT License", (self.target / "LICENSE").read_text())
        self.assertFalse((self.target / "__main__.py").exists())
        self.assertFalse((self.target / "_vendor.py").exists())
        for name, digest in data["sha256"].items():
            content = (self.target / name).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
        self.assertFalse(self.invoke("--check")["changed"])
        self.assertFalse(self.invoke("--upgrade")["changed"])
        self.assertFalse(self.invoke()["changed"])
        self.assertEqual(stamp, record.stat().st_mtime_ns)

    def test_private_import_leaves_global_library_untouched(self):
        vendor(self.root)
        ns = "private_test_integration"
        spec = importlib.util.spec_from_file_location(
            ns, self.root / "__init__.py", submodule_search_locations=[str(self.root)]
        )
        sys.modules[ns] = importlib.util.module_from_spec(spec)
        try:
            private = importlib.import_module(f"{ns}._vendor.ha_devkit")
            self.assertIsNot(private.DevKit, ha_devkit.DevKit)
            self.assertIsNot(private.ReloadError, ha_devkit.ReloadError)
            self.assertEqual(private.__version__, ha_devkit.__version__)
            self.assertIs(sys.modules["ha_devkit"], ha_devkit)
            self.assertFalse(vendor(self.root, check=True)["changed"])
        finally:
            for name in list(sys.modules):
                if name == ns or name.startswith(ns + "."):
                    del sys.modules[name]

    def test_upgrade_is_explicit_and_preserves_siblings(self):
        self.target.parent.mkdir()
        marker = self.target.parent / "__init__.py"
        marker.write_text("# owned by the integration")
        other = self.target.parent / "other.py"
        other.write_text("KEEP = True")
        with patch("ha_devkit._vendor.__version__", "0.1.99"):
            vendor(self.root)
        with self.assertRaisesRegex(ValueError, "upgrade"):
            vendor(self.root)
        with self.assertRaisesRegex(ValueError, "upgrade"):
            vendor(self.root, check=True)
        self.assertTrue(vendor(self.root, upgrade=True)["changed"])
        self.assertFalse(vendor(self.root, check=True)["changed"])
        self.assertEqual(other.read_text(), "KEEP = True")
        self.assertEqual(marker.read_text(), "# owned by the integration")

    def test_local_changes_and_extra_files_are_never_discarded(self):
        vendor(self.root)
        path = self.target / "extra.py"
        path.write_text("local")
        self.invoke("--check", success=False)
        self.invoke("--upgrade", success=False)
        self.assertEqual(path.read_text(), "local")
        path.unlink()
        path = self.target / "_kit.py"
        path.write_text("raise AssertionError('must not be imported')")
        self.invoke("--upgrade", success=False)
        self.assertIn("AssertionError", path.read_text())

    def test_failed_replacement_restores_the_old_directory(self):
        with patch("ha_devkit._vendor.__version__", "0.1.99"):
            vendor(self.root)
        original = (self.target / "VENDOR.json").read_bytes()
        rename = os.rename

        def fail_staged(src, dst):
            if src.name == "new":
                raise OSError("simulated install failure")
            return rename(src, dst)

        with patch("ha_devkit._vendor.os.rename", side_effect=fail_staged):
            with self.assertRaisesRegex(OSError, "simulated"):
                vendor(self.root, upgrade=True)
        self.assertEqual((self.target / "VENDOR.json").read_bytes(), original)
        self.assertFalse(list(self.target.parent.glob(".ha-devkit-*")))

    def test_unmanaged_directory_rejected(self):
        self.target.mkdir(parents=True)
        self.assertIn("unmanaged", self.invoke("--upgrade", success=False)["error"])

    def test_links_cannot_redirect_the_destination(self):
        other = self.root / "other"
        other.mkdir()
        try:
            self.target.parent.symlink_to(other, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaisesRegex(ValueError, "symlink"):
            vendor(self.root, upgrade=True)
        self.assertEqual(list(other.iterdir()), [])

    def test_shared_requirement_rejected(self):
        for req in ("Ha_DevKit==2", "ha.devkit >=1", "HA-DEVKIT[fast]", "ha-devkit"):
            self.manifest.write_text(json.dumps({"domain": "demo", "requirements": [req]}))
            with self.assertRaisesRegex(ValueError, "shared"):
                vendor(self.root)
        self.assertFalse(self.target.exists())
        self.manifest.write_text('{"domain":"demo","requirements":["ha-devkit-addon"]}')
        self.assertTrue(vendor(self.root)["ok"])

    def test_invalid_manifest_never_writes(self):
        for contents in ("[]", "{", '{"domain":"demo", "requirements":true}'):
            self.manifest.write_text(contents)
            self.invoke(success=False)
        self.assertFalse(self.target.parent.exists())
