# Shipping and upgrading DevKit

## Compatibility contract

HA DevKit uses three independent version numbers. This example is an excerpt from a typical `your_domain.code_status` response when the development services are enabled.

```json
{
  "devkit_version": "0.3.0",
  "api_version": 1,
  "protocol_version": 1,
  "capabilities": ["reload", "rollback", "health_check", "expected_revision"]
}
```

- **Distribution** identifies the exact code inside this integration. Development releases use 0.x. A patch fixes bugs. Until 1.0, a minor release may introduce a documented migration. Starting at 1.0, incompatible public changes also require a new major package version.
- **Python API** covers the public exports in `ha_devkit.__all__`, entry hooks, resource ownership and lifecycle behavior described in the [guide](guide.md). Private modules are implementation details. Incompatible changes to the public Python contract increment `API_VERSION`.
- **Action protocol** covers action names, inputs, response fields and error semantics. Within one protocol version, new capabilities and fields are additive. Clients should check the protocol and needed capabilities, ignore unknown fields, and pause writes on an unsupported protocol. A missing protocol field identifies an older, unversioned interface. A new incompatible wire contract increments `PROTOCOL_VERSION`.

The optional `llm_tools` capability identifies integrations using the tool adapter. With development services enabled, `tool_catalog` lets a client fetch the original MCP descriptors. Both are additive within protocol 1. See [tool compatibility](create-your-own-tools.md#what-travels-across-the-bridge).

The health check capability means the runtime supports `async_check`. Each integration chooses the checks that demonstrate its own behavior. The runtime version and the logic revision are separate. A digest only covers Python sources under `logic/`.

## Why each integration carries its own copy

Custom integrations run in [Core's shared Python environment](https://github.com/home-assistant/core/blob/2026.12.4/script/hassfest/requirements.py#L478-L484). Even compatible requirements cannot give the same [Python import name](https://docs.python.org/3/reference/import.html#the-module-cache) two different identities. The runtime is small and pure Python. The CLI copies only the runtime modules, type marker, MIT license and a deterministic file inventory into `_vendor/ha_devkit/`.

Import from `._vendor.ha_devkit` in the stable adapter. Do not insert that folder into `sys.path`, alias it to a global name or pass private class instances across integration boundaries. Exchange plain data. Keep imports inside `logic/` relative to the logic package. Its hooks already receive a scope.

A private copy solves version collisions for DevKit itself. Home Assistant, Python and third-party packages used by the integration still need to be compatible. The integration maintainer is responsible for shipping updates, including security fixes.

## CLI

Run these commands on a trusted working tree. The default directory is the current one. The explicit target is the directory with the integration's manifest.

```sh
ha-devkit --version
ha-devkit vendor custom_components/my_demo
ha-devkit vendor custom_components/my_demo --check
ha-devkit vendor custom_components/my_demo --upgrade
```

The CLI works offline and uses its **own installed version**. Install the chosen CLI release first. An older CLI with `--upgrade` explicitly synchronizes to that older version, so pin it in automation. The command does not query a registry, edit imports, change the manifest or restart Core.

| Operation | Behavior |
| --- | --- |
| Default | Install if missing, return unchanged if identical, refuse a different existing copy. |
| `--check` | Read only. Return exit code 1 on missing, changed or outdated files. |
| `--upgrade` | Stage and verify a replacement. Restore the previous directory on a failed rename when possible. Refuse unmanaged copies, extra files and edits to inventoried files. |

The CLI emits JSON with the target, versions, change flag and SHA-256 of `VENDOR.json`. The record includes the source repository, versions and a SHA-256 for each runtime file. It detects drift against a trusted copy. It cannot authenticate its author. Keep line endings unchanged, for example by marking `custom_components/*/_vendor/ha_devkit/** -text` in the consuming repository's `.gitattributes`.

Keep one writer per checkout and run upgrades outside the live config directory. Review the diff, test the integration against its supported Core versions and distribute the complete folder through the normal integration release process. Restart Core for a runtime upgrade. A logic reload cannot swap out the runtime implementing it.

## GitHub Actions

With a checked-out working tree and uv available on a Linux runner, use the [composite action](../action.yml). Pin a reviewed tag or commit. The default mode is `check`.

```yaml
- uses: julienld/ha-devkit@v0.3.0
  with:
    integration: custom_components/my_demo
```

Use `mode: install` to generate the bundle in a clean staging tree, or `mode: upgrade` to prepare an update after changing the pinned revision. The action needs read access to the repository. It never pushes, opens a pull request or publishes an integration. Commit the generated copy in the consuming project or package it in every artifact delivered to users. Git source downloads must also contain it if those are supported.

## Migration from 0.1.0

1. Remove the old shared requirement, install the new `ha-devkit` CLI and generate the private runtime. Replace `from ha_reloadkit import ReloadKit` with `from ._vendor.ha_devkit import DevKit`. Rename constructor calls and use the same private module for exceptions.
2. Keep the existing integration domain, unique IDs and configuration. The demo domains and example environment variable changed, but an existing integration owns its own names. Adopt `DEVKIT_DEMO_DEV=1` only for these demos.
3. Test in a disposable instance before distributing. Restart Core after changing the stable adapter. Remove any obsolete shared package only after confirming that no other integration needs it.

## What the Docker matrix actually verifies

The [coexistence test](../tests/core/test_coexistence.py) starts two different domains in both orders. One pair uses the current runtime and the unmodified Python package from the [0.1.0 source tree](https://github.com/julienld/ha-devkit/tree/v0.1.0/src/ha_reloadkit), with its original class name handled by the adapter. The other uses two builds of the current runtime with different version and protocol markers. Protocol 2 is a synthetic test fixture. The release advertises protocol 1. The coexistence tests also load an unrelated global package to catch absolute-import mistakes. The individual sensor and LLM examples run with no global DevKit package.

The test checks concurrent swaps, a failing candidate, automatic recovery, explicit rollback, independent subscriptions, task identities and unload. The [LLM API scenario](../tests/core/test_assist.py) exercises the real Home Assistant tool interfaces without an external model.
