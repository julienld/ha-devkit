# Integration guide

## The boundary

Run `ha-devkit vendor <integration>` in your checkout and import `DevKit` with `from ._vendor.ha_devkit import DevKit` in the stable adapter. [Distribution and compatibility](versioning.md) explains why the runtime stays private.

Core imports the adapter in `custom_components/<domain>/` normally. The adapter constructs one `DevKit` for that domain and owns the public HA registrations for the lifetime of the process. Every active config entry uses the same revision of `logic/` and has its own `Scope`. Ordinary entries may come and go independently.

```text
Home Assistant
  └─ adapter (stable)
       ├─ config flow and platform forwarding
       ├─ registered actions and HTTP routes
       └─ DevKit
            └─ logic package (one active revision)
                 ├─ Scope for entry A
                 └─ Scope for entry B
```

Keep top-level imports and class definitions free of side effects. Use relative imports inside `logic/`. Include `__init__.py` in every package. Do not import the logic from the adapter or import it by its original absolute name. The loader compiles every .py file, assigns a private package name and serves relative imports from that snapshot, including later lazy imports. External libraries retain their process-wide identity. Normal file reads and package data are outside the snapshot.

## Hooks

Construct `DevKit(hass, domain, root, platforms=(), timeout=10.0)` with an absolute `Path` pointing at the logic directory. Give it the complete list of stable entity platforms, for example `[Platform.SENSOR]`. The [demo](../examples/custom_components/devkit_demo/) shows all three hooks.

| Coroutine in logic/__init__.py | Contract |
| --- | --- |
| `async_setup(scope)` | Required. Initialize one entry. Register cleanup immediately as each resource is acquired. |
| `async_setup_platform(scope, platform, async_add_entities)` | Required with platforms. Build fresh entities and preserve their unique IDs. |
| `async_check(scope)` | Optional, strongly recommended. Check that expected state has appeared after forwarding. Raise on missing or incorrect state. |

Hooks may return `None` or `True`. An exception or explicit `False` indicates failure. Give network operations their own deadlines. An unbounded setup can hold up the whole change.

Each stable platform file delegates its setup. For example, the sensor adapter can be this small.

```python
from . import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    await hass.data[DOMAIN].async_setup_platform(entry, "sensor", async_add_entities)
```

Use `scope.hass`, `scope.entry`, `scope.revision` and `scope.data`. The data dictionary starts empty on every activation. Keep long-lived configuration in the usual HA stores and keep runtime objects inside the scope. A rollback constructs new scopes and entities. It does not restore the previous values of counters, pending requests or mutable globals.

| Resource | How to own it |
| --- | --- |
| Event bus callback | `scope.listen("domain_ping", callback)` supports a synchronous non-blocking function or coroutine. |
| Background task | `scope.spawn(poll(), name="domain poll")` binds a coroutine to the scope and the HA entry. |
| Client, timer, external subscription | `scope.defer(client.async_close)` or `scope.defer(unsubscribe)` schedules cleanup in reverse order. Pass a callable. |
| Entity-specific listener | Use the entity's `async_on_remove` as usual. |
| Registered service or HTTP view | Register once in the adapter and call `await kit.async_call(entry_id, "async_describe", ...)`. The logic coroutine receives the scope first. |

A stable handler must enforce its own authorization, validate arguments, and select a fixed handler name. Avoid storing bound methods or classes from a revision in a registry. During the switch, new dispatches raise `ReloadError`. Existing dispatches get a chance to finish. The example returns HTTP 503 for an unavailable entry. Never request a reload from inside a handler it must drain.

## Declare tools

[Create your own tools](create-your-own-tools.md) with `@scope.tool(...)`. Pass `llm_api=ToolAPI("My tools")` to DevKit or use `ToolAPI.integration` for an integration dedicated to tools. Define them during setup. DevKit publishes the catalog after the health check and removes it during teardown. This API is independent of the development actions.

## Actions for developers and agents

