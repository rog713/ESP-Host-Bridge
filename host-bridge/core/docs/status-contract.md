# Status Contract

This document describes the browser-facing `/api/status` contract.

For the backend integration model that feeds this contract, see:

- `docs/integration-model.md`

Scope:

- This is the Web UI contract, not the internal polling contract.
- It covers the payload shape that `esp_host_bridge/host_ui.js` consumes.
- It is expected to grow additively. Existing keys and meanings should stay stable once relied on by the UI.
- The current implementation builds a normalized runtime metric snapshot first, then renders:
  - USB CDC frames from that metric snapshot
  - browser status metadata from the published runtime state

## Base Runtime Fields

These come from `RunnerManager.status()` and describe process/runtime state.

- `host_name`
- `bridge_version`
- `platform_mode`
- `running`
- `pid`
- `started_at`
- `last_exit`
- `cmd`
- `next_log_id`
- `next_comm_log_id`
- `comm_status`
- `esp_status`
- `last_metrics_at`
- `last_metrics_age_s`
- `last_metrics`
- `last_metrics_line`
- `active_iface`
- `integration_health`
- `metric_history`

## UI Metadata Snapshots

These are derived by `build_browser_status_payload()` from the integration registry and current runtime state.

- `integration_dashboard`
  - integration setup/dashboard labels and grouping metadata
- `monitor_dashboard`
  - grouped monitor cards for the dashboard
- `monitor_details`
  - workload detail section metadata
- `monitor_detail_payloads`
  - normalized detail payloads keyed by detail id

## Stability Rules

- The browser should read these top-level keys directly rather than rebuilding the same structures client-side.
- New integrations should add metadata through the registry snapshots before any browser-specific branching is introduced.
- Payload changes should be additive when possible.
- If a breaking shape change is required, update:
  - this document
  - `tests/test_status_contract.py`
  - any affected browser code in `esp_host_bridge/host_ui.js`

## USB CDC Note

The USB CDC metrics line is intentionally not part of this contract.

The current ESP firmware negotiates the `HB1` protocol by sending a `VIEW` frame. After negotiation, Host Bridge rotates four frame types:

- `HELLO`: session, host IP, and power state
- `SYS`: host telemetry and availability flags
- `WORK`: Docker/add-on and VM/integration workload data
- `SVCS`: service-level power state

Before that handshake, Host Bridge retains the compact legacy system, disk, Docker/add-on, and VM/integration lines for compatibility. Both paths are pinned by `tests/test_usb_payload_contract.py`.
