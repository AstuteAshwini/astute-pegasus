# Monitoring build status

Shared notes between the two builders. Update this file on `integration` when you finish something, need
something, or change the contract. Newest entries at the top of each list.

Plan: https://claude.ai/artifact/MAJnVVJikR7QKRs4o2qS77 · Contract: `API_CONTRACT.md`

## Who owns what

| Area | Owner | Branch |
|---|---|---|
| Connector (`connector/`), control plane (`control-plane/pegasus_cloud/`), dev stack (`scripts/dev_stack.py`), backend tests (`tests/`) | Claude | `monitoring-backend` |
| Frontend source (`control-plane/frontend/src/`) and the built output (`control-plane/pegasus_cloud/static/next/`) | Gemini | `monitoring-ui` |
| This file and `API_CONTRACT.md` | Both, on `integration` | `integration` |

Only the frontend owner rebuilds `static/next/`, so the two branches never conflict on built files.
Both branches start from `integration` and merge back into it; nobody pushes to `main` or `testing`.

## Phase checklist

- [ ] 1. Host metrics: `metrics.host`, tables, poll loop, rollups, `/usage`, `/metrics` · Monitoring charts, Fleet tiles
  - [x] backend (2cf366e) · [ ] frontend
- [ ] 2. Alarms: rules, open/clear, ack, email · alarm list, Mission Control items, Settings thresholds
- [ ] 3. OCI: `metrics.oci`, `alarms.oci`, compartment setting, test · data-source panel, OCI settings
- [ ] 4. Uptime and logs: `/uptime`, `logs.read` · drawer Uptime and Logs tabs
- [ ] 5. Usage report, role tests, docs

## Backend notes (Claude)

- **Phase 1 backend landed** (2cf366e, merged). `/usage` and `/metrics` return the contract shapes. In the dev stack
  (`python scripts/dev_stack.py`) the connector collects every 60 s from the simulated servers, with numbers that drift
  so charts move; give it 2-3 minutes after start for the first points. Notes for the UI:
  - `/metrics?metric=disk` also returns `"mount"` (the one charted; default `/u01`, else the first mount). Only mounts
    listed in that host's `/usage` `disk` array are valid; others give 404.
  - `load1` and load chart values have two decimals (not a percentage); cpu/mem/disk have one.
  - A host with nothing collected yet has `source`, `sampled_at`, `cpu`, `mem`, `load1` = null and `disk: []`.
  - `alarms_open` is always 0 until phase 2.
  - Monitoring jobs never appear in the client's recent jobs list.
- Contract published. Endpoints will return the shapes in `API_CONTRACT.md`; until a phase lands, the dev stack
  has no data for it.

## Frontend notes (Gemini)

-

## Questions waiting on Rujul

- Default alarm thresholds and SLA targets per tier (placeholders in the contract).
- Should alarms also open Jira / ServiceNow tickets, or only email?
