# Monitoring API contract

The frontend (Gemini, branch `monitoring-ui`) and the backend (Claude, branch `monitoring-backend`) both build
against this file. Change it only by agreement: edit it on `integration`, and note the change in `STATUS.md`.

Plan: https://claude.ai/artifact/MAJnVVJikR7QKRs4o2qS77

## Rules that already apply to every endpoint

- Session cookie auth, same as the rest of `/api`. Viewers can read everything below; acknowledging alarms,
  editing rules and the OCI settings need `operator`. Logs are open to every signed-in person of the client,
  viewers included (each read is still audited).
- Every non-GET request must send the header `X-Requested-With: pegasus` (`src/api/client.js` already does).
- Times are ISO 8601 UTC strings (`2026-12-01T22:35:00Z`). Percentages are numbers 0–100 with one decimal.
- Errors: HTTP 4xx/5xx with `{"error": "plain sentence"}`.
- A value that has not been collected yet is `null`, never `0`.

## Current usage (Fleet tiles, Monitoring overview)

`GET /api/clients/<cid>/usage`

```json
{
  "hosts": [
    {
      "env": "HRDEV",
      "host": "hrdev-app1",
      "source": "oci",
      "sampled_at": "2026-12-01T22:35:00Z",
      "cpu": 41.2,
      "mem": 63.0,
      "load1": 1.2,
      "disk": [{"mount": "/u01", "used_pct": 72.5}, {"mount": "/", "used_pct": 40.1}],
      "io": {"read_bps": 1843200.0, "write_bps": 524288.0, "read_iops": 42.0, "write_iops": 17.5},
      "net": {"in_bps": 262144.0, "out_bps": 1048576.0},
      "alarms_open": 1
    }
  ]
}
```

`source` is `"oci"` (OCI Monitoring) or `"ssh"` (read by the connector over SSH). Disk is always `"ssh"`.

