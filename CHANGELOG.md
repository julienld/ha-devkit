# Changes

## 0.3.0 · 2026-12-29

- Declare typed tools with `@scope.tool` for Home Assistant conversation agents and the existing ha-mcp bridge. A neutral `Toolbox` can also supply a separate MCP host.
- Generate strict input and output schemas, expose the full contract with an optional admin action, and refuse stale definitions or forged contexts.
- Simplify the Energy Lab example with `ToolAPI.integration`. Exercise it through the LLM API on two Core releases and through the unmodified ha-mcp 10.0.1 server on Core 2026.12.4.

## 0.2.0 · 2026-12-29

- Renamed the project, package, CLI and entry point to HA DevKit, `ha-devkit`, `ha_devkit` and `DevKit`. See the [migration guide](docs/versioning.md#migration-from-010).
- Added offline vendoring, inventory validation, explicit upgrades and a composite action. Each integration can ship a private runtime.
- Added independent Python API and action protocol versions, capability discovery and coexistence tests.
- Added two local energy tools using the Home Assistant LLM API. Both example ZIPs ship with the runtime.

## 0.1.0 · 2026-12-29

Initial development preview with isolated Python snapshots, per-entry resource management, coordinated reload, recovery and a disposable Docker lab.
