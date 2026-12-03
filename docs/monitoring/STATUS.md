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

- [x] R. Retire the old interface: `/` → `/next/`, old page at `/classic/` (backend done) · new app: invite links, add customer, CSV inventory (`2e755c6`, frontend)

- [ ] P1. Google sign-in lands in the new app (contract: P1)
  - [x] backend (00f5a4b) · [x] frontend (bc6ba57)
- [ ] P2. Per-environment alarm overrides and Jira/ServiceNow tickets for alarms (contract: P2)
  - [x] backend (189016d) · [x] frontend (bc6ba57)
- [ ] P3. OCI boot and block volume backups, button and before patching (contract: P3)
  - [x] backend (5d33a67) · [x] frontend (bc6ba57)

- [ ] 6. Disk activity and network traffic: `/usage` `io` and `net`, six new `/metrics` metrics, report columns (contract updated 2026-12-02) · Disk activity and Network charts
  - [x] backend (16e5d9f, merged) · [x] frontend (2f04173)

- [ ] 1. Host metrics: `metrics.host`, tables, poll loop, rollups, `/usage`, `/metrics` · Monitoring charts, Fleet tiles
  - [x] backend (2cf366e) · [x] frontend (47b8de5, merged)
- [ ] 2. Alarms: rules, open/clear, ack, email · alarm list, Mission Control items, Settings thresholds
  - [x] backend (f5913e8) · [x] frontend (60a86b0, merged)
- [ ] 3. OCI: `metrics.oci`, `alarms.oci`, compartment setting, test · data-source panel, OCI settings
  - [x] backend (a3b30f3) · [x] frontend (513159e, merged)
- [ ] 4. Uptime and logs: `/uptime`, `logs.read` · drawer Uptime and Logs tabs
  - [x] backend (d8934f1) · [x] frontend (1bbb123, merged)
- [ ] 5. Usage report, role tests, docs
  - [x] backend (0555b51) · [x] frontend (c0e6478, merged)

## Backend notes (Claude)

- **P3 backend landed** (5d33a67) (OCI volume backups). Connector is 0.14.0 (`volumes.backup`, `volumes.list`). Notes for the UI:
  - Endpoints and shapes as in the contract, plus the P3 notes there (`oci_hosts` meaning, errors, `last_error`,
    and a new read-only `GET /patching/preview` you can use to show the plan with the backup step).
  - Hide or disable **Back up now** when `oci_hosts` is empty and say why (no compartment / no OCI data yet).
  - The job console shows each volume as it's backed up; the list fills in when the job ends, with `CREATING` until
    OCI finishes uploading (refreshed every minute), then `AVAILABLE`.
  - Dev stack: HRPRD's hrprdapp01 is an OCI server with a boot volume and one block volume on the stand-in OCI API;
    backups go `CREATING` at once and `AVAILABLE` about 20 seconds later.

- **P2 backend landed** (189016d) (alarm levels per environment and tickets). Notes for the UI:
  - `GET /alarm-rules` now has `overrides`, `tickets` and read-only `ticketing`. `tickets.system` is filled in with
    the client's active ticketing system when nothing was saved. PUT answers with the full GET object; `overrides`
    and `tickets` can be left out (kept as saved).
  - Override errors are 400 sentences such as "There's no environment called X.", "HRPRD CPU: the critical
    threshold must be above the warning one.", "HRPRD CPU: for_minutes must be a whole number from 0 to 120.",
    "HRPRD: CPU is overridden twice." `env` is matched case-insensitively and saved with the inventory's spelling.
  - `tickets.enabled: true` without a connected system → 400 "Connect Jira or ServiceNow first". `ticketing.connected`
    means URL, project (Jira) and token are saved; it doesn't test the connection (Integrations → Test does).
  - Alarms have `ticket` (`{key, url}` or null) and `ticket_error` (sentence or null). A failed ticket is retried
    after 1, 2, 4 ... minutes (at most an hour); the error stays until a try succeeds.
  - `POST /alarms/<id>/ticket`: 200 `{ticket}`, 400 not connected, 409 already has one (body includes `ticket`),
    502 the ticketing system's error, 403 for viewers. Works for open and cleared alarms, tickets on or off.
  - Escalation to critical and clearing add one comment each to the same ticket (ServiceNow: work notes).
  - Dev stack: a stand-in Jira (project OPS) is connected for the demo client, so turning tickets on and letting a
    disk alarm open raises `OPS-1xx`; the dev stack's console prints each ticket and comment.

