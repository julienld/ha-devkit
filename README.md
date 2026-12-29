# HA DevKit

[![Test](https://github.com/julienld/ha-devkit/actions/workflows/test.yml/badge.svg)](https://github.com/julienld/ha-devkit/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Build and test Home Assistant custom integrations. Ship a private copy of the runtime with each integration, then use the CLI to verify the code you intend to run. During development, edit Python and call `your_domain.reload_code` to update all active entries without restarting Core.

[Download the wheel and examples](https://github.com/julienld/ha-devkit/releases/tag/v0.3.0) · [API guide](docs/guide.md) · [Versioning and upgrades](docs/versioning.md)

## Create your own tools

With a [tool integration](docs/create-your-own-tools.md), write one typed async function in `logic/__init__.py`. DevKit provides the schema, argument checks, registration and dispatch.

```python
async def async_setup(scope):
    @scope.tool(read_only=True, idempotent=True, open_world=False)
    async def energy_kwh(watts: int, hours: float = 1) -> dict:
        """Compute energy consumption in kWh."""
        return {"kwh": watts * hours / 1000}
```

Home Assistant conversation agents use the registered LLM API. External ha-mcp clients discover and call these tools through `ha_manage_pipeline`. The same declarations can also supply MCP descriptors and structured results to another host. [Walkthrough and compatibility table](docs/create-your-own-tools.md).

| Example | What to try |
| --- | --- |
| [DevKit Demo](examples/custom_components/devkit_demo/) | Change a sensor and an authenticated HTTP handler. Fire an event and verify one callback per entry. |
| [DevKit Energy Lab](examples/custom_components/devkit_assist/) | Run two local tools through the Home Assistant LLM API. Change the implementation while a client keeps its original tool catalog. |

The release ZIPs include the runtime. Extract each under `custom_components/` in a test configuration. To experiment with reloads, set `DEVKIT_DEMO_DEV=1` before starting Core, then add the integration through Settings. Leave the flag unset to keep development actions disabled. A reload briefly unloads active entries together, so their entities can become unavailable.

**Use a disposable development instance.** The logic runs inside Core with its full privileges. Only enable the actions for code and operators you trust. See [security and recovery](SECURITY.md).

## Try it in Docker

From a checkout with [uv](https://docs.astral.sh/uv/) and Docker Compose v2, run these commands from the repository root.

```sh
uv build
docker compose -f tests/core/compose.yaml run --rm core
docker compose -f tests/core/compose.yaml down
```

Start with a clean `dist/` directory. The lab uses an internal network, no published ports, no home configuration and temporary storage. Each scenario boots a fresh Core. The tests check normal operation, admin actions, repeated code changes, concurrent integrations and the LLM API. No model or API key is required. Expected failure tests deliberately emit error logs.

On Linux with a full Git checkout, use `sh tests/core/run.sh` after the build to include the actual historical release, run as your UID and clean up the Docker network. CI runs on Core 2026.11.3 and 2026.12.4 using the exact wheel and ZIPs from the distribution job. The 2026.12.4 job also runs the published ha-mcp 10.0.1 package in a disposable Core. See the [consumer test](tests/core/test_mcp_bridge.py).

## Add it to an integration

Install the CLI on your development machine. Run it against your integration's source directory, where `manifest.json` lives.

```sh
uv tool install "https://github.com/julienld/ha-devkit/releases/download/v0.3.0/ha_devkit-0.3.0-py3-none-any.whl"
ha-devkit vendor custom_components/my_demo
ha-devkit vendor custom_components/my_demo --check
```

Include the generated `_vendor/` folder when shipping the integration. Import the runtime relatively in the adapter. Leave `ha-devkit` out of the integration's `requirements`. The private copy stays in use in production. It adds no PyPI requirements for Core and does not install a global package.

Keep the integration's manifest, config flow, service registrations and platform adapters stable. Put code that changes in a regular Python package named `logic/`. This minimal example listens to an event. The [complete demo](examples/custom_components/devkit_demo/) adds a sensor platform, an HTTP view and a health check.

```python
# custom_components/my_demo/__init__.py
import os
from pathlib import Path

from ._vendor.ha_devkit import DevKit

DOMAIN = "my_demo"


async def async_setup(hass, config):
    kit = DevKit(hass, DOMAIN, Path(__file__).parent / "logic")
    hass.data[DOMAIN] = kit
    if os.environ.get("MY_DEMO_DEV") == "1":
        kit.async_register_services()
    return True


async def async_setup_entry(hass, entry):
    await hass.data[DOMAIN].async_setup_entry(entry)
    return True


async def async_unload_entry(hass, entry):
    await hass.data[DOMAIN].async_unload_entry(entry)
    return True
```

```python
# custom_components/my_demo/logic/__init__.py
from .reading import VALUE


async def async_setup(scope):
    def ping(event):
        scope.hass.bus.async_fire(
            "my_demo_pong", {"value": VALUE, "entry_id": scope.entry.entry_id}
        )

    scope.listen("my_demo_ping", ping)
```

```python
# custom_components/my_demo/logic/reading.py
VALUE = "v1"
```

The example assumes an existing manifest and config flow. Enable `MY_DEMO_DEV=1` in your lab before startup. Load at least one entry. Change `v1` to `v2`, call `my_demo.reload_code` as an administrator, then fire `my_demo_ping`. Expect exactly one `my_demo_pong` per active entry reporting `v2`. Ordinary config-entry reloads keep using the last accepted revision for the lifetime of this Core process.

## Automate the loop

1. Finish writing a complete revision. Run `ha-devkit check path/to/logic` with the same Python version as Core. This compiles every Python file without executing the package and prints JSON with its digest.
2. Call `your_domain.reload_code` with the optional `expected_revision` digest. A mismatch rejects the change before importing any candidate code. Request a service response to get the active revision and entry IDs.
3. Check `your_domain.code_status` and a real outcome such as a sensor reading or a single callback. Resolve timeouts by checking status before repeating any operation.
4. If a working change behaves badly, call `your_domain.rollback_code`. This swaps the active and previous in-memory revisions. **Repair the files on disk before restarting Core.**

Use [the vendor action](docs/versioning.md#github-actions) to check the private copy in CI. See the [API and lifecycle guide](docs/guide.md) for request examples, failure behavior, resource ownership and limits. A human, a test runner or a trusted MCP client can use the same actions. No agent server or file-writing service is included.

## Compatibility and scope

This is a development framework for cooperating config-entry integrations. The package requires Python 3.13 or newer. Only the listed Docker images are covered by the Core tests. Use a full restart for dependencies, the adapter, config flows, service schemas, static routes and changes to the framework itself.

The design was inspired by [David Coulson's ha-hot-reload](https://github.com/davidcoulson/ha-hot-reload). DevKit isolates only the opted-in logic package under its own import names. It leaves Core's module caches and other integrations alone.

[Changes](CHANGELOG.md) · [MIT license](LICENSE)