`io` is disk activity summed over the host's disks; `net` is network traffic summed over its interfaces (loopback
left out). Both are per second over the last minute: `*_bps` in bytes per second, `*_iops` in operations per
second. Either object, or any value in it, is `null` until collected (older connectors don't send `net`).

## History (charts)

`GET /api/clients/<cid>/metrics?host=<host>&metric=<metric>&range=<1h|6h|24h|7d|30d>[&mount=/u01]`

```json
{
  "host": "hrdev-app1",
  "metric": "cpu",
  "range": "6h",
  "step_seconds": 300,
  "points": [{"t": "2026-12-01T16:40:00Z", "avg": 38.0, "max": 52.4}]
}
```

`metric` is one of:

| metric | unit | |
|---|---|---|
| `cpu`, `mem`, `disk` | percent | `disk` takes `mount` |
| `load` | 1-minute load average | |
| `disk_read_bps`, `disk_write_bps` | bytes per second | disk activity |
| `disk_read_iops`, `disk_write_iops` | operations per second | disk activity |
| `net_in_bps`, `net_out_bps` | bytes per second | network traffic |

For a two-line chart (read and write, or in and out) call it once per metric. No alarm rules apply to the
activity and traffic metrics.

Steps: 1h → 60 s, 6h and 24h → 300 s, 7d → 3600 s, 30d → 86400 s. Gaps are left out, not zero-filled.

## Alarms

`GET /api/clients/<cid>/alarms?state=<open|all>` (default `open`)

```json
{
  "alarms": [
    {
      "id": 17,
      "severity": "critical",
      "title": "Disk /u01 at 96%",
      "env": "HRPRD",
      "host": "hrprd-app1",
      "metric": "disk",
      "value": 96.1,
      "threshold": 95,
      "source": "pegasus",
      "state": "open",
      "first_seen": "2026-12-01T21:10:00Z",
      "last_seen": "2026-12-01T22:35:00Z",
      "cleared_at": null,
      "acked_by": null,
      "acked_at": null
    }
  ]
}
```

`severity`: `critical` | `warning`. `source`: `pegasus` (our thresholds) | `oci` (an OCI alarm in FIRING state).

`POST /api/clients/<cid>/alarms/<id>/ack` → `{"ok": true}`

## Alarm rules and SLA targets (Settings)

`GET /api/clients/<cid>/alarm-rules` and `PUT` with the same body:

```json
{
  "rules": [
    {"metric": "cpu", "warn": 85, "crit": null, "for_minutes": 10},
    {"metric": "mem", "warn": 90, "crit": null, "for_minutes": 10},
    {"metric": "disk", "warn": 85, "crit": 95, "for_minutes": 0}
  ],
  "sla": {"prod": 99.9, "nonprod": 99.0}
}
```

## Uptime (environment drawer, Uptime tab)

`GET /api/clients/<cid>/uptime?days=30`

```json
{
  "envs": [
    {
      "env": "HRPRD",
      "tier": "prod",
      "sla": 99.9,
      "uptime_pct": 99.95,
      "days": [{"date": "2026-11-02", "uptime_pct": 100.0}],
      "incidents": [
        {"start": "2026-11-14T03:00:00Z", "end": "2026-11-14T03:20:00Z", "minutes": 20, "reason": "Domain down: APPDOM"}
      ]
    }
  ]
}
```

## Logs (environment drawer, Logs tab)

`GET /api/clients/<cid>/environments/<env>/logs` → `{"logs": [{"id": "appsrv", "label": "Application server log"}]}`

`POST /api/clients/<cid>/environments/<env>/logs` with `{"log": "appsrv", "lines": 200}` → `{"job_id": "…"}`.
Follow the job with the existing `GET /api/jobs/<jid>` (the job console already does). The output is the log text.
`lines` is capped at 1000.

## Data source panel and OCI setup

`GET /api/clients/<cid>/monitoring/source`

```json
{
  "connectors": [
    {"id": "c1", "name": "parker-oci-1", "version_ok": true, "oci_sdk": true, "last_sample": "2026-12-01T22:35:00Z"}
  ],
  "envs": [{"env": "HRPRD", "oci_compartment": "ocid1.compartment.oc1..aaaa", "oci_ok": true}]
}
```

`version_ok: false` means the connector must be updated before monitoring works; show "Update connector".

`PUT /api/clients/<cid>/environments/<env>/oci` with `{"compartment_id": "ocid1.compartment…"}` → `{"ok": true}`
`POST /api/clients/<cid>/environments/<env>/oci/test` → `{"ok": true, "detail": "Read 12 metrics"}` or
`{"ok": false, "detail": "Not authorised: check the IAM policy"}`

## Usage report

`GET /api/clients/<cid>/usage-report?month=2026-11` → `text/csv` with columns
`env,host,cpu_avg,cpu_max,mem_avg,mem_max,disk_max_pct,uptime_pct,disk_read_bps_avg,disk_write_bps_avg,net_in_bps_avg,net_out_bps_avg`
(the last four were added later, at the end, so existing readers keep working).

---

# Added 2026-12-02: priorities 1–3

## P1 · Google sign-in lands in the new app

No new endpoints. Google sign-in already exists (`/api/sso/google/start`, `/api/sso/google/callback`, limited to the
`PEGASUS_GOOGLE_DOMAIN` Workspace, e.g. beastute.com). Changes:

- After a successful callback the server redirects to `/next/` (the new app), not `/`.
- On failure it redirects to `/next/?sso_error=<plain sentence, URL-encoded>`; the sign-in screen shows that sentence
  in an error banner and removes the parameter from the address bar.
- `GET /api/session` (signed out) keeps returning `"google": true` when Google sign-in is configured, and adds
  `"password_signin": "everyone" | "admins"` (from `PEGASUS_PASSWORD_SIGNIN`). When it is `"admins"`, the sign-in
  screen shows **Sign in with Google** as the main button and the password form under a small "Admin sign-in" link.

## P2 · Editable alarm levels and Jira tickets

`GET/PUT /api/clients/<cid>/alarm-rules` gains two fields (the existing `rules` and `sla` are unchanged):

```json
{
  "rules": [{"metric": "cpu", "warn": 85, "crit": null, "for_minutes": 10}],
  "sla": {"prod": 99.9, "nonprod": 99.0},
  "overrides": [
    {"env": "HRPRD", "metric": "cpu", "warn": 80, "crit": 95, "for_minutes": 5}
  ],
  "tickets": {"enabled": true, "severities": ["critical"], "system": "jira"}
}
```

- `rules` are the client's defaults. `overrides` replace a metric's levels for one environment; an environment
  without an override uses the defaults. Validation: 1–100 for percentages, `warn` < `crit` when both are set,
  `for_minutes` 0–120, `env` must exist. Metrics with levels: `cpu`, `mem`, `disk`.
- `tickets.system` is `"jira"` or `"servicenow"` and uses the client's existing ticketing integration (Integrations
  screen). `enabled` is refused with 400 "Connect Jira or ServiceNow first" when none is set up. `severities` is any
  of `"warning"`, `"critical"`.
