"""Load a trusted Python package from an immutable, precompiled snapshot.

Use relative imports inside the package. Ordinary absolute imports keep their
normal process-wide identity. The root's parents and the writer are trusted.
"""

from __future__ import annotations

import hashlib
import keyword
import stat
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from importlib import import_module
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import CodeType, MappingProxyType, ModuleType
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class _Unit:
    code: CodeType
    package: bool


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A reusable revision, independent of subsequent edits on disk."""

    digest: str
    _units: Mapping[str, _Unit]

    def load(self) -> Generation:
        """Execute the package in a fresh namespace, including on rollback."""
        return Generation(self)


def _sources(path: Path) -> Iterator[Path]:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or path.is_junction():
        raise ValueError(f"Links are not allowed in the reload package: {path}")
    if stat.S_ISDIR(info.st_mode):
        if path.name != "__pycache__":
            for child in path.iterdir():
                yield from _sources(child)
    elif path.name.endswith(".py"):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ValueError(f"Expected a regular Python file without hard links: {path}")
        yield path


def snapshot(root: Path) -> Snapshot:
    """Read and compile every .py file before running any package code."""
    root = root.absolute()
    if not root.is_dir():
        raise NotADirectoryError(root)
    units: dict[str, _Unit] = {}
    digest = hashlib.sha256()
    for path in sorted(_sources(root), key=Path.as_posix):
        relative = path.relative_to(root)
        package = path.name == "__init__.py"
        parts = relative.parent.parts if package else (*relative.parent.parts, path.stem)
        if any(not part.isidentifier() or keyword.iskeyword(part) for part in parts):
            raise ValueError(f"Invalid module path: {relative}")
        name = ".".join(parts)
        if name in units:
            raise ValueError(f"Ambiguous module and package: {name}")
        data = path.read_bytes()
        digest.update(relative.as_posix().encode() + b"\0")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        units[name] = _Unit(compile(data, str(path), "exec", dont_inherit=True), package)

    if "" not in units:
        raise ValueError(f"Missing {root / '__init__.py'}")
    for name in units:
        parent = units.get(name.rpartition(".")[0])
        if parent is None or not parent.package:
            raise ValueError(f"Missing parent package __init__.py for {name!r}")
    return Snapshot(digest.hexdigest(), MappingProxyType(units))


class Generation(MetaPathFinder, Loader):
    """A private import namespace. Close after all its consumers have stopped."""

    def __init__(self, source: Snapshot) -> None:
        self._name = f"_ha_reloadkit_{uuid4().hex}"
        self._prefix = self._name + "."
        if any(k == self._name or k.startswith(self._prefix) for k in tuple(sys.modules)):
            raise ImportError("Reload namespace already in use")
        self._units = {
            (self._prefix + name if name else self._name): unit
            for name, unit in source._units.items()
        }
        self._loaded: dict[str, ModuleType] = {}
        self._closed = False
        # Leave this installed for lazy imports. Each finder owns exactly one
        # namespace and never searches the filesystem or reads bytecode.
        sys.meta_path.insert(0, self)
        try:
            self.module = import_module(self._name)
        except BaseException:
            self.close()
            raise

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if fullname != self._name and not fullname.startswith(self._prefix):
            return None
        unit = self._units.get(fullname)
        if self._closed or unit is None:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        # ModuleSpec gives packages an empty __path__. Supplying the actual
        # directory would let the default finder import edits made later.
        return ModuleSpec(fullname, self, origin=unit.code.co_filename, is_package=unit.package)

    def exec_module(self, module: ModuleType) -> None:
        if self._closed:
            raise ImportError("Reload namespace has been retired")
        name = module.__name__
        code = self._units[name].code
        self._loaded[name] = module
        module.__file__ = code.co_filename
        exec(code, module.__dict__)

    def close(self) -> None:
        """Release only this generation's imports, even after partial execution."""
        if self._closed:
            return
        self._closed = True
        with suppress(ValueError):
            sys.meta_path.remove(self)
        for name, module in self._loaded.items():
            if sys.modules.get(name) is module:
                del sys.modules[name]
        self._loaded.clear()
        self._units.clear()
