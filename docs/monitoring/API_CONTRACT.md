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
