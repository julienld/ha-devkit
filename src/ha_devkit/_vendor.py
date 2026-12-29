"""Install a verified private runtime into a trusted integration source tree."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ._version import API_VERSION, PROTOCOL_VERSION, __version__

_RUNTIME = (
    "__init__.py",
    "_kit.py",
    "_llm.py",
    "_schema.py",
    "_tools.py",
    "_scope.py",
    "_services.py",
    "_source.py",
    "_version.py",
    "py.typed",
)
_RECORD = "VENDOR.json"
_ORIGIN = "https://github.com/julienld/ha-devkit"
_REQUIREMENT = re.compile(r"^ha[-_.]+devkit(?![A-Za-z0-9._-])", re.I)


def _plain(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Refusing a symlink or junction: {path}")


def _integration(root: Path) -> Path:
    """A caller chooses the integration, never a remote service."""
    root = root.absolute()
    _plain(root)
    manifest = root / "manifest.json"
    _plain(manifest)
    data = json.loads(manifest.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("domain"), str):
        raise ValueError("Expected an integration manifest with a domain")
    requirements = data.get("requirements", [])
    if not isinstance(requirements, list) or not all(isinstance(r, str) for r in requirements):
        raise ValueError("Invalid requirements list")
    if any(_REQUIREMENT.match(r.strip()) for r in requirements):
        raise ValueError("Remove the shared ha-devkit requirement before vendoring")
    parent = root / "_vendor"
    _plain(parent)
    _plain(parent / "__init__.py")
    target = parent / "ha_devkit"
    _plain(target)
    return target


def _hashes(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())}


def _bundle() -> dict[str, bytes]:
    """Copy only the runtime. An editable checkout keeps LICENSE at its root."""
    package = Path(__file__).parent
    license_path = package / "LICENSE"
    if not license_path.is_file() and package.parent.name == "src":
        license_path = package.parent.parent / "LICENSE"
    files = {name: (package / name).read_bytes() for name in _RUNTIME}
    files["LICENSE"] = license_path.read_bytes()
    metadata = {
        "format": 1,
        "project": "ha-devkit",
        "source": _ORIGIN,
        "version": __version__,
        "api_version": API_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "sha256": _hashes(files),
    }
    files[_RECORD] = (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode()
    return files


def _existing(target: Path) -> dict[str, bytes]:
    """Validate the existing inventory without importing the destination."""
    if not target.is_dir():
        raise ValueError(f"Expected a directory: {target}")
    files = {}
    for path in target.iterdir():
        _plain(path)
        if path.name == "__pycache__" and path.is_dir():
            for cache in path.iterdir():
                _plain(cache)
                if not cache.is_file() or cache.suffix != ".pyc":
                    raise ValueError(f"Unexpected file in bytecode cache: {cache}")
            continue
        if not path.is_file():
            raise ValueError(f"Unexpected directory in runtime: {path}")
        files[path.name] = path.read_bytes()
    if _RECORD not in files:
        raise ValueError(f"Refusing to replace unmanaged directory: {target}")
    record = json.loads(files[_RECORD])
    if (
        not isinstance(record, dict)
        or record.get("format") != 1
        or record.get("project") != "ha-devkit"
        or record.get("source") != _ORIGIN
        or not isinstance(record.get("version"), str)
        or record.get("sha256") != _hashes({k: v for k, v in files.items() if k != _RECORD})
    ):
        raise ValueError(
            "Unrecognized or edited runtime. Review local changes before updating."
        )
    return files


def _replace(target: Path, files: dict[str, bytes], previous: dict[str, bytes] | None) -> None:
    """Prepare on the same filesystem. Preserve the old tree if recovery fails."""
    staging = Path(tempfile.mkdtemp(prefix=".ha-devkit-", dir=target.parent))
    fresh, backup = staging / "new", staging / "old"
    preserve = False
    try:
        fresh.mkdir()
        for name, data in files.items():
            (fresh / name).write_bytes(data)
        if _existing(fresh) != files:
            raise ValueError("The staged runtime did not verify")
        _plain(target)
        if previous is not None:
            if _existing(target) != previous:
                raise ValueError("The installed copy changed during staging")
            os.rename(target, backup)
        elif target.exists():
            raise ValueError("Another writer created the destination")
        try:
            os.rename(fresh, target)
        except BaseException:
            if previous is not None:
                preserve = True
                try:
                    os.rename(backup, target)
                except OSError as exc:
                    raise OSError(f"Recover the original runtime from {backup}") from exc
                preserve = False
            raise
    finally:
        if not preserve:
            shutil.rmtree(staging)


def vendor(root: Path, *, check: bool = False, upgrade: bool = False) -> dict[str, Any]:
    """Synchronize the explicitly selected local CLI version without network access."""
    if check and upgrade:
        raise ValueError("Choose either check or upgrade")
    target = _integration(root)
    bundle = _bundle()
    marker = target.parent / "__init__.py"
    old = _existing(target) if target.exists() else None
    same = old == bundle
    if marker.exists() and not marker.is_file():
        raise ValueError(f"Expected a package marker file: {marker}")
    if not same and old is not None and not upgrade:
        raise ValueError("Different DevKit version or content. Use --upgrade after review.")
    if check and (not same or not marker.is_file()):
        raise ValueError("Missing vendored runtime or _vendor/__init__.py")
    changed = not same or not marker.exists()
    if changed:
        target.parent.mkdir(exist_ok=True)
        if not marker.exists():
            marker.touch(exist_ok=False)
        if not same:
            _replace(target, bundle, old)
    return {
        "ok": True,
        "changed": changed,
        "version": __version__,
        "api_version": API_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "target": str(target),
        "record_sha256": hashlib.sha256(bundle[_RECORD]).hexdigest(),
    }