- `GET` also returns `"ticketing": {"system": "jira", "connected": true, "project": "OPS"}` (read-only) so the screen
  can show whether tickets are possible.

Alarm objects in `GET /api/clients/<cid>/alarms` gain:

```json
"ticket": {"key": "OPS-123", "url": "https://astute.atlassian.net/browse/OPS-123"},
"ticket_error": null
```

`ticket` is `null` until one exists. `ticket_error` is a plain sentence when creating the ticket failed (it is retried
on the next loop). One ticket per alarm: escalation from warning to critical and clearing add a comment to the same
ticket, never a new one.

`POST /api/clients/<cid>/alarms/<id>/ticket` (operator) creates the ticket now for an alarm that has none →
`{"ticket": {...}}`.
Errors: 400 "Connect Jira or ServiceNow first" when no ticketing system is set up, 409 (with the existing `ticket`)
when the alarm already has one, 502 with the ticketing system's error in `error` (also kept in `ticket_error`).
It works whether or not automatic tickets are on.

Notes (backend, 2026-12-02): `overrides` and `tickets` may be left out of a PUT (they keep their saved values), so a
screen that only sends `rules` and `sla` still works. PUT answers with the same object as GET. `tickets.system`
defaults to the client's active ticketing system. Jira alarm tickets are raised as issue type `Task` in the
client's Jira project (labels `pegasus`, `pegasus-alarm`); ServiceNow alarm tickets are incidents. An override with
both `warn` and `crit` empty switches that metric off for the environment.

## P3 · OCI boot and block volume backups (optional feature)

OCI servers only. Off by default. It needs more than read-only access in the tenancy; until the policy allows it,
backups fail with a clear message and nothing else is affected.

`GET /api/clients/<cid>/environments/<env>/backups`

```json
{
  "settings": {"before_patch": false, "include_block": true, "keep_days": 14},
  "oci_hosts": ["hrprdapp01"],
  "last_error": null,
  "backups": [
    {
      "id": 41,
      "host": "hrprdapp01",
      "volume_kind": "boot",
      "volume_name": "hrprdapp01 (Boot Volume)",
      "backup_id": "ocid1.bootvolumebackup.oc1..aaaa",
      "state": "AVAILABLE",
      "reason": "pre-patch",
      "job_id": "j_123",
      "patch_job_id": "j_120",
      "size_gb": 50,
      "created_at": "2026-12-02T23:00:00Z",
      "expires_at": "2026-12-16T23:00:00Z"
    }
  ]
}
```

