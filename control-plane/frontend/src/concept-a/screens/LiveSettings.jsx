// Settings on live data. Per customer (switch customer in the top bar):
//   GET/PUT /api/clients/<cid>/patch-settings     staging folder, servers at once, backups kept, time zone, cadence, CPU targets
//   PUT     /api/clients/<cid>/oci-console        OCI tenancy and region (for "Open OCI Console")
//   PUT     /api/clients/<cid>/environments/<env>/start-order   custom start order and manual follow-up steps
// For everyone (Astute staff admins):
//   GET/PUT /api/mail, POST /api/mail/test        email for sign-in links and password resets
// Ticketing (Jira / ServiceNow) is under Integrations.
import { useEffect, useState } from "react";
import { Settings2, HardDrive, Target, Cloud, ListOrdered, Mail, Plus, Trash2, Check, Loader2, Send, BellRing } from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { Panel, PanelHead, Button, PageHeader, Field, inputCls, Segmented, Toggle, Pill, TierTag } from "../kit.jsx";
import { get, put, post } from "../../api/client.js";
import { useLive } from "../../api/live.jsx";
import { useShell } from "../App.jsx";
import { useClient, useGet, useNotice, Loading, NoClient, Banner } from "../liveKit.jsx";

const ZONES = (() => { try { return Intl.supportedValuesOf("timeZone"); } catch { return ["UTC", "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"]; } })();
const COMP = { jdk: "JDK", weblogic: "WebLogic", dbclient: "Oracle Database Client", tuxedo: "Tuxedo" };
const ROLE = { app: "App server", prcs: "Process scheduler", web: "Web (PIA)" };

export default function LiveSettings() {
  const { client, loading } = useClient();
  if (!client) return <NoClient eyebrow={<><Settings2 className="size-3.5" />Settings</>} title="Settings" loading={loading} />;
  return <ClientSettings key={client.id} client={client} />;
}

function ClientSettings({ client }) {
  const cid = client.id;
  const { me, showDemo, setShowDemo } = useLive();
  const canEdit = me?.roleId !== "viewer";
  const isAdmin = me?.roleId === "admin";
  const ps = useGet(`/api/clients/${cid}/patch-settings`);
  const [alarmRules, setAlarmRules] = useState(null);
  const [alarmRulesLoading, setAlarmRulesLoading] = useState(true);
  useEffect(() => {
    let stop = false;
    setAlarmRulesLoading(true);
    get(`/api/clients/${cid}/alarm-rules`)
      .then((d) => { if (!stop) setAlarmRules(d); })
      .catch(() => { if (!stop) setAlarmRules(null); })
      .finally(() => { if (!stop) setAlarmRulesLoading(false); });
    return () => { stop = true; };
  }, [cid]);
  const { run, view } = useNotice();
  return (
    <div className="@container">
      <PageHeader eyebrow={<><Settings2 className="size-3.5" />Settings · {client.name}</>} title="Settings"
        sub={`How Pegasus works for ${client.name}: patching, monitoring alarms, the OCI Console link and start order. Email is shared by every customer. Jira and ServiceNow are under Integrations.`} />
      {ps.error && <Banner tone="error">{ps.error}</Banner>}
      {view}
      <div className="grid grid-cols-1 gap-5 @6xl:grid-cols-2">
        {ps.loading ? <Panel><Loading /></Panel> : ps.data && <PatchPanel cid={cid} s={ps.data} run={run} onSaved={ps.setData} />}
        <OciPanel client={client} run={run} />
        <div className="@6xl:col-span-2">
          <AlarmRulesPanel cid={cid} client={client} data={alarmRules} loading={alarmRulesLoading} canEdit={canEdit} run={run} onSaved={setAlarmRules} />
        </div>
        <div className="@6xl:col-span-2">
          <OciMonitoringPanel client={client} canEdit={canEdit} run={run} />
        </div>
        {ps.data && <div className="@6xl:col-span-2"><TargetsPanel cid={cid} s={ps.data} run={run} onSaved={ps.setData} /></div>}
        <div className="@6xl:col-span-2"><StartOrderPanel client={client} run={run} /></div>
        <div className="@6xl:col-span-2"><MailPanel run={run} /></div>
        {isAdmin && (
          <div className="@6xl:col-span-2">
            <Panel>
              <PanelHead icon={Settings2} title="General" meta="Browser preferences for this workspace" />
              <div className="px-5 pb-5">
                <Toggle
                  on={showDemo}
                  onChange={setShowDemo}
                  label="Show the Demo customer"
                  hint="Adds a sample-data Demo customer at the bottom of the customer picker. Stored in this browser."
                />
              </div>
            </Panel>
          </div>
        )}
      </div>
    </div>
  );
}

