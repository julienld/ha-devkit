# DevKit Energy Lab

This example registers a [Home Assistant LLM API](https://contributors.home-assistant.io/core/internals/llm-api/) named **DevKit Energy Lab**. Its two tools perform local arithmetic on caller-supplied numbers. They have no device controls, network requests, file access or access to development actions. A conversation provider can still send prompts and results to an external model. The automated test uses no model and requires no API key.

The [stable adapter](__init__.py) is a `ToolAPI` declaration. Both [typed tool functions](logic/__init__.py) live with the reloadable logic. Follow [Create your own tools](../../../docs/create-your-own-tools.md) to add another.

## Run in a development instance

1. Use the [DevKit guide](../../../README.md) to install the CLI. From the repository root, run `ha-devkit vendor examples/custom_components/devkit_assist` and copy the resulting `devkit_assist` folder, including `_vendor`, under your disposable Core's `custom_components/`.
2. To try live edits, start that Core with `DEVKIT_DEMO_DEV=1`. Omit the flag to use the calculators without registering developer actions.
3. In **Settings → Devices & services**, add **DevKit Energy Lab**. Select its API in the settings of a conversation agent that supports Home Assistant LLM APIs.

## Try the tools

> A 120 W fan runs four hours per day for 30 days. At 15 cents per kWh, what does that cost? How much would a 60 W fan save?

| Tool | Inputs | Expected result |
| --- | --- | --- |
| `devkit_assist_estimate` | `watts=120`, `minutes_per_day=240`, `days=30`, `cents_per_kwh=15` | 14.4 kWh, 216 cents |
| `devkit_assist_compare` | Same inputs plus `replacement_watts=60` | 7.2 kWh saved, 108 cents saved |

Use a constant average power and flat rate. Each tool computes the full-period amount before rounding. Negative savings indicate an increase. Fixed charges, tiered prices, taxes and appliance cycling are outside the model.

### Through ha-mcp

Use `ha_manage_pipeline(llm_api="devkit_assist")` to list the tools, then pass a command and data. For example, a call with these arguments should return 14.4 kWh and 216 cents.

```json
{
  "llm_api": "devkit_assist",
  "command": "devkit_assist_estimate",
  "data": {"watts": 120, "minutes_per_day": 240, "days": 30, "cents_per_kwh": 15}
}
```

Follow the server's normal authorization and best-practices requirements. Omit `data` to describe the command. Administrators with development enabled can also request `devkit_assist.tool_catalog` with a response to inspect output schemas.

## Edit a running calculator

In the lab's copy of `logic/energy.py`, change `KWH_PLACES = 3` to `KWH_PLACES = 1`. As a lab administrator, call `devkit_assist.reload_code`. At 250 W for 30 minutes on one day and 12 cents per kWh, the displayed energy changes from 0.125 to 0.1 kWh. The cost stays at 2 cents because it uses unrounded energy.

A client that retained its original catalog can use updated logic as long as the contract stays the same. If a tool definition changes, fetch a fresh catalog. Changing the stable adapter or the runtime requires restarting Core.

Use `devkit_assist.rollback_code` to restore the previous logic in memory. Restore the source file separately before restarting. The [Docker test](../../../tests/core/test_assist.py) calls both tools through Core, checks validation and rollback, and verifies that unloading the entry disables cached tools.