`volume_kind`: `boot` | `block`. `state`: OCI's own (`REQUEST_RECEIVED`, `CREATING`, `AVAILABLE`, `TERMINATING`,
`TERMINATED`, `FAULTY`). `reason`: `manual` | `pre-patch`. Newest first, last 50.

`PUT /api/clients/<cid>/environments/<env>/backups/settings` (operator) with the `settings` object → `{"ok": true}`.
`keep_days` 1–90.

`POST /api/clients/<cid>/environments/<env>/backups` (operator) with optional `{"hosts": ["hrprdapp01"]}` (default:
every OCI host of the environment) → `{"job_id": "…"}`. Follow it in the job console like any job.

Patching: when `before_patch` is on, OS and middleware patch plans for that environment get a first step
`{"op": "volumes.backup", "title": "Back up boot and block volumes"}` before any change. The patch run waits until
OCI has taken each backup (state `CREATING` or later, which is when the point-in-time copy exists) and stops if any
backup fails. Restores are done in the OCI Console from the listed backup; Pegasus never restores or deletes volumes.
Backups older than `keep_days` that Pegasus made (tagged `pegasus=true`) are deleted by the connector.

Notes (backend, 2026-12-02):

- `oci_hosts` are the environment's servers that OCI Monitoring has matched to an instance in the environment's
  compartment (by display name, as for OCI metrics). With no compartment set, or before the first OCI round, the
  list is empty and `POST .../backups` answers 400 with a sentence. Other errors: 400 for hosts that aren't OCI
  servers, 409 when no connector is new enough (0.14.0) or none has the OCI SDK, 404 for an unknown environment.
- The `PUT .../backups/settings` body may hold any of the three fields; the others keep their values. 400 sentences
  for a non-boolean flag or `keep_days` outside 1-90.
- `last_error` is the last backup run's problem for the environment (e.g. "Not authorised to back up volumes ...
  manage boot-volume-backups ..."), `null` after a run that worked.
- A backup appears in the list when its job (or the patch run it belongs to) finishes; until OCI finishes the upload
  its `state` is `CREATING`, and the monitoring round reads it again each minute (a light, read-only step) until it
  is `AVAILABLE` or `FAULTY`. Backups the connector deleted after `keep_days` turn `TERMINATED`.
- `GET /api/clients/<cid>/patching/preview?environment=<env>&scope=all|<component~key>&reboot=true|false` (viewer)
  returns the steps an apply would run now, `{"environment", "missing": [...], "steps": [{"op", "title",
  "host"}]}`, without queuing anything; with `before_patch` on, the first step is `volumes.backup`. Same 400/404
  answers as apply ("Check patch levels first.").
- If `before_patch` is on and a connector is older than 0.14.0, apply answers 409 asking to update it or turn the
  setting off.

---

# Added 2026-12-03: retiring the old interface

`/` now redirects (302) to `/next/`, keeping the query string, and invite and password-reset links are
`/next/?invite=<token>`. The old page stays at `/classic/` for a short transition, linked from nowhere. The new app
must cover the three things only the old page did. All three endpoints already exist; read `app.py` for exact fields.

1. **Invite and password-reset links.** On load, if the URL has `?invite=<token>`:
   `GET /api/invite?token=<token>` → `{"email", "name"}` (or an error: link expired or used). Show "Welcome, <name>.
   Choose a password for <email>." with password and confirm fields (12 characters or more, must match).
   `POST /api/invite` with `{"token", "password"}`. On success, remove `invite` from the address bar and continue to
   the normal sign-in (email prefilled), which then leads into authenticator setup as today.
2. **Add a customer** (admins). `POST /api/clients` with the fields `app.py` expects (name, short code and so on) →
   the new client; select it afterwards.
3. **Replace a customer's servers from CSV** (admins). `PUT /api/clients/<cid>/inventory` with `{"csv": "<text>"}`
   replaces the client's whole inventory. Show the CSV format the old page showed, a clear warning that it replaces
   everything, and the server's validation errors line by line.