Only call `kit.async_register_services()` from the stable integration setup in an explicitly enabled development environment. See the [service descriptions](../examples/custom_components/devkit_demo/services.yaml). Use an authenticated administrator. Calls without a user context are refused. The integration supplies the source directory. No action accepts a path, URL or source code.

| Action | Inputs | Result |
| --- | --- | --- |
| `code_status` | None. Request a response. | Package, API and protocol versions, capabilities, revisions, busy flag, restart requirement and managed entry states. |
| `reload_code` | Optional `expected_revision` string. | Compile and check disk contents, then adopt them. An unchanged revision returns `changed: false`. |
| `tool_catalog` | Optional `entry_id`, required with multiple active entries. Request a response. | Full MCP tool descriptors for an integration with tools and developer services enabled. |
| `rollback_code` | None. | Activate the previous successful snapshot. A second rollback swaps back. |

Read `code_status` first. A client that understands protocol 1 should check for the relevant capabilities and tolerate new response keys. See the [version contract](versioning.md#compatibility-contract). For a local checkout of the demo, compute the expected digest before changing the running code.

```sh
ha-devkit check examples/custom_components/devkit_demo/logic
```

The [Home Assistant REST API](https://developers.home-assistant.io/docs/api/rest/) accepts an authenticated POST to the following path. Replace the placeholder with the digest from the CLI. The response appears under `service_response`.

```http
POST /api/services/devkit_demo/reload_code?return_response
Content-Type: application/json

{"expected_revision": "<revision>"}
```

Follow with `POST /api/services/devkit_demo/code_status?return_response` and an empty JSON object. Check the returned revision, entry states and a functional assertion. For the demo, read the sensor and send a single `devkit_demo_ping` event. Every active sensor's `pings` attribute should increment by one. An administrator can also use `GET /api/devkit_demo/<entry_id>` to check the stable route.

A client disconnect can leave an accepted operation running. Check `busy` and the active revision before retrying. Keep a known-good source tree outside Core. Save all files before requesting a reload and serialize edits with config entry changes. A local digest and a remote digest will differ if line endings differ.

## Failure and recovery

1. The candidate must compile and import before any running entry is touched. Its required hook signatures are checked for coroutine functions. A broken import may already have executed module-level statements.
2. The kit pauses dispatch, drains current calls, and asks Core to unload the active entries. Each scope stops listening, cancels its tasks, unloads its platforms and releases resources. The timeout bounds the dispatch drain and each scope's asynchronous cleanup separately. It cannot stop blocking Python, other threads or arbitrary HA work.
3. Core sets up those entries with the candidate. The kit checks platform forwarding, the integration's health hook, and Core's final entry states. Entries that were inactive stay inactive.
4. A failed activation triggers candidate cleanup and setup on the previous code. The bad file stays on disk for diagnosis. If cleanup or recovery cannot be confirmed, the kit blocks further swaps and reports `restart_required`. Repair the source and restart Core.
5. Normal unloads release the active module namespace when the last entry stops. The accepted source remains pinned for subsequent entry setup until Core exits. A cold start always reads disk.

This is a coordinated replacement. Entries can briefly be unavailable, events can be missed, and device commands or migrations cannot be undone. Global registrations, concurrent entry edits, abandoned callbacks, unfinished platform retries and work outside the scope require particular care. Restart Core after changes to external packages, manifest requirements, the stable adapter or the framework.

## Contributing

Use a clean checkout and a fresh `dist/` directory. The unit suite has no third-party test dependencies. Run the [Docker lab](../README.md#try-it-in-docker) for Core behavior.

```sh
uv build
uv run --no-project --python 3.14 --with dist/ha_devkit-0.3.0-py3-none-any.whl -- python -m unittest discover -s tests -v
uv tool run ruff@0.17.8 check .
uv tool run ruff@0.17.8 format --check .
uv tool run twine check --strict dist/*
```

The [CI workflow](../.github/workflows/test.yml) runs on Python 3.13 and 3.14 and both Core images. It verifies the packaged ZIPs including their private runtimes and publishes only short-lived test artifacts. It has no package-publishing credentials.
