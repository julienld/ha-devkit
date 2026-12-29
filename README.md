# HA ReloadKit

[![Test](https://github.com/julienld/ha-reloadkit/actions/workflows/test.yml/badge.svg)](https://github.com/julienld/ha-reloadkit/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Edit the Python in a Home Assistant custom integration, call `your_domain.reload_code`, and check the new behavior without restarting Core. The integration must opt in. It briefly unloads its active entries together, so their entities may become unavailable during the change.

**Use a disposable development instance.** The logic runs inside Core with its full privileges. Only enable the actions for code and operators you trust. See [security and recovery](SECURITY.md).

## Try it in Docker

From a checkout with [uv](https://docs.astral.sh/uv/) and Docker Compose v2, run these commands from the repository root.

```sh
uv build
docker compose -f tests/core/compose.yaml run --rm core
docker compose -f tests/core/compose.yaml down
```

The lab expects exactly one wheel in `dist/`. It uses an internal Docker network, no published ports, no home configuration and temporary storage. On Linux, if your checkout is private to your user, run `sh tests/core/run.sh` after the build to use your UID and remove the network on exit.

The lab boots Core twice. The first boot checks that developer access is off. During the second boot it creates two entries through the real config flow, edits Python, calls the admin actions over HTTP, checks the entities and an authenticated view, and deliberately breaks the integration. Errors attributed to the injected failures are expected. The test must finish with `OK`. CI runs this against Core 2026.11.3 and 2026.12.4.

## Add it to an integration

Install the wheel in the Python environment running **development Core**. Rebuild your development image if you use a container. The package has no runtime dependencies of its own. Home Assistant supplies the host APIs. You can build directly from the repository before a PyPI release.

```sh
uv build
uv pip install dist/ha_reloadkit-0.1.0-py3-none-any.whl
```

Keep the integration's manifest, config flow, service registrations and platform adapters stable. Put code that changes in a regular Python package named `logic/`. This minimal example listens to an event. The [complete demo](examples/custom_components/reloadkit_demo/) adds a sensor platform, an HTTP view and a health check.

```python
# custom_components/my_demo/__init__.py
import os
from pathlib import Path

from ha_reloadkit import ReloadKit

DOMAIN = "my_demo"


async def async_setup(hass, config):
    kit = ReloadKit(hass, DOMAIN, Path(__file__).parent / "logic")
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

Enable `MY_DEMO_DEV=1` in your lab before startup. Load at least one entry. Change `v1` to `v2`, call `my_demo.reload_code` as an administrator, then fire `my_demo_ping`. Expect exactly one `my_demo_pong` per active entry reporting `v2`. Ordinary config-entry reloads keep using the last accepted revision for the lifetime of this Core process.

## Automate the loop

1. Finish writing a complete revision. Run `ha-reloadkit check path/to/logic` with the same Python version as Core. This compiles every Python file without executing the package and prints JSON with its digest.
2. Call `your_domain.reload_code` with the optional `expected_revision` digest. A mismatch rejects the change before importing any candidate code. Request a service response to get the active revision and entry IDs.
3. Check `your_domain.code_status` and a real outcome such as a sensor reading or a single callback. Resolve timeouts by checking status before repeating any operation.
4. If a working change behaves badly, call `your_domain.rollback_code`. This swaps the active and previous in-memory revisions. **Repair the files on disk before restarting Core.**

See the [API and lifecycle guide](docs/guide.md) for request examples, failure behavior, resource ownership and limits. A human, a test runner or a trusted MCP client can use the same actions. No agent server or file-writing service is included.

## Compatibility and scope

This is a development framework for cooperating config-entry integrations. The package requires Python 3.13 or newer. Only the listed Docker images are covered by the Core tests. Use a full restart for dependencies, the adapter, config flows, service schemas, static routes and changes to the framework itself.

The design was inspired by [David Coulson's ha-hot-reload](https://github.com/davidcoulson/ha-hot-reload). ReloadKit isolates only the opted-in logic package under its own import names. It leaves Core's module caches and other integrations alone.

[Changes](CHANGELOG.md) · [MIT license](LICENSE)