function SaveRow({ busy, onSave, children }) {
  return <div className="flex items-center gap-3 pt-2">{children}<Button variant="primary" className="ml-auto" icon={busy ? Loader2 : Check} disabled={busy} onClick={onSave}>Save</Button></div>;
}

function useSaver(run) {
  const [busy, setBusy] = useState(false);
  return [busy, async (fn, ok) => { setBusy(true); const r = await run(fn, ok); setBusy(false); return r; }];
}

function PatchPanel({ cid, s, run, onSaved }) {
  const [f, setF] = useState({ staging_root: s.staging_root, parallel: s.parallel, keep_backups: s.keep_backups, time_zone: s.time_zone, cadence: s.cadence });
  const [busy, save] = useSaver(run);
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e?.target ? e.target.value : e }));
  return (
    <Panel>
      <PanelHead icon={HardDrive} title="Patching" />
      <div className="space-y-4 px-5 pb-5">
        <Field label="Staging folder on each server" hint="Downloads are copied here before an apply. A dedicated folder, e.g. /u01/app/oracle/staging/cpu."><input className={cx(inputCls, "font-mono text-[12.5px]")} value={f.staging_root} onChange={set("staging_root")} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Servers at once" hint={s.parallel_ready ? "During downloads and applies (1–10)." : "Needs every connector on 0.7 or later."}><input type="number" min={1} max={10} disabled={!s.parallel_ready} className={inputCls} value={f.parallel} onChange={set("parallel")} /></Field>
          <Field label="Backups kept per home" hint="After a successful apply. 0 keeps them all."><input type="number" min={0} max={20} className={inputCls} value={f.keep_backups} onChange={set("keep_backups")} /></Field>
        </div>
        <Field label="Time zone" hint="Used for change windows and shown on tickets."><select className={inputCls} value={f.time_zone} onChange={set("time_zone")}><option value="" className="bg-raised">Not set</option>{ZONES.map((z) => <option key={z} className="bg-raised">{z}</option>)}</select></Field>
        <div>
          <div className="mb-1.5 text-[12px] font-medium text-muted">Releases this client takes</div>
          <Segmented layoutId="set-cadence" value={f.cadence} onChange={set("cadence")} options={[{ value: "monthly", label: "Every release (monthly)" }, { value: "quarterly", label: "Quarterly CPUs only" }]} />
        </div>
        <SaveRow busy={busy} onSave={() => save(async () => onSaved(await put(`/api/clients/${cid}/patch-settings`, { ...f, parallel: Number(f.parallel), keep_backups: Number(f.keep_backups) })), "Patching settings saved.")} />
      </div>
    </Panel>
  );
}

function OciPanel({ client, run }) {
  const { refresh } = useLive();
  const [f, setF] = useState({ tenancy: "", region: client.region || "" });
  const [busy, save] = useSaver(run);
  useEffect(() => { if (client.ociUrl) { const u = new URL(client.ociUrl); setF({ tenancy: u.searchParams.get("tenant") || "", region: u.searchParams.get("region") || "" }); } }, [client.id]);
  return (
    <Panel>
      <PanelHead icon={Cloud} title="OCI Console" meta="For the Open OCI Console button" />
      <div className="space-y-4 px-5 pb-5">
        <Field label="Tenancy name" hint="As it appears in the OCI Console sign-in. Leave empty to hide the button."><input className={inputCls} value={f.tenancy} onChange={(e) => setF((x) => ({ ...x, tenancy: e.target.value }))} /></Field>
        <Field label="Home region" hint="e.g. us-ashburn-1"><input className={inputCls} value={f.region} onChange={(e) => setF((x) => ({ ...x, region: e.target.value }))} /></Field>
        <SaveRow busy={busy} onSave={() => save(async () => { await put(`/api/clients/${client.id}/oci-console`, f); refresh(); }, f.tenancy ? "OCI Console link saved." : "OCI Console link removed.")}>
          {client.ociUrl && <a href={client.ociUrl} target="_blank" rel="noopener" className="text-[12px] text-accent hover:underline">Open the current link</a>}
        </SaveRow>
      </div>
    </Panel>
  );
}

