# Security and recovery

Treat access to Python files under the logic folder as access to execute arbitrary code inside Home Assistant. Python code can reach Core's credentials, network, state and services. A digest identifies content. It cannot establish who wrote it.

* Use a disposable Core without real devices, credentials or home backups. Restrict access to the development network and the whole source tree, including its parents.
* Never enable automatic reloading on unreviewed branches or on input from an untrusted client. Review changes before invoking them. Keep file transport separate from the runtime.
* Development actions are opt-in. They require an authenticated administrator context. An administrator can still delegate their own privileges to a client. A session capable of both editing and reloading Python is especially sensitive.
* The example HTTP route requires an administrator and appears only when the demo development flag is enabled. Keep handler names fixed in trusted adapter code.
* Snapshots reject links inside the package and compile source directly. They assume a trusted writer and a stable directory while reading. They offer no isolation against malicious Python, concurrent filesystem attacks or Denial of Service.

If the service reports incomplete recovery, stop sending actions. Inspect Core's logs, restore a reviewed copy of the files externally, and restart the disposable instance. If the code is suspect, discard the instance and rotate affected credentials. A rollback changes memory only. It cannot reverse persistent writes, remote API calls or commands sent to a device.

Report sensitive problems through [GitHub private vulnerability reporting](https://github.com/julienld/ha-reloadkit/security/advisories/new). Remove credentials, log tokens and private paths from reproductions.
