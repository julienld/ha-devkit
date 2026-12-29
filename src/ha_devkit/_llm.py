"""The Home Assistant adapter. Only loaded by integrations that request a ToolAPI."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import probatio
from homeassistant.helpers import llm

from ._kit import ReloadError
from ._tools import ToolError

if TYPE_CHECKING:
    from ._kit import DevKit
    from ._scope import Scope
    from ._tools import ToolAPI


class _Tool(llm.Tool):
    """Keep only a contract and a stable router, never a bound logic function."""

    def __init__(self, kit: DevKit, entry_id: str, spec: dict[str, Any], admin: bool):
        self._kit = kit
        self._entry_id = entry_id
        self._spec = spec
        self._admin = admin
        self.name = spec["name"]
        self.title = spec.get("title")
        self.description = spec["description"]
        self.integration = kit.domain
        hints = spec["annotations"]
        self.annotations = llm.ToolAnnotations(
            read_only=hints["readOnlyHint"],
            destructive=hints["destructiveHint"],
            idempotent=hints["idempotentHint"],
            open_world=hints["openWorldHint"],
        )
        self.parameters = probatio.from_json_schema(deepcopy(spec["inputSchema"]))

    async def async_call(self, hass, tool_input, llm_context):
        # Core checks permissions when opening a catalog. Check a cached tool
        # again before dispatch, including after an administrator loses access.
        if self._admin:
            context = llm_context.context
            user_id = context.user_id if context else None
            user = await hass.auth.async_get_user(user_id) if user_id else None
            if not user or not user.is_admin or not user.is_active:
                return llm.ToolResult(data={"error": "Administrator required"}, error=True)
        try:
            async with self._kit._dispatch(self._entry_id) as scope:
                if not scope.tools._matches(self._spec):
                    raise ToolError("Tool definition changed. Refresh the tool catalog.")
                result = await scope.tools.async_call(
                    self.name, tool_input.tool_args, context=llm_context
                )
        except ToolError as exc:
            return llm.ToolResult(data={"error": str(exc)}, error=True)
        except ReloadError:
            return llm.ToolResult(data={"error": "Tool unavailable"}, error=True)
        return llm.ToolResult(data=result)


@dataclass(slots=True, kw_only=True)
class _API(llm.API):
    prompt: str
    catalog: list[_Tool]

    async def async_get_api_instance(self, llm_context):
        # OpenAPI codecs may normalize bounds or optional fields. Supply the
        # original JSON for our own validators only, leaving other APIs alone.
        def render(node: Any) -> Any:
            for tool in self.catalog:
                if node is tool.parameters.schema:
                    return deepcopy(tool._spec["inputSchema"])
            return probatio.UNSUPPORTED

        return llm.APIInstance(
            api=self,
            api_prompt=self.prompt,
            llm_context=llm_context,
            tools=list(self.catalog),
            custom_serializer=render,
        )


def register(kit: DevKit, scope: Scope, options: ToolAPI) -> None:
    """Attach the entry's tools only after setup and its health check succeed."""
    entry = scope.entry
    specs = scope.tools._publish()
    if not specs:
        raise ValueError("ToolAPI requires at least one registered tool")
    if not options.requires_admin and any(not s["annotations"]["readOnlyHint"] for s in specs):
        raise ValueError("Write tools require an administrator-only API")
    tools = [_Tool(kit, entry.entry_id, spec, options.requires_admin) for spec in specs]
    api = _API(
        hass=kit.hass,
        id=f"{kit.domain}_{entry.entry_id}" if options.per_entry else kit.domain,
        name=f"{options.name} ({entry.title})" if options.per_entry else options.name,
        requires_admin=options.requires_admin,
        prompt=options.prompt,
        catalog=tools,
    )
    scope.defer(llm.async_register_api(kit.hass, api))