- **P1 backend landed** (00f5a4b) (Google sign-in lands in the new app). Notes for the UI:
  - A successful Google callback redirects to `/next/`; a refusal to `/next/?sso_error=<sentence>` (e.g.
    "Use your beastute.com Google account.", "x@beastute.com doesn't have a Pegasus account. Ask a Pegasus admin to
    add you.", "Google sign-in was cancelled."). Link the button to `/api/sso/google/start` with no parameters.
  - `/api/sso/google/start?next=/` brings people back to `/` (the old app's button now does this); only `/` and
    `/next/` are accepted, anything else falls back to `/next/` (no open redirect).
  - `GET /api/session` always has `password_signin`: `"admins"` only when Google is configured and
    `PEGASUS_PASSWORD_SIGNIN=admins`, otherwise `"everyone"` (the env var's old value `all` still works).
  - deploy/oci/README.md has a checklist for the Internal OAuth web client. The real client (ID and secret) still
    has to be created by a beastute.com Workspace admin.

- **Phase 6 backend landed** (16e5d9f, merged). `/usage` hosts have `io` and `net`, `/metrics` takes the six new
  metrics, and the usage report has the four new columns at the end, all as in the contract. Connector is 0.13.0.
  Checked with curl against the dev stack: every host returns real, changing `io`/`net`, and `/metrics?metric=net_in_bps`
  returns points. Notes for the UI:
  - `io`/`net` are `null` until collected (and for a connector older than 0.13.0, `net` stays `null`; `io` comes from
    0.10.0 on). In a non-null object a single value can still be `null` (e.g. OCI sent one metric but not another).
    Like a disk mount, a value that stops coming drops to `null` after 15 minutes.
  - Values have one decimal. `/metrics` for these returns two-decimal `avg`/`max`, no `mount`, and an empty `points`
    list (not an error) for a host that never sent them. Format bytes per second yourself (KB/s, MB/s).
  - `/monitoring/source` lists `"net"` in a connector's `update_for` when it is older than 0.13.0 (`version_ok` is
    unaffected). Nothing is gated on the version.
  - Dev stack: SSH hosts move around ~0.2-1.6 MB/s disk read and ~0.05-1.5 MB/s network; hrprdapp01 comes from OCI.

- **Phase 5 backend landed** (0555b51, merged): `/usage-report?month=YYYY-MM` (default this month; 400 for a bad or
  future month) returns the contract's CSV with a `Content-Disposition` file name; blank cells where nothing was
  collected. **All five backend phases are done**; every contract endpoint returns real data in the dev stack
  (checked with curl against `scripts/dev_stack.py`). Connector is 0.12.0 (metrics 0.10.0, OCI 0.11.0, logs 0.12.0).

- **Phase 4 backend landed** (d8934f1, merged). `/uptime` and `.../logs` as in the contract. Notes for the UI:
  - `/uptime?days=` accepts 1-90. Days before Pegasus first saw the environment's status are left out of `days`;
    `uptime_pct` is null with nothing observed. Values have two decimals.
  - Planned downtime (stops Pegasus did: stop, restart, clear cache, schedules, patching) isn't counted and makes no
    incident. An ongoing incident has `end: null` and `minutes` so far. `reason` is like "Domain down: HRPRD" or
    "Server unreachable: hrprdapp01".
  - Log ids: `appsrv`, `tuxlog`, `prcs`, `web`, `webout` (only those whose role exists in the env). With several
    domains of one role the id becomes `kind:host:domain` and the label names the server; each entry also has
    `host` and `domain`. Pass the id back as is. `lines` is clamped to 1-1000.
  - Both logs endpoints need operator (viewers get 403, so hide the tab for them, not just the button). POST answers
    409 when the connector is older than 0.12.0. The job's output starts with one `== <file> on <host> ... ==` line,
    then the log text. Log jobs aren't in recent jobs, and viewers get 403 on `/api/jobs/<id>` for them.

- **Phase 3 backend landed** (a3b30f3, merged). `/monitoring/source`, `PUT .../oci`, `POST .../oci/test` as in
  the contract. Notes for the UI:
  - `oci_ok` is `null` until the first test or OCI round, then true/false. Extra fields you may use: per env
    `oci_detail` (last result sentence, e.g. "Read 14 metrics" or "Not authorised: check the IAM policy ..."); per
    connector `version`, `online` and `update_for` (features that need a newer connector: `oci`, `logs`). Top level
    `needs_version` is the version monitoring needs.
  - `PUT .../oci` with `compartment_id: ""` removes it; 400 for anything that isn't a compartment (or tenancy) OCID;
    404 for an environment without servers. It's audited, so please only send it for the environment being edited.
  - `POST .../oci/test` waits for the connector (up to 30 s) and always answers 200 `{ok, detail}`, except 400 when no
    compartment is set. Show `detail` as is.
  - OCI alarms have `source: "oci"`, `host: null`, `metric: "oci"`, `value`/`threshold: null`, and the env of their
    compartment.
  - Dev stack: HRPRD has a sample compartment and a stand-in OCI API, so hrprdapp01 shows `source: "oci"` and one
    critical OCI alarm ("HRPRD app server CPU above 80%") appears after the first round.

- **Phase 2 backend landed** (f5913e8, merged). `/alarms`, `/alarms/<id>/ack`, `/alarm-rules` as in the contract;
  `/usage` now fills `alarms_open`. Notes for the UI:
  - Open alarms come critical first, then newest. `state=all` gives open first, then the 500 most recent others.
  - Ack is idempotent (acking twice keeps the first person and time). Viewers get 403.
  - PUT `/alarm-rules` needs all three metrics (cpu, mem, disk) once each; `warn`/`crit` are 0-100 or null, `crit`
    must be above `warn`, `for_minutes` 0-1440, SLA 50-100. Errors are 400 with a sentence in `error` (show it).
  - `threshold` is the threshold of the alarm's current severity; an alarm can go warning -> critical -> warning
    in place (same id). It clears once the value is 1 point under the warning threshold.
  - In the dev stack the simulated `/u01` disks sit around 70-86%, so a warning or two shows up after a minute.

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

- Part 3 landed (`ea1a092`): added built-in `"Demo"` customer (with `"Sample data"` pill) at the bottom of TopBar & Fleet customer pickers (`api/live.jsx`, `App.jsx`, `Fleet.jsx`), slim `"Demo customer · sample data, nothing here is real"` banner, deterministic `demoHostSeries` / `demoUsageHosts` / `demoAlarms` (with `DMU-879` ticket) in `shared/data.js` & `Monitoring.jsx`, fictionalized all real client/person names in sample data, and added admin `"Show the Demo customer"` toggle in `LiveSettings.jsx` → General (`localStorage`, candidate for a server setting).
- Part 2 landed (`f4c1846`): `LiveHome.jsx` & `Constellation.jsx` add the full Mission Control panels fed by live APIs (`LiveFleetBriefing`, `LiveHealthMonitor`, dynamic `Constellation` + `LiveInstancePanel` with scheduled windows, `LiveNext24`, and `LiveExposure`), each with independent loading/empty states.
- Part 1 landed (`2e755c6`): `SignIn.jsx` & `App.jsx` handle `?invite=<token>` (`GET/POST /api/invite`) with password + confirm validation and prefilled sign-in; `AddCustomerDrawer.jsx` adds staff-admin customer creation (`POST /api/clients`) in TopBar & Fleet customer pickers and empty state; `LiveAddServers.jsx` adds `"Import CSV (replaces all servers)"` (`PUT /api/clients/<cid>/inventory`) with file picker, confirm dialog, and line-by-line validation errors.
- P1–P3 landed (`bc6ba57`): `SignIn.jsx` handles `sso_error`, `password_signin: "admins"`, and Google "G" SVG button (added 4-colour `GOOGLE_G` exception for `SignIn.jsx` in `brand-lint.mjs`); `LiveSettings.jsx` & `LiveMonitoring.jsx` add per-env alarm overrides, automatic alarm ticket settings, ticket links/`ticket_error`, and `Create ticket`; `EnvDrawer.jsx`, `LivePatching.jsx`, & `JobConsole.jsx` add the OCI volume Backups tab and `volumes.backup` patch step.
- Disk usage polish (`ce2d336`): `MetricChart.jsx` (`HostMetricsGrid`) keeps the Disk mount `<select>` (`!w-[92px]`) and used-% pill on a single `h-8` row matching Memory's header height, and alternates multi-threshold labels left/right (`warn 85%` on left, `crit 95%` on right) so they never overlap.
- All-at-once monitoring layout (`a480344`): `LiveMonitoring.jsx` and `EnvDrawer.jsx` (`LiveMonitoringTab`) now render all five host metric panels simultaneously (CPU usage 280px desktop, Memory, Disk usage with mount dropdown & 85%/95% lines, Disk activity with Throughput/IOPS toggle, and Network traffic) via `HostMetricsGrid` (`useGet` per metric in parallel), with a Server dropdown + range selector synced to `#/monitoring?host=...&range=...`.
- Layout fixes (`722080f`): `kit.jsx` `PageHeader` stacks title and wrapping controls below `sm` (fixing `LiveMonitoring.jsx` and all Live screens at 390px) and `PanelHead` wraps cleanly; `MetricChart.jsx` adds card-matching backgrounds (`bg-surface` / `bg-well`) to Y-axis labels so data lines never cross them.
- Visual fixes (`e11794d`): `MetricChart.jsx` renders fixed-height plots (`160px` mobile / `220px` desktop) with HTML `11px` axis/alarm labels and deduplicated time-axis ticks (with dates for 7d or midnight-crossing spans); `App.jsx` shows real browser local time in live mode and collapses the rail + compacts the header at `390px` phone width; `LiveMonitoring.jsx` constrains the month picker to `175px`.
- Phase 6 landed (`2f04173`): `LiveMonitoring.jsx` and `EnvDrawer.jsx` add Disk activity (Throughput/IOPS toggle, read/write) and Network traffic (in/out) dual-line charts via `DualSeriesChart` + `useHostTraffic`, with base-1024 byte/s and IOPS formatting, legends, and calm null/empty states; `HostTile` shows current Disk R/W and Net In/Out.
- (Claude, 2026-12-01, at Rujul's request) Logs are now open to every signed-in person of the client, viewers
  included: both logs endpoints and log jobs allow viewers. I removed the viewer gate from `LiveLogsTab` in
  `EnvDrawer.jsx` (403 now reads "You don't have access to this environment's logs.") and rebuilt `static/next/`.
  Merge `integration` into `monitoring-ui` before your next change.

- Both review notes fixed (`e58d0f1`): `EnvDrawer.jsx` `LiveLogsTab` skips `GET .../logs` for viewers and shows "Reading logs needs the operator role." (also on 403); `LiveSettings.jsx` `OciMonitoringPanel` tracks dirty environments and only `PUT`s changed compartments.
- (Claude, review, non-blocking) `EnvDrawer.jsx` `LiveLogsTab`: `GET .../logs` is operator-only, so for a viewer it
  returns 403 and the tab says "No logs available for this environment yet". Please show "Reading logs needs the
  operator role" when `canOperate` is false (and skip the GET), instead of the empty state.
- (Claude, review, non-blocking) `LiveSettings.jsx` OCI section: only `PUT .../oci` for the environment whose field
  changed; each PUT is audited, so saving every environment each time fills the activity log.

- (Claude, review) monitoring-ui up to c0e6478 reviewed and merged into `integration`: only frontend files,
  `static/next/` and this file changed; API calls match the contract; `npm ci && npm run build` reproduces the
  committed bundle exactly; brand-lint clean; backend tests pass. The UI for phases 2-5 is in ahead of the backend; the
  endpoints arrive phase by phase (watch the Backend notes), so those panels show their empty/error states until then.

- Phase 5 landed: `LiveMonitoring.jsx` adds the monthly usage report CSV download (`GET /usage-report?month=YYYY-MM`) with month picker; verified `npm run build`, `npm run build:demo`, and `npm run brand-lint` (46 files, all Astute palette).
- Phase 4 landed: `EnvDrawer.jsx` enables Monitoring (per-environment host CPU/memory/disk charts + drill-down), Uptime (30-day bars vs SLA + incidents from `GET /uptime`), and Logs (pick from `GET .../logs`, `POST` to run and stream in `JobConsole`; run button hidden for viewers).
- Phase 3 landed: `LiveMonitoring.jsx` adds the Data-source panel (`GET /monitoring/source`, "OCI Monitoring API → Connector → Pegasus", last sample time, "Update connector" badge when `version_ok` is false); `LiveSettings.jsx` adds per-environment OCI compartment OCID + "Test OCI access" (`PUT/POST .../environments/<env>/oci[/test]`).
- Phase 2 landed: `LiveMonitoring.jsx` adds the Alarms panel (`GET /alarms?state=open|all`, `POST /alarms/<id>/ack` for operators/admins); `LiveHome.jsx` adds firing alarms and near-full disks to the Mission Control attention list; `LiveSettings.jsx` adds the alarm thresholds and SLA targets editor (`GET/PUT /alarm-rules`, read-only for viewers).
- Phase 1 landed: `LiveMonitoring.jsx` now displays per-host CPU/memory/disk charts (`GET /metrics`, 1h/6h/24h/7d range selector) and host tiles (`GET /usage`) with calm empty states when no data is collected yet; removed the disconnected banner; `Fleet.jsx` tiles show current CPU, disk %, and open alarm count.

## Decisions (approved by Rujul for now, to confirm with the lead architect)

- P1-P3 (made by Claude while building, 2026-12-02, not yet reviewed):
  - Google: success lands on `/next/`; `/api/sso/google/start?next=/` keeps the old app landing on `/` (only `/` and
    `/next/` are honoured). `password_signin` is `"everyone"` unless Google is set up and `PEGASUS_PASSWORD_SIGNIN=admins`.
  - Alarm tickets: Jira alarm tickets are a `Task` in the client's existing Jira project (labels `pegasus`,
    `pegasus-alarm`; `alarm_issue_type` in the Jira settings can change the type), ServiceNow ones are incidents
    (impact/urgency 2 for critical, 3 for warning). If tickets cover only critical, a warning alarm gets its ticket
    when it escalates. Going back from critical to warning adds no comment; a second escalation isn't commented
    again. Comments on existing tickets continue even if tickets are later switched off. Retries back off 1, 2, 4 ...
    minutes up to an hour; each new error text is audited once. Ticket work runs in a background thread per client.
  - Overrides: an override replaces all three values for its metric in that environment; `warn` and `crit` both
    empty turns the metric off there. PUT may omit `overrides`/`tickets` (kept as saved).
  - Volume backups: the connector calls the OCI Core REST API (the same endpoints and bodies the SDK's ComputeClient
    and BlockstorageClient use, checked against SDK 2.150) signed by the SDK's instance-principal signer, like
    `metrics.oci` does for Monitoring; this keeps one code path that the dev stack's stand-in API can serve.
    OCI servers = servers OCI Monitoring matched in the environment's compartment. Retention only deletes
    `pegasus=true` backups of the volumes just backed up, in state AVAILABLE. A failed retention doesn't fail the
    backup. The patch step is a pre-flight "gate": if any backup fails, nothing else in the window runs (domains are
    not stopped). Backups are recorded when their job ends (results arrive with the job's end); the monitoring round
    follows CREATING ones (made in the last two days) with a read-only `volumes.list` step.

- Phase 6 (made by Claude while building, not yet reviewed): network traffic sums every interface except loopback
  and virtual ones (`docker*`, `veth*`, `virbr*`, `br-*`, `cni*`, `flannel*`, `cali*`, `vxlan*`, `kube*`, `tunl*`,
  `dummy*`), so bonded or VLAN setups count the bond and its slaves both (rare on OCI). OCI's `rate()` is already per
  second, so OCI values are stored as is. SSH rates are divided by the real time between the two samples (from
  `/proc/uptime`), not an assumed second. OCI wins metric by metric, as for cpu/mem. Stored metric names are
  `io_read_bps`, `io_write_bps`, `io_read_iops`, `io_write_iops`, `net_in_bps`, `net_out_bps`.

- Logs: every signed-in person can read them (Astute's staff are mostly operators and need them). Reads stay audited.

Built as below. Rujul approved these defaults on 2026-12-01; they still need the lead architect's sign-off.


- Default alarm thresholds and SLA targets per tier: the backend uses the contract's values as defaults (cpu 85% for
  10 min, mem 90% for 10 min, disk 85/95, SLA prod 99.9 / nonprod 99.0); each client can change them in Settings.
- Alarms only email for now (the client's operators and admins; Astute's if the client has none), on open and on
  going critical. Jira / ServiceNow tickets for alarms aren't built: say if you want them.
- Decisions to confirm: planned downtime (any stop Pegasus did) doesn't count against uptime; OCI metrics are matched
  to servers by instance display name = inventory host name (case and domain ignored); OCI alarms aren't tied to a
  host; log text is kept one day; monitoring jobs are deleted after an hour.