function OciMonitoringPanel({ client, canEdit, run }) {
  const cid = client.id;
  const [source, setSource] = useState(null);
  const [loading, setLoading] = useState(true);
  const [compartments, setCompartments] = useState({});
  const [savedCompartments, setSavedCompartments] = useState({});
  const [savingEnv, setSavingEnv] = useState(null);
  const [testingEnv, setTestingEnv] = useState(null);
  const [testResult, setTestResult] = useState({});

  const loadSource = () => {
    setLoading(true);
    get(`/api/clients/${cid}/monitoring/source`)
      .then((d) => {
        setSource(d);
        const map = {};
        for (const e of d?.envs || []) map[e.env] = e.oci_compartment || "";
        setCompartments(map);
        setSavedCompartments(map);
      })
      .catch(() => setSource(null))
      .finally(() => setLoading(false));
  };

  useEffect(() => { loadSource(); }, [cid]);

  const envRows = client.envs || [];
  const sourceEnvMap = Object.fromEntries((source?.envs || []).map((e) => [e.env, e]));
  const isDirty = (envName) => (compartments[envName] ?? "").trim() !== (savedCompartments[envName] ?? "").trim();
  const dirtyEnvs = envRows.map((e) => e.name).filter(isDirty);

  const saveCompartment = async (envName) => {
    if (!isDirty(envName)) return;
    const val = (compartments[envName] || "").trim();
    setSavingEnv(envName);
    const ok = await run(async () => {
      await put(`/api/clients/${cid}/environments/${encodeURIComponent(envName)}/oci`, { compartment_id: val });
      setSavedCompartments((prev) => ({ ...prev, [envName]: val }));
      setCompartments((prev) => ({ ...prev, [envName]: val }));
      loadSource();
    }, `Saved OCI compartment for ${envName}.`);
    if (!ok) {
      // Keep dirty state on failure so the user can retry.
    }
    setSavingEnv(null);
  };

  const saveAllChanged = async () => {
    if (!dirtyEnvs.length) return;
    setSavingEnv("__all__");
    await run(async () => {
      const updates = {};
      for (const envName of dirtyEnvs) {
        const val = (compartments[envName] || "").trim();
        await put(`/api/clients/${cid}/environments/${encodeURIComponent(envName)}/oci`, { compartment_id: val });
        updates[envName] = val;
      }
      setSavedCompartments((prev) => ({ ...prev, ...updates }));
      setCompartments((prev) => ({ ...prev, ...updates }));
      loadSource();
    }, `Saved OCI compartment for ${dirtyEnvs.join(", ")}.`);
    setSavingEnv(null);
  };

  const testOci = async (envName) => {
    setTestingEnv(envName);
    try {
      const r = await post(`/api/clients/${cid}/environments/${encodeURIComponent(envName)}/oci/test`, {});
      setTestResult((prev) => ({ ...prev, [envName]: r }));
      loadSource();
    } catch (e) {
      setTestResult((prev) => ({ ...prev, [envName]: { ok: false, detail: e.message } }));
    } finally {
      setTestingEnv(null);
    }
  };

  return (
    <Panel>
      <PanelHead icon={Cloud} title="OCI Monitoring per environment" meta="Compartment OCID for CPU, memory and OCI alarm collection" />
      {loading && !source ? <Loading /> : !envRows.length ? (
        <p className="px-5 pb-5 text-[12.5px] text-muted/80">No environments yet.</p>
      ) : (
        <div className="divide-y divide-fg/[0.06] px-5 pb-5">
          {envRows.map((e) => {
            const se = sourceEnvMap[e.name];
            const res = testResult[e.name];
            const dirty = isDirty(e.name);
            return (
              <div key={e.name} className="py-3.5 first:pt-1 last:pb-0">
                <div className="flex flex-wrap items-center gap-2 mb-2">
                  <span className="font-medium text-[13px] text-fg">{e.name}</span>
                  <TierTag tier={e.tier} />
                  {se?.oci_ok && <Pill tone="teal">OCI connected</Pill>}
                </div>
                <div className="flex flex-wrap items-center gap-2.5">
                  <input
                    aria-label={`OCI compartment OCID for ${e.name}`}
                    disabled={!canEdit}
                    className={cx(inputCls, "min-w-[260px] flex-1 font-mono text-[12px]")}
                    value={compartments[e.name] ?? ""}
                    onChange={(ev) => setCompartments((prev) => ({ ...prev, [e.name]: ev.target.value }))}
                    placeholder="ocid1.compartment.oc1..…"
                  />
                  {canEdit && (
                    <>
                      <Button size="sm" variant="primary" icon={savingEnv === e.name ? Loader2 : Check} disabled={!dirty || savingEnv === e.name || savingEnv === "__all__"} onClick={() => saveCompartment(e.name)}>
                        {dirty ? "Save" : "No changes"}
                      </Button>
                      <Button size="sm" icon={testingEnv === e.name ? Loader2 : Send} disabled={testingEnv === e.name} onClick={() => testOci(e.name)}>
                        Test OCI access
                      </Button>
                    </>
                  )}
                </div>
                {res && (
                  <p className={cx("mt-1.5 text-[12px]", res.ok ? "text-accent" : "text-risk")}>
                    {res.detail || (res.ok ? "OCI access verified." : "OCI access check failed.")}
                  </p>
                )}
              </div>
            );
          })}
          {canEdit && envRows.length > 1 && (
            <div className="flex items-center justify-end gap-3 pt-3">
              <Button size="sm" variant="primary" icon={savingEnv === "__all__" ? Loader2 : Check} disabled={!dirtyEnvs.length || savingEnv != null} onClick={saveAllChanged}>
                {dirtyEnvs.length ? `Save ${dirtyEnvs.length} changed` : "No changes"}
              </Button>
            </div>
          )}
          {!canEdit && <p className="pt-3 text-[12px] text-muted/80">Read-only for viewers.</p>}
        </div>
      )}
    </Panel>
  );
}

