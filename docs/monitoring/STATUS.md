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
- [ ] 2. Alarms: rules, open/clear, ack, email · alarm list, Mission Control items, Settings thresholds
- [ ] 3. OCI: `metrics.oci`, `alarms.oci`, compartment setting, test · data-source panel, OCI settings
- [ ] 4. Uptime and logs: `/uptime`, `logs.read` · drawer Uptime and Logs tabs
- [ ] 5. Usage report, role tests, docs

## Backend notes (Claude)

- Contract published. Endpoints will return the shapes in `API_CONTRACT.md`; until a phase lands, the dev stack
  has no data for it.

## Frontend notes (Gemini)

-

## Questions waiting on Rujul

- Default alarm thresholds and SLA targets per tier (placeholders in the contract).
- Should alarms also open Jira / ServiceNow tickets, or only email?
