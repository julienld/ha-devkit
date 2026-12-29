# Create your own tools

A Python function can serve a Home Assistant conversation agent and an external ha-mcp client. Define the function, its types and its behavior once. DevKit supplies the Home Assistant registration and call routing. The existing ha-mcp bridge discovers that API.

## Add a tool in a running lab

1. Extract the [Energy Lab ZIP](https://github.com/julienld/ha-devkit/releases/download/v0.3.0/devkit_assist.zip) under `custom_components/` in a disposable test instance. Set `DEVKIT_DEMO_DEV=1` before starting Core, then add **DevKit Energy Lab** in Devices & services.
2. Open [logic/__init__.py](../examples/custom_components/devkit_assist/logic/__init__.py). Append this block **inside** `async_setup(scope)`, at the same indentation as the other decorators.

```python
    @scope.tool(read_only=True, idempotent=True, open_world=False)
    async def energy_kwh(watts: Power, hours: float = 1) -> dict:
        """Convert steady power and running time to kilowatt-hours."""
        return {"kwh": watts * hours / 1000}
```

3. Validate the local package with `ha-devkit check custom_components/devkit_assist/logic`. Transfer the complete revision using your trusted development workflow. Call `devkit_assist.reload_code` as an administrator with the returned `expected_revision`.
4. Open a fresh tool catalog to discover the new name. Try 120 watts for 4 hours. Expect `{"kwh": 0.48}`. Restore the previous implementation with `devkit_assist.rollback_code` and restore the source file separately.

The example uses the existing `Power` alias. Apply a lower bound to hours as well if your tool requires it. No cloud model, editor service or token is built into DevKit.

## Call it from ha-mcp

The path was tested with the unmodified **ha-mcp 10.0.1** embedded release on Core 2026.12.4. It uses the component's LLM API bridge. Connect a normal authorized MCP client. Respect the server's tool gates, including the current best-practices acknowledgment when strict mode requests it.

| Operation | Tool and arguments |
| --- | --- |
| Discover the installed APIs | `ha_manage_pipeline()` |
| List Energy Lab tools | `ha_manage_pipeline(llm_api="devkit_assist")` |
| Describe a tool | `ha_manage_pipeline(llm_api="devkit_assist", command="energy_kwh")` |
| Call it | `ha_manage_pipeline(llm_api="devkit_assist", command="energy_kwh", data={"watts": 120, "hours": 4})` |
| Get complete MCP descriptors in development | `ha_call_service(domain="devkit_assist", service="tool_catalog", return_response=True)` |

Omitting `data` requests a description. Pass an empty object to call a tool that takes no arguments. The exposed MCP command is `ha_manage_pipeline`. Individual tools live under their LLM API. The [bridge test](../tests/core/test_mcp_bridge.py) checks discovery, metadata, validation, execution, reload and rollback using the two included calculators.

## Add tools to another integration

In a custom integration with a config flow, add `"llm"` to the manifest's `dependencies`. [Vendor DevKit](versioning.md#cli) and pick one setup pattern.

**Tools only.** The [Energy Lab adapter](../examples/custom_components/devkit_assist/__init__.py) delegates the standard entry points.

```python
from pathlib import Path

from ._vendor.ha_devkit import ToolAPI

api = ToolAPI("My tools", prompt="Use the supplied readings.")
async_setup, async_setup_entry, async_unload_entry = api.integration(
    "my_domain", Path(__file__).parent / "logic"
)
```

**Existing DevKit integration.** Keep your setup hooks and pass `llm_api=ToolAPI("My tools")` to `DevKit(...)`. A single-entry integration uses its domain as the API ID. For multiple entries, set `per_entry=True` for IDs like `my_domain_<entry_id>`. Pick distinct tool names if a client merges multiple APIs.

Both patterns expose only functions decorated with `@scope.tool(...)` during `async_setup`. By default the API requires an administrator. Only set `requires_admin=False` for tools safe for all callers, including anonymous conversation contexts. DevKit refuses to register write tools on that setting. Read-only annotations are declarations by the author. They cannot isolate arbitrary Python. A read-only tool can still disclose private data.

## What travels across the bridge

| Field | Home Assistant and ha-mcp | Direct MCP descriptors |
| --- | --- | --- |
| Name, title, description | Native tool metadata | `name`, `title`, `description` |
| Typed arguments | Probatio validator and OpenAPI 3.1 schema | `inputSchema` |
| Read-only, destructive, idempotent, open-world hints | Home Assistant tool annotations | MCP annotation hints |
| API instructions and caller identity | API prompt and optional injected LLM context | Provided by the host |
| Typed return object | Validated before returning `ToolResult.data` | `outputSchema` plus `structuredContent` and text |
| Custom MCP metadata | Available through the optional admin catalog | `_meta` from `meta={...}` |

Home Assistant's [Tool](https://github.com/home-assistant/core/blob/2026.12.4/homeassistant/helpers/llm.py#L185-L226) has no output-schema or arbitrary MCP metadata fields. The [ha-mcp descriptor](https://github.com/homeassistant-ai/ha-mcp/blob/v10.0.1/custom_components/ha_mcp_tools/core_contract.py#L174-L190) renders the input using the API serializer. Individual models may further restrict schema support.

There is a separate conversion in the opposite direction. When ha-mcp projects its own MCP tools into Home Assistant, it [normalizes exclusive bounds](https://github.com/homeassistant-ai/ha-mcp/blob/v10.0.1/custom_components/ha_mcp_tools/llm_api.py#L207-L238) for compatibility with OpenAPI 3.0 clients. DevKit starts on the Home Assistant side. The bridge test checks that the OpenAPI 3.1 description of `days` keeps its numeric `exclusiveMinimum` of zero. DevKit checks arguments at dispatch even if a client simplifies the schema.

For developers, `tool_catalog` returns `api`, `entry_id`, `revision` and `tools`. Pass an `entry_id` if more than one entry is active. It is an administrator-only inspection action with no invocation feature. It is available only when both the LLM API and development services are enabled. Never put secrets in schema descriptions or metadata.

## Type and error contract

- Use async functions with named, annotated parameters. The function name and docstring supply defaults. Override with `name=`, `title=` and `description=`.
- Supported inputs include `str`, `int`, `float` (finite JSON numbers), `bool`, `Literal` with all-string or all-integer choices, lists, nested `TypedDict`, and nullable values. `T | None` accepts null. A scalar default lets callers omit the argument. Unexpected keys and implicit coercions are rejected.
- Use `Annotated[int, Field("Days", minimum=1, maximum=366)]` for inclusive bounds. Choose `exclusive_minimum` or `exclusive_maximum` for strict bounds. Strings support `min_length`, `max_length` and `pattern`. In isolated logic, use `scope.tools.field` as the Field constructor. If annotations are postponed as strings, define referenced types at module scope.
- Return a JSON dictionary. A `TypedDict` return annotation adds a validated output contract. Keep handlers nonblocking. Raise `ToolError` (available as `scope.tools.error` in reloadable logic) only for safe public messages. Unexpected exceptions are reported generically, and cancellation propagates.
- With `context=True`, the first positional argument must be named `ctx`. DevKit passes the trusted host context there and excludes it from the advertised schema. Never accept a caller identity as an input argument.
- Tool metadata or parameter changes invalidate old tool objects. Refresh the catalog. With the same contract, a cached tool calls the new logic. On unload, the API disappears and cached tools reject calls.

## Integrate a separate MCP host

`Toolbox` works without importing Home Assistant. An existing MCP server can use `box.mcp_tools()` for the list and `await box.async_call_mcp(name, arguments)` for a wire-format result. The host provides authentication, authorization and transport.

```python
from typing import TypedDict
from ha_devkit import Toolbox

box = Toolbox()


class Reading(TypedDict):
    kwh: float


@box.tool(read_only=True, idempotent=True, open_world=False)
async def energy_kwh(watts: int, hours: float = 1) -> Reading:
    """Compute consumption at constant power."""
    return {"kwh": watts * hours / 1000}
```

Use `await box.async_call(...)` for a plain Python result. The same input and output checks apply. For the [MCP tools contract](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), the descriptor is data for a host. DevKit does not start another server or modify ha-mcp's native registry.