const METRIC_LABEL = { cpu: "CPU (%)", mem: "Memory (%)", disk: "Disk (%)" };

function validateAlarmSettings(rules, overrides) {
  const checkRow = (r, label) => {
    for (const [k, name] of [["warn", "warning"], ["crit", "critical"]]) {
      if (r[k] != null && (Number.isNaN(r[k]) || r[k] < 1 || r[k] > 100)) {
        return `${label}: ${name} must be between 1 and 100.`;
      }
    }
    if (r.warn != null && r.crit != null && r.warn >= r.crit) {
      return `${label}: warning must be below critical.`;
    }
    const fm = r.for_minutes ?? 0;
    if (!Number.isInteger(fm) || fm < 0 || fm > 120) {
      return `${label}: duration must be a whole number from 0 to 120 minutes.`;
    }
    return "";
  };
  for (const r of rules) {
    const err = checkRow(r, METRIC_LABEL[r.metric] || r.metric);
    if (err) return err;
  }
  const seen = new Set();
  for (const o of overrides) {
    if (!o.env) return "Select an environment for every override.";
    const key = `${o.env}|${o.metric}`;
    if (seen.has(key)) return `${o.env}: ${o.metric} is overridden more than once.`;
    seen.add(key);
    const err = checkRow(o, `${o.env} ${o.metric}`);
    if (err) return err;
  }
  return "";
}

