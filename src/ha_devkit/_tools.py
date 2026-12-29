"""One definition per tool. No transport, Home Assistant or MCP dependency."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._schema import Field, parameters, result_schema, validate


class ToolError(Exception):
    """An error safe to return to the calling model. Never include secrets."""


@dataclass(frozen=True, slots=True)
class ToolAPI:
    """Opt into Home Assistant's LLM API for the tools in each active scope."""

    name: str
    prompt: str = ""
    requires_admin: bool = True
    per_entry: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Set an API name")
        if not isinstance(self.prompt, str):
            raise TypeError("The API prompt must be text")
        if type(self.requires_admin) is not bool or type(self.per_entry) is not bool:
            raise TypeError("requires_admin and per_entry must be booleans")

    def api_id(self, domain: str, entry_id: str) -> str:
        """Stable ID selected by Home Assistant and ha-mcp."""
        return f"{domain}_{entry_id}" if self.per_entry else domain

    def integration(
        self, domain: str, logic: Path, *, development: bool = False
    ) -> tuple[Callable, Callable, Callable]:
        """Return the three Home Assistant entry points for a tool-only integration."""
        from ._kit import DevKit

        if type(development) is not bool:
            raise TypeError("development must be a boolean")

        async def async_setup(hass, config):
            kit = DevKit(hass, domain, logic, llm_api=self)
            if development:
                kit.async_register_services()
            hass.data[domain] = kit
            return True

        async def async_setup_entry(hass, entry):
            await hass.data[domain].async_setup_entry(entry)
            return True

        async def async_unload_entry(hass, entry):
            await hass.data[domain].async_unload_entry(entry)
            return True

        return async_setup, async_setup_entry, async_unload_entry


@dataclass(frozen=True, slots=True)
class _Binding:
    fn: Callable[..., Any]
    context: bool
    spec: dict[str, Any]


def _json_object(value: Any) -> dict[str, Any]:
    """Reject lossy JSON conversion, non-finite values and non-string keys."""
    if type(value) is not dict:
        raise ValueError("Expected a JSON object")
    copy = json.loads(json.dumps(value, allow_nan=False))
    if copy != value:
        raise ValueError("Expected a JSON object")
    return copy


class Toolbox:
    """Transport-neutral catalog of async callables. Also available as scope.tools."""

    field = Field
    error = ToolError

    def __init__(self) -> None:
        self._bindings: dict[str, _Binding] = {}
        self._sealed = False

    def tool(
        self,
        *,
        name: str | None = None,
        title: str | None = None,
        description: str | None = None,
        read_only: bool = False,
        destructive: bool | None = None,
        idempotent: bool = False,
        open_world: bool = True,
        context: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> Callable:
        """Derive a tool contract from an async function with typed keyword inputs."""
        if destructive is None:
            destructive = not read_only
        flags = (read_only, destructive, idempotent, open_world, context)
        if not all(type(flag) is bool for flag in flags):
            raise TypeError("Tool flags must be booleans")
        if destructive and read_only:
            raise ValueError("A read-only tool cannot be destructive")

        def register(fn: Callable) -> Callable:
            if self._sealed:
                raise RuntimeError("Tool catalog has already been published")
            if not inspect.iscoroutinefunction(fn):
                raise TypeError("Tools must be async functions")
            key = fn.__name__ if name is None else name
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", key):
                raise ValueError("Invalid tool name")
            if key in self._bindings:
                raise ValueError(f"Duplicate tool name: {key}")
            doc = inspect.getdoc(fn) if description is None else description
            if not isinstance(doc, str) or not doc.strip():
                raise ValueError(f"Add a description or docstring to {key}")
            spec = {
                "name": key,
                "description": doc.strip(),
                "inputSchema": parameters(fn, context=context),
                "annotations": {
                    "readOnlyHint": read_only,
                    "destructiveHint": destructive,
                    "idempotentHint": idempotent,
                    "openWorldHint": open_world,
                },
            }
            if title is not None:
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("Tool title must be nonempty text")
                spec["title"] = title
            if output := result_schema(fn):
                spec["outputSchema"] = output
            if meta is not None:
                spec["_meta"] = _json_object(meta)
            self._bindings[key] = _Binding(fn, context, spec)
            return fn

        return register

    def mcp_tools(self) -> list[dict[str, Any]]:
        """Return independent MCP wire descriptors for use by an existing MCP host."""
        return [deepcopy(binding.spec) for binding in self._bindings.values()]

    def _publish(self) -> list[dict[str, Any]]:
        self._sealed = True
        return self.mcp_tools()

    def _retire(self) -> None:
        self._sealed = True
        self._bindings.clear()

    def _matches(self, spec: dict[str, Any]) -> bool:
        binding = self._bindings.get(spec["name"])
        return binding is not None and binding.spec == spec

    async def async_call(
        self, name: str, arguments: dict[str, Any], *, context: Any = None
    ) -> dict[str, Any]:
        """Invoke a declared tool. The host is responsible for authorization."""
        binding = self._bindings.get(name)
        if binding is None:
            raise ToolError("Unknown tool")
        try:
            validate(binding.spec["inputSchema"], arguments)
        except ValueError as exc:
            raise ToolError(f"Invalid arguments. {exc}") from None
        if binding.context and context is None:
            raise ToolError("This tool requires a caller context")
        try:
            args = (context,) if binding.context else ()
            result = await binding.fn(*args, **arguments)
        except ToolError:
            raise
        except Exception:
            raise ToolError("Tool execution failed") from None
        try:
            if "outputSchema" in binding.spec:
                validate(binding.spec["outputSchema"], result)
            return _json_object(result)
        except (TypeError, ValueError, RecursionError, OverflowError):
            raise ToolError("Invalid tool result") from None

    async def async_call_mcp(
        self, name: str, arguments: dict[str, Any], *, context: Any = None
    ) -> dict[str, Any]:
        """Return an MCP CallToolResult payload with compatible text fallback."""
        try:
            data = await self.async_call(name, arguments, context=context)
        except ToolError as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        return {
            "isError": False,
            "structuredContent": data,
            "content": [{"type": "text", "text": json.dumps(data, allow_nan=False)}],
        }