function AlarmRulesPanel({ cid, client, data, loading, canEdit, run, onSaved }) {
  const { go } = useShell();
  const [rules, setRules] = useState([]);
  const [sla, setSla] = useState({ prod: 99.9, nonprod: 99.0 });
  const [overrides, setOverrides] = useState([]);
  const [tickets, setTickets] = useState({ enabled: false, severities: ["critical"], system: "jira" });
  const [busy, save] = useSaver(run);

  useEffect(() => {
    if (!data) return;
    setRules((data.rules || []).map((r) => ({ ...r })));
    setSla({ prod: data.sla?.prod ?? 99.9, nonprod: data.sla?.nonprod ?? 99.0 });
    setOverrides((data.overrides || []).map((o) => ({ ...o })));
    setTickets({
      enabled: !!data.tickets?.enabled,
      severities: data.tickets?.severities?.length ? data.tickets.severities : ["critical"],
      system: data.tickets?.system || data.ticketing?.system || "jira",
    });
  }, [data]);

  const setRule = (idx, key, val) => {
    setRules((prev) => prev.map((r, i) => (i === idx ? { ...r, [key]: val === "" ? null : Number(val) } : r)));
  };
  const setOverride = (idx, key, val) => {
    setOverrides((prev) => prev.map((o, i) => (i === idx ? { ...o, [key]: key === "env" || key === "metric" ? val : (val === "" ? null : Number(val)) } : o)));
  };
  const toggleSev = (sev) => {
    setTickets((t) => {
      const has = t.severities.includes(sev);
      const next = has ? t.severities.filter((s) => s !== sev) : [...t.severities, sev];
      return { ...t, severities: next };
    });
  };

  const envNames = (client?.envs || []).map((e) => e.name);
  const overriddenEnvs = new Set(overrides.map((o) => o.env));
  const defaultEnvs = envNames.filter((n) => !overriddenEnvs.has(n));
  const ticketing = data?.ticketing || {};
  const ticketConnected = !!ticketing.connected;
  const validationErr = validateAlarmSettings(rules, overrides);

  const ticketingSummary = ticketConnected
    ? [ticketing.system === "servicenow" ? "ServiceNow" : "Jira", ticketing.project ? `project ${ticketing.project}` : null, "connected"].filter(Boolean).join(" · ")
    : "Not connected";

  return (
    <Panel>
      <PanelHead icon={BellRing} title="Alarm thresholds, SLA targets and tickets" meta="Client defaults, per-environment overrides, and automatic alarm tickets" />
      {loading ? <Loading /> : !data ? (
        <p className="px-5 pb-5 text-[12.5px] text-muted/80">Alarm rules aren't available yet.</p>
      ) : (
        <div className="space-y-6 px-5 pb-5">
          {/* Client defaults */}
          <div className="overflow-x-auto">
            <table className="w-full text-[12.5px]">
              <thead className="text-left text-[11px] uppercase tracking-[0.1em] text-muted/70">
                <tr>
                  <th className="pb-2 pr-3 font-medium">Metric</th>
                  <th className="pb-2 pr-3 font-medium">Warning</th>
                  <th className="pb-2 pr-3 font-medium">Critical</th>
                  <th className="pb-2 font-medium">Duration (min)</th>
                </tr>
              </thead>
              <tbody>
                {rules.map((r, i) => (
                  <tr key={r.metric} className="border-t border-fg/[0.06]">
                    <td className="py-2 pr-3 font-medium text-fg">{METRIC_LABEL[r.metric] || r.metric}</td>
                    <td className="py-2 pr-3">
                      <input type="number" min={1} max={100} step="0.1" aria-label={`${r.metric} warning threshold`}
                        disabled={!canEdit} className={cx(inputCls, "h-9 w-28 tabular")}
                        value={r.warn ?? ""} onChange={(e) => setRule(i, "warn", e.target.value)} placeholder="—" />
                    </td>
                    <td className="py-2 pr-3">
                      <input type="number" min={1} max={100} step="0.1" aria-label={`${r.metric} critical threshold`}
                        disabled={!canEdit} className={cx(inputCls, "h-9 w-28 tabular")}
                        value={r.crit ?? ""} onChange={(e) => setRule(i, "crit", e.target.value)} placeholder="—" />
                    </td>
                    <td className="py-2">
                      <input type="number" min={0} max={120} aria-label={`${r.metric} duration in minutes`}
                        disabled={!canEdit} className={cx(inputCls, "h-9 w-28 tabular")}
                        value={r.for_minutes ?? 0} onChange={(e) => setRule(i, "for_minutes", e.target.value)} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Environment overrides */}
          <div className="border-t border-fg/[0.06] pt-4">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-[13px] font-semibold text-fg">Environment overrides</h3>
                <p className="text-[11.5px] text-muted/80">
                  {defaultEnvs.length ? `Using defaults: ${defaultEnvs.join(", ")}` : envNames.length ? "Every environment has at least one override." : "No environments yet."}
                </p>
              </div>
              {canEdit && envNames.length > 0 && (
                <Button size="sm" icon={Plus} onClick={() => setOverrides((o) => [...o, { env: envNames[0], metric: "cpu", warn: 85, crit: 95, for_minutes: 10 }])}>
                  Add override
                </Button>
              )}
            </div>
            {overrides.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-[12.5px]">
                  <thead className="text-left text-[11px] uppercase tracking-[0.1em] text-muted/70">
                    <tr>
                      <th className="pb-2 pr-2 font-medium">Environment</th>
                      <th className="pb-2 pr-2 font-medium">Metric</th>
                      <th className="pb-2 pr-2 font-medium">Warning</th>
                      <th className="pb-2 pr-2 font-medium">Critical</th>
                      <th className="pb-2 pr-2 font-medium">For (min)</th>
                      <th className="pb-2 font-medium" />
                    </tr>
                  </thead>
                  <tbody>
                    {overrides.map((o, i) => (
                      <tr key={i} className="border-t border-fg/[0.06]">
                        <td className="py-1.5 pr-2">
                          <select aria-label="Override environment" disabled={!canEdit} className={cx(inputCls, "h-9 min-w-[120px]")}
                            value={o.env} onChange={(e) => setOverride(i, "env", e.target.value)}>
                            {envNames.map((n) => <option key={n} value={n} className="bg-raised">{n}</option>)}
                          </select>
                        </td>
                        <td className="py-1.5 pr-2">
                          <select aria-label="Override metric" disabled={!canEdit} className={cx(inputCls, "h-9 min-w-[110px]")}
                            value={o.metric} onChange={(e) => setOverride(i, "metric", e.target.value)}>
                            {["cpu", "mem", "disk"].map((m) => <option key={m} value={m} className="bg-raised">{METRIC_LABEL[m]}</option>)}
                          </select>
                        </td>
                        <td className="py-1.5 pr-2">
                          <input type="number" min={1} max={100} step="0.1" aria-label="Override warning threshold" disabled={!canEdit}
                            className={cx(inputCls, "h-9 w-24 tabular")} value={o.warn ?? ""} onChange={(e) => setOverride(i, "warn", e.target.value)} placeholder="—" />
                        </td>
                        <td className="py-1.5 pr-2">
                          <input type="number" min={1} max={100} step="0.1" aria-label="Override critical threshold" disabled={!canEdit}
                            className={cx(inputCls, "h-9 w-24 tabular")} value={o.crit ?? ""} onChange={(e) => setOverride(i, "crit", e.target.value)} placeholder="—" />
                        </td>
                        <td className="py-1.5 pr-2">
                          <input type="number" min={0} max={120} aria-label="Override duration minutes" disabled={!canEdit}
                            className={cx(inputCls, "h-9 w-24 tabular")} value={o.for_minutes ?? 0} onChange={(e) => setOverride(i, "for_minutes", e.target.value)} />
                        </td>
                        <td className="py-1.5">
                          {canEdit && (
                            <button type="button" aria-label="Remove override" onClick={() => setOverrides((prev) => prev.filter((_, j) => j !== i))}
                              className="grid size-9 place-items-center text-muted hover:text-risk">
                              <Trash2 className="size-4" />
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* SLA targets */}
          <div className="grid grid-cols-1 gap-3 border-t border-fg/[0.06] pt-4 sm:grid-cols-2">
            <Field label="Production SLA target (%)" hint="e.g. 99.9">
              <input type="number" min={0} max={100} step="0.01" disabled={!canEdit} className={cx(inputCls, "tabular")}
                value={sla.prod} onChange={(e) => setSla((s) => ({ ...s, prod: e.target.value === "" ? "" : Number(e.target.value) }))} />
            </Field>
            <Field label="Non-production SLA target (%)" hint="e.g. 99.0">
              <input type="number" min={0} max={100} step="0.01" disabled={!canEdit} className={cx(inputCls, "tabular")}
                value={sla.nonprod} onChange={(e) => setSla((s) => ({ ...s, nonprod: e.target.value === "" ? "" : Number(e.target.value) }))} />
            </Field>
          </div>

          {/* Alarm tickets */}
          <div className="space-y-3 border-t border-fg/[0.06] pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[13px] font-semibold text-fg">Alarm tickets</h3>
              <Pill tone={ticketConnected ? "teal" : "neutral"}>{ticketingSummary}</Pill>
            </div>
            <div className={cx(!ticketConnected && "opacity-60 pointer-events-none")}>
              <Toggle
                on={tickets.enabled}
                onChange={(v) => { if (canEdit && ticketConnected) setTickets((t) => ({ ...t, enabled: v })); }}
                label="Open a ticket when an alarm fires"
                hint={ticketConnected ? "One ticket per alarm; escalation and clearing add a comment." : undefined}
              />
            </div>
            {!ticketConnected && (
              <p className="text-[12px] text-muted/85">
                Connect Jira or ServiceNow on the{" "}
                <button type="button" onClick={() => go("integrations")} className="text-accent hover:underline">Integrations</button>{" "}
                screen first.
              </p>
            )}
            <div className="flex flex-wrap items-center gap-4 text-[12.5px]">
              <span className="text-muted">Severities:</span>
              {[["warning", "Warning"], ["critical", "Critical"]].map(([val, label]) => (
                <label key={val} className={cx("flex items-center gap-2", (!canEdit || !ticketConnected || !tickets.enabled) ? "text-muted/60" : "text-fg")}>
                  <input type="checkbox" checked={tickets.severities.includes(val)}
                    disabled={!canEdit || !ticketConnected || !tickets.enabled}
                    onChange={() => toggleSev(val)}
                    className="accent-[#0B89A1]" />
                  {label}
                </label>
              ))}
            </div>
          </div>

          {validationErr && <p role="alert" className="text-[12.5px] text-risk">{validationErr}</p>}

          {canEdit ? (
            <SaveRow busy={busy || !!validationErr} onSave={() => save(async () => onSaved(await put(`/api/clients/${cid}/alarm-rules`, { rules, sla, overrides, tickets })), "Alarm rules, SLA targets and ticket settings saved.")} />
          ) : (
            <p className="text-[12px] text-muted/80">Read-only for viewers.</p>
          )}
        </div>
      )}
    </Panel>
  );
}

const BLANK = { component: "weblogic", applies_to: "", target: "", patch_number: "", platform: "", file_filter: "", label: "", notes: "" };
function TargetsPanel({ cid, s, run, onSaved }) {
  const [rows, setRows] = useState(s.targets.length ? s.targets : []);
  const [busy, save] = useSaver(run);
  const set = (i, k) => (e) => setRows((r) => r.map((x, j) => (j === i ? { ...x, [k]: e.target.value } : x)));
  return (
    <Panel>
      <PanelHead icon={Target} title="CPU targets" meta="Pin a level Pegasus should hold an environment to, instead of Oracle's latest" />
      <div className="px-5 pb-5">
        {!rows.length ? <p className="pb-2 text-[12.5px] text-muted/80">No targets: Pegasus compares against Oracle's latest releases.</p> : (
          <table className="w-full text-[12px]">
            <thead className="text-left text-[11px] uppercase tracking-[0.1em] text-muted/70"><tr>{["Component", "Applies to version", "Target", "Patch number", "Platform", "Label", ""].map((h) => <th key={h} className="pb-1.5 pr-2 font-medium">{h}</th>)}</tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>
                  <td className="py-1 pr-2"><select aria-label="Component" className={cx(inputCls, "h-9")} value={r.component} onChange={set(i, "component")}>{Object.entries(COMP).map(([k, v]) => <option key={k} value={k} className="bg-raised">{v}</option>)}</select></td>
                  <td className="py-1 pr-2"><input aria-label="Applies to version" className={cx(inputCls, "h-9")} value={r.applies_to} onChange={set(i, "applies_to")} placeholder="14.1.2" /></td>
                  <td className="py-1 pr-2"><input aria-label="Target" className={cx(inputCls, "h-9")} value={r.target} onChange={set(i, "target")} placeholder="37000001 or 21.0.6" /></td>
                  <td className="py-1 pr-2"><input aria-label="Patch number" className={cx(inputCls, "h-9")} value={r.patch_number} onChange={set(i, "patch_number")} /></td>
                  <td className="py-1 pr-2"><input aria-label="Platform" className={cx(inputCls, "h-9 w-24")} value={r.platform} onChange={set(i, "platform")} placeholder="226P" /></td>
                  <td className="py-1 pr-2"><input aria-label="Label" className={cx(inputCls, "h-9")} value={r.label} onChange={set(i, "label")} /></td>
                  <td className="py-1"><button aria-label="Remove target" onClick={() => setRows((x) => x.filter((_, j) => j !== i))} className="grid size-9 place-items-center text-muted hover:text-risk"><Trash2 className="size-4" /></button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <SaveRow busy={busy} onSave={() => save(async () => onSaved(await put(`/api/clients/${cid}/patch-settings`, { targets: rows })), "CPU targets saved.")}>
          <Button size="sm" icon={Plus} onClick={() => setRows((r) => [...r, { ...BLANK }])}>Add a target</Button>
        </SaveRow>
      </div>
    </Panel>
  );
}

function StartOrderPanel({ client, run }) {
  const { refresh } = useLive();
  const [env, setEnv] = useState(client.envs[0]?.name || "");
  const e = client.envs.find((x) => x.name === env);
  const [stages, setStages] = useState({});
  const [manual, setManual] = useState("");
  const [busy, save] = useSaver(run);
  useEffect(() => {
    if (!e) return;
    setStages(Object.fromEntries(e.servers.map((s) => [`${s.ip || s.host}|${s.role}|${s.domain}`, s.stage ?? ""])));
    setManual((e.manualSteps || []).join("\n"));
  }, [env, client.id]);
  if (!e) return null;
  return (
    <Panel>
      <PanelHead icon={ListOrdered} title="Start order" meta="Stage 1 starts first; stopping runs it backwards. Leave empty for the usual order (app, scheduler, web)." />
      <div className="grid grid-cols-1 gap-5 px-5 pb-5 @4xl:grid-cols-[1fr_1fr]">
        <div>
          <Field label="Environment"><select className={inputCls} value={env} onChange={(x) => setEnv(x.target.value)}>{client.envs.map((v) => <option key={v.name} className="bg-raised">{v.name}</option>)}</select></Field>
          <table className="mt-3 w-full text-[12.5px]">
            <thead className="text-left text-[11px] uppercase tracking-[0.1em] text-muted/70"><tr><th className="pb-1.5 font-medium">Domain</th><th className="pb-1.5 font-medium">Server</th><th className="w-24 pb-1.5 font-medium">Stage</th></tr></thead>
            <tbody>
              {e.servers.map((s) => { const k = `${s.ip || s.host}|${s.role}|${s.domain}`; return (
                <tr key={k}><td className="py-1 pr-2 text-fg">{s.domain} <span className="text-[11px] text-muted">{ROLE[s.role]}</span></td><td className="py-1 pr-2 font-mono text-[11.5px] text-muted">{s.host}</td>
                  <td className="py-1"><input type="number" min={1} max={99} aria-label={`Stage for ${s.domain} on ${s.host}`} className={cx(inputCls, "h-9")} value={stages[k] ?? ""} onChange={(x) => setStages((st) => ({ ...st, [k]: x.target.value }))} /></td></tr>
              ); })}
            </tbody>
          </table>
          {e.servers.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" variant="ghost" onClick={() => { let n = 0; setStages(Object.fromEntries(e.servers.map((s) => [`${s.ip || s.host}|${s.role}|${s.domain}`, String(++n)]))); }}>Number in listed order</Button>
              <Button size="sm" variant="ghost" onClick={() => setStages(Object.fromEntries(e.servers.map((s) => [`${s.ip || s.host}|${s.role}|${s.domain}`, ""])))}>Use the usual order</Button>
            </div>
          )}
        </div>
        <div className="flex flex-col">
          <Field label="Manual steps after start" hint="One per line. Shown on the environment so operators don't miss them."><textarea rows={6} className={cx(inputCls, "h-auto py-2")} value={manual} onChange={(x) => setManual(x.target.value)} /></Field>
          <div className="mt-auto"><SaveRow busy={busy} onSave={() => save(async () => {
            await put(`/api/clients/${client.id}/environments/${encodeURIComponent(env)}/start-order`, { stages: Object.fromEntries(Object.entries(stages).filter(([, v]) => v !== "" && v != null).map(([k, v]) => [k, Number(v)])), manual: manual.split("\n") });
            refresh();
          }, `Start order for ${env} saved.`)} /></div>
        </div>
      </div>
    </Panel>
  );
}

function MailPanel({ run }) {
  const { data, error, setData } = useGet("/api/mail");
  const [f, setF] = useState(null);
  const [pw, setPw] = useState("");
  const [busy, save] = useSaver(run);
  useEffect(() => { if (data) setF(data.config); }, [data]);
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e?.target ? e.target.value : e }));
  return (
    <Panel>
      <PanelHead icon={Mail} title="Email" meta="For sign-in links to new people and password resets. Shared by every customer." />
      <div className="px-5 pb-5">
        {error ? <p className="text-[12.5px] text-muted/80">{error}</p> : !f ? <Loading /> : (
          <div className="space-y-4">
            <Toggle on={!!f.enabled} onChange={set("enabled")} label="Send email" hint="Off: new people get a temporary password for an admin to pass on." />
            <div className="grid grid-cols-1 gap-3 @3xl:grid-cols-4">
              <Field label="SMTP server" className="@3xl:col-span-2"><input className={inputCls} value={f.host} onChange={set("host")} placeholder="smtp.email.us-ashburn-1.oci.oraclecloud.com" /></Field>
              <Field label="Port"><input type="number" className={inputCls} value={f.port} onChange={set("port")} /></Field>
              <Field label="Security"><select className={inputCls} value={f.security} onChange={set("security")}><option value="starttls" className="bg-raised">STARTTLS</option><option value="ssl" className="bg-raised">SSL</option><option value="none" className="bg-raised">None</option></select></Field>
              <Field label="User" className="@3xl:col-span-2"><input className={inputCls} value={f.user} onChange={set("user")} autoComplete="off" /></Field>
              <Field label="Password" className="@3xl:col-span-2" hint={data.has_password ? "Saved. Leave blank to keep it." : undefined}><input type="password" autoComplete="new-password" className={inputCls} value={pw} onChange={(e) => setPw(e.target.value)} placeholder={data.has_password ? "••••••••  (saved)" : ""} /></Field>
              <Field label="From address" className="@3xl:col-span-2"><input className={inputCls} value={f.from_email} onChange={set("from_email")} /></Field>
              <Field label="From name" className="@3xl:col-span-2"><input className={inputCls} value={f.from_name} onChange={set("from_name")} /></Field>
            </div>
            <SaveRow busy={busy} onSave={() => save(async () => { const r = await put("/api/mail", { ...f, port: Number(f.port), ...(pw ? { password: pw } : {}) }); setPw(""); setData(r); }, "Email settings saved.")}>
              <Button size="sm" icon={Send} onClick={() => run(async () => post("/api/mail/test", {}), (r) => `Test email sent to ${r.to}.`)}>Send a test email</Button>
            </SaveRow>
          </div>
        )}
      </div>
    </Panel>
  );
}
