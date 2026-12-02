// Monitoring on live data: host metrics (CPU, memory, disk), domain states, connector health,
// TLS certificates, and recent failed jobs per customer.
import { useEffect, useMemo, useState } from "react";
import { Activity, Server, Cable, Lock, RefreshCw, CircleAlert, Check, Pencil, Loader2, ExternalLink, History, Gauge, BellRing, Cloud, Radio, ArrowRight, Settings2, Download, HardDrive, ArrowUpDown } from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { Panel, PanelHead, Button, Pill, PageHeader, Drawer, Field, inputCls, StateDot, TierTag, Segmented } from "../kit.jsx";
import { useShell } from "../App.jsx";
import { get, post, put } from "../../api/client.js";
import { useLive, ago } from "../../api/live.jsx";
import JobConsole from "../parts/JobConsole.jsx";
import { MetricChart, DualSeriesChart, useHostTraffic, fmtBps, fmtIops } from "../parts/MetricChart.jsx";
import { useClient, useGet, useNotice, Loading, EmptyBox, NoClient, Banner, fmtTime } from "../liveKit.jsx";

const STATE = { running: "Running", stopped: "Stopped", unknown: "Unknown", unreachable: "Unreachable", partial: "Partly running" };
const RANGES = ["1h", "6h", "24h", "7d"];
const METRICS = [
  { value: "cpu", label: "CPU" },
  { value: "mem", label: "Memory" },
  { value: "disk", label: "Disk" },
];

export default function LiveMonitoring() {
  const { client, loading } = useClient();
  if (!client) return <NoClient eyebrow={<><Activity className="size-3.5" />Monitoring</>} title="Monitoring" loading={loading} />;
  return <ClientMonitoring key={client.id} client={client} />;
}

function ClientMonitoring({ client }) {
  const cid = client.id;
  const { go } = useShell();
  const { checkAll, me } = useLive();
  const canOperate = me?.roleId !== "viewer";
  const certs = useGet(`/api/clients/${cid}/certs`, { every: 30000 });
  const [usage, setUsage] = useState(null);
  const [usageLoading, setUsageLoading] = useState(true);
  const [sourceInfo, setSourceInfo] = useState(null);
  const [alarmState, setAlarmState] = useState("open");
  const [alarms, setAlarms] = useState(null);
  const [alarmsLoading, setAlarmsLoading] = useState(true);
  const [range, setRange] = useState("6h");
  const [metric, setMetric] = useState("cpu");
  const [selectedHost, setSelectedHost] = useState(null);
  const [mount, setMount] = useState("/u01");
  const [series, setSeries] = useState(null);
  const [seriesLoading, setSeriesLoading] = useState(false);
  const [ioUnit, setIoUnit] = useState("bps");
  const [reportMonth, setReportMonth] = useState(() => new Date().toISOString().slice(0, 7));

  const { run, view } = useNotice();
  const [job, setJob] = useState(null);
  const [editing, setEditing] = useState(false);

  useEffect(() => {
    let stop = false;
    const loadUsage = async () => {
      try {
        const d = await get(`/api/clients/${cid}/usage`);
        if (!stop) setUsage(d);
      } catch {
        // Endpoint may not be deployed yet (404) or no data collected yet.
        if (!stop) setUsage(null);
      } finally {
        if (!stop) setUsageLoading(false);
      }
    };
    setUsageLoading(true);
    loadUsage();
    const id = setInterval(loadUsage, 30000);
    return () => { stop = true; clearInterval(id); };
  }, [cid]);

  const loadAlarms = async (st = alarmState) => {
    try {
      const d = await get(`/api/clients/${cid}/alarms?state=${st}`);
      setAlarms(d?.alarms || []);
    } catch {
      setAlarms(null);
    } finally {
      setAlarmsLoading(false);
    }
  };

  useEffect(() => {
    let stop = false;
    setAlarmsLoading(true);
    get(`/api/clients/${cid}/alarms?state=${alarmState}`)
      .then((d) => { if (!stop) setAlarms(d?.alarms || []); })
      .catch(() => { if (!stop) setAlarms(null); })
      .finally(() => { if (!stop) setAlarmsLoading(false); });
    const id = setInterval(() => { if (!stop) loadAlarms(alarmState); }, 30000);
    return () => { stop = true; clearInterval(id); };
  }, [cid, alarmState]);

  useEffect(() => {
    let stop = false;
    get(`/api/clients/${cid}/monitoring/source`)
      .then((d) => { if (!stop) setSourceInfo(d); })
      .catch(() => { if (!stop) setSourceInfo(null); });
    return () => { stop = true; };
  }, [cid]);

  const hosts = usage?.hosts || [];
  const activeHost = useMemo(() => {
    if (!hosts.length) return null;
    return hosts.find((h) => h.host === selectedHost) || hosts[0];
  }, [hosts, selectedHost]);

  const availableMounts = activeHost?.disk?.map((d) => d.mount) || [];
  const activeMount = availableMounts.includes(mount) ? mount : (availableMounts[0] || "/u01");
  const traffic = useHostTraffic(cid, activeHost?.host, range, ioUnit);

  useEffect(() => {
    if (!activeHost?.host) { setSeries(null); return; }
    let stop = false;
    setSeriesLoading(true);
    const qs = new URLSearchParams({ host: activeHost.host, metric, range });
    if (metric === "disk" && activeMount) qs.set("mount", activeMount);
    get(`/api/clients/${cid}/metrics?${qs}`)
      .then((d) => { if (!stop) setSeries(d); })
      .catch(() => { if (!stop) setSeries(null); })
      .finally(() => { if (!stop) setSeriesLoading(false); });
    return () => { stop = true; };
  }, [cid, activeHost?.host, metric, range, activeMount]);

  const domains = client.envs.flatMap((e) => e.servers.map((s) => ({ ...s, env: e.name, tier: e.tier })));
  const notRunning = domains.filter((d) => d.state !== "running");
  const failed = (client.jobs || []).filter((j) => ["failed", "expired"].includes(j.status)).slice(0, 8);
  const con = client.connector;
  const c = certs.data;
  const warnDays = c?.warn_days ?? 30;
  const certRows = c?.certs || [];
  const certBad = certRows.filter((x) => x.error || (x.days_left != null && x.days_left <= warnDays));

  const currentMetricVal = activeHost
    ? (metric === "cpu" ? activeHost.cpu : metric === "mem" ? activeHost.mem : activeHost.disk?.find((d) => d.mount === activeMount)?.used_pct ?? null)
    : null;

  const downloadReport = () => run(async () => {
    const res = await fetch(`/api/clients/${cid}/usage-report?month=${encodeURIComponent(reportMonth)}`, {
      credentials: "same-origin",
      headers: { "X-Requested-With": "pegasus" },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.error || `Usage report isn't available yet (${res.status}).`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `pegasus-usage-${cid}-${reportMonth}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }, `Downloaded usage report for ${reportMonth}.`);

  return (
    <div className="@container">
      <PageHeader eyebrow={<><Activity className="size-3.5" />Monitoring · {client.name}</>} title="Every instance, one view"
        sub="Host metrics, domain availability, the connector, and TLS certificates."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Segmented layoutId="mon-range" ariaLabel="Metric time range" value={range} onChange={setRange} options={RANGES} />
            <input type="month" aria-label="Usage report month" value={reportMonth} onChange={(e) => setReportMonth(e.target.value)}
              className={cx(inputCls, "h-9 !w-[175px] shrink-0 text-[12.5px]")} />
            <Button icon={Download} onClick={downloadReport}>Usage CSV</Button>
            <Button icon={RefreshCw} onClick={() => run(async () => checkAll(cid), "Checking every domain now. States update as the connector reports back.")}>Check domains now</Button>
          </div>
        } />
      {certs.error && <Banner tone="error">{certs.error}</Banner>}
      {view}

      <div className="mb-5 grid grid-cols-2 gap-4 @4xl:grid-cols-4">
        <Stat icon={Server} label="Domains running" value={`${domains.length - notRunning.length} of ${domains.length}`} bad={notRunning.length > 0} foot={client.checking ? "A check is running" : `Checked ${client.lastAuto ? ago(client.lastAuto) : "not yet"}`} />
        <Stat icon={Cable} label="Connector" value={con.status === "offline" ? "Offline" : "Online"} bad={con.status === "offline"} foot={con.count ? `seen ${con.lastSeen}` : "none registered"} />
        <Stat icon={Lock} label="Certificates" value={c ? `${certRows.length - certBad.length} of ${certRows.length} fine` : "…"} bad={certBad.length > 0} foot={c?.checked ? `checked ${ago(c.checked)}` : "not checked yet"} />
        <Stat icon={History} label="Failed jobs" value={String(failed.length)} bad={failed.length > 0} foot="among the latest 25" />
      </div>

      {/* Data-source panel */}
      {sourceInfo && <DataSourcePanel source={sourceInfo} canOperate={canOperate} onConfigure={() => go("settings")} />}

      {/* Host metrics chart & tiles */}
      <div className="mb-5 space-y-4">
        <Panel>
          <PanelHead icon={Gauge}
            title={activeHost ? <span>{metric === "cpu" ? "CPU" : metric === "mem" ? "Memory" : "Disk"} <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span> : "Host metrics"}
            meta={activeHost ? `${activeHost.env} · via ${activeHost.source === "oci" ? "OCI Monitoring" : "SSH"} · sampled ${ago(activeHost.sampled_at)}` : "CPU, memory and disk"}
            action={
              <div className="flex flex-wrap items-center gap-2">
                {currentMetricVal != null && (
                  <Pill tone={currentMetricVal >= 85 ? "orange" : "teal"}>{currentMetricVal.toFixed(1)}%</Pill>
                )}
                {metric === "disk" && availableMounts.length > 1 && (
                  <select aria-label="Disk mount" value={activeMount} onChange={(e) => setMount(e.target.value)}
                    className={cx(inputCls, "h-8 w-auto min-w-[90px] font-mono text-[12px]")}>
                    {availableMounts.map((m) => <option key={m} value={m} className="bg-raised">{m}</option>)}
                  </select>
                )}
                <Segmented size="sm" layoutId="mon-metric" ariaLabel="Metric type" value={metric} onChange={setMetric} options={METRICS} />
              </div>
            } />
          {usageLoading && !hosts.length ? (
            <Loading text="Loading host metrics…" />
          ) : !hosts.length ? (
            <div className="px-5 pb-5"><EmptyBox>No data collected yet.</EmptyBox></div>
          ) : (
            <MetricChart
              points={series?.points || []}
              stepSeconds={series?.step_seconds || 300}
              range={range}
              threshold={metric === "mem" ? 90 : 85}
              loading={seriesLoading}
              emptyText="No data collected yet for this range."
            />
          )}
        </Panel>

        {hosts.length > 0 && (
          <div className="grid grid-cols-1 gap-4 @4xl:grid-cols-2">
            <Panel>
              <PanelHead icon={HardDrive}
                title={<span>Disk activity <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>}
                action={
                  <Segmented size="sm" layoutId="mon-io-unit" ariaLabel="Disk activity unit" value={ioUnit} onChange={setIoUnit}
                    options={[{ value: "bps", label: "Throughput" }, { value: "iops", label: "IOPS" }]} />
                } />
              <DualSeriesChart
                series={[
                  { label: "Read", points: traffic.io.read },
                  { label: "Write", points: traffic.io.write },
                ]}
                stepSeconds={traffic.io.step}
                range={range}
                formatValue={ioUnit === "iops" ? fmtIops : fmtBps}
                loading={traffic.io.loading}
                ariaLabel={`Disk activity for ${activeHost.host}`}
              />
            </Panel>

            <Panel>
              <PanelHead icon={ArrowUpDown}
                title={<span>Network traffic <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>} />
              <DualSeriesChart
                series={[
                  { label: "In", points: traffic.net.inPts },
                  { label: "Out", points: traffic.net.outPts },
                ]}
                stepSeconds={traffic.net.step}
                range={range}
                formatValue={fmtBps}
                loading={traffic.net.loading}
                ariaLabel={`Network traffic for ${activeHost.host}`}
              />
            </Panel>
          </div>
        )}

        {hosts.length > 0 && (
          <div className="grid grid-cols-1 gap-3 @2xl:grid-cols-2 @5xl:grid-cols-3">
            {hosts.map((h) => (
              <HostTile key={`${h.env}|${h.host}`} h={h} selected={activeHost?.host === h.host} onSelect={() => setSelectedHost(h.host)} />
            ))}
          </div>
        )}
      </div>

      {/* Alarms panel */}
      <Panel className="mb-5">
        <PanelHead icon={BellRing} title="Alarms"
          meta={alarms ? `${alarms.filter((a) => a.state === "open").length} open` : "Host and OCI alarms"}
          action={<Segmented size="sm" layoutId="mon-alarm-state" ariaLabel="Alarm state filter" value={alarmState} onChange={setAlarmState} options={[{ value: "open", label: "Open" }, { value: "all", label: "All" }]} />} />
        {alarmsLoading && alarms === null ? (
          <Loading text="Loading alarms…" />
        ) : !alarms || !alarms.length ? (
          <div className="px-5 pb-5"><EmptyBox>{alarmState === "open" ? "No open alarms." : "No alarms collected yet."}</EmptyBox></div>
        ) : (
          <div className="space-y-2 px-4 pb-4">
            {alarms.map((a) => {
              const crit = a.severity === "critical";
              const isOpen = a.state === "open";
              return (
                <div key={a.id} className={cx("flex flex-wrap items-start gap-3 rounded-xl border px-3.5 py-3", isOpen && crit ? "border-orange/35 bg-orange/[0.05]" : "border-line bg-fg/[0.025]")}>
                  <span className={cx("mt-1.5 size-2 shrink-0 rounded-full", !isOpen ? "bg-silver/60" : crit ? "animate-pulse bg-orange" : "bg-apricot")} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[13px] font-medium text-fg">{a.title}</span>
                      <Pill tone={crit ? "orange" : "apricot"}>{a.severity}</Pill>
                      <Pill tone="neutral">{a.source}</Pill>
                      {a.state !== "open" && <Pill tone="teal">{a.state}</Pill>}
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11.5px] text-muted/80">
                      <span>{a.env} · <span className="font-mono">{a.host}</span></span>
                      <span>{a.metric}{a.value != null ? ` ${a.value}` : ""}{a.threshold != null ? ` (threshold ${a.threshold})` : ""}</span>
                      <span>first {fmtTime(a.first_seen)} · last {ago(a.last_seen)}</span>
                      {a.acked_by && <span>acked by {a.acked_by} ({ago(a.acked_at)})</span>}
                    </div>
                  </div>
                  {canOperate && isOpen && !a.acked_by && (
                    <Button size="sm" onClick={() => run(async () => { await post(`/api/clients/${cid}/alarms/${a.id}/ack`, {}); await loadAlarms(alarmState); }, "Alarm acknowledged.")}>
                      Acknowledge
                    </Button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Panel>

      <div className="grid grid-cols-1 gap-5 @6xl:grid-cols-12">
        <div className="space-y-5 @6xl:col-span-7">
          <Panel>
            <PanelHead icon={Server} title="Domain availability" meta="Checked automatically every 10 minutes" />
            <div className="overflow-x-auto">
              <table className="w-full text-[12.5px]">
                <thead className="border-y border-fg/[0.06] bg-fg/[0.02] text-left text-[11px] uppercase tracking-[0.1em] text-muted/70"><tr>{["Environment", "Domain", "Server", "State", "Checked"].map((h) => <th key={h} className="px-4 py-2 font-medium">{h}</th>)}</tr></thead>
                <tbody>
                  {[...notRunning, ...domains.filter((d) => d.state === "running")].map((d) => (
                    <tr key={`${d.env}|${d.key}`} className="border-b border-fg/[0.05] last:border-0">
                      <td className="px-4 py-2"><span className="flex items-center gap-2 text-fg">{d.env}<TierTag tier={d.tier} /></span></td>
                      <td className="px-4 py-2 text-fg">{d.domain} <span className="text-[11px] text-muted">{d.role}</span></td>
                      <td className="px-4 py-2 font-mono text-[11.5px] text-muted">{d.host}</td>
                      <td className="px-4 py-2"><span className="flex items-center gap-1.5"><StateDot state={d.state} size={7} />{STATE[d.state] || d.state}</span></td>
                      <td className="px-4 py-2 text-muted/80">{d.checked}</td>
                    </tr>
                  ))}
                  {!domains.length && <tr><td colSpan={5} className="px-4 py-6 text-center text-muted/80">No servers yet.</td></tr>}
                </tbody>
              </table>
            </div>
          </Panel>

          <Panel>
            <PanelHead icon={Lock} title="TLS certificates" meta={c ? `Checked every ${c.every_hours} hours · warns ${warnDays} days ahead` : ""}
              action={<><Button size="sm" variant="ghost" icon={Pencil} onClick={() => setEditing(true)}>Addresses</Button>
                <Button size="sm" icon={c?.running ? Loader2 : RefreshCw} disabled={c?.running || (c && !c.capable)} onClick={() => run(async () => { const r = await post(`/api/clients/${cid}/certs/check`, {}); setJob({ id: r.job, what: "Check SSL certificates", env: client.name, by: "you", onDone: certs.reload }); certs.reload(); })}>Check now</Button></>} />
            {certs.loading ? <Loading /> : !certRows.length ? <p className="px-6 pb-5 text-[12.5px] text-muted/80">No addresses yet. Add the client's PeopleSoft and Integration Broker URLs under Addresses.</p> : (
              <ul className="px-3 pb-3">
                {certRows.map((x) => {
                  const bad = x.error || (x.days_left != null && x.days_left <= warnDays);
                  return (
                    <li key={x.url} className={cx("flex items-start gap-3 rounded-xl px-3 py-2.5", bad && "bg-orange/[0.06] ring-1 ring-orange/25")}>
                      <span className={cx("mt-0.5 grid size-6 shrink-0 place-items-center rounded-full", bad ? "bg-orange/15 text-risk" : x.pending ? "bg-fg/[0.06] text-muted" : "bg-accent/15 text-accent")}>{bad ? <CircleAlert className="size-3.5" /> : <Check className="size-3.5" />}</span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[12.5px] text-fg">{x.host}{x.port !== 443 ? `:${x.port}` : ""} {x.subject && <span className="text-muted">· {x.subject}</span>}</div>
                        <div className="text-[11.5px] text-muted/80">{x.pending ? "Not checked yet" : x.error ? x.error : `${x.issuer ? `${x.issuer} · ` : ""}expires ${fmtTime(x.not_after)}`}</div>
                      </div>
                      {x.days_left != null && !x.error && <Pill tone={x.days_left <= 7 ? "orange" : x.days_left <= warnDays ? "apricot" : "teal"}>{x.days_left} days</Pill>}
                    </li>
                  );
                })}
              </ul>
            )}
            {c && !c.capable && <p className="px-6 pb-4 text-[11.5px] text-muted/80">Needs every connector on {c.need_version} or later.</p>}
            {c?.ticket && <p className="px-6 pb-4 text-[12px] text-muted">Open {c.ticket_system} ticket for expiring certificates: <a href={c.ticket.url} target="_blank" rel="noopener" className="inline-flex items-center gap-1 text-accent">{c.ticket.key}<ExternalLink className="size-3" /></a></p>}
            {c?.ticket_error && <p className="px-6 pb-4 text-[12px] text-risk">{c.ticket_error}</p>}
          </Panel>
        </div>

        <div className="space-y-5 @6xl:col-span-5">
          <Panel>
            <PanelHead icon={Cable} title="Connector" />
            <div className="space-y-2 px-6 pb-5 text-[12.5px]">
              {!con.count ? <p className="text-muted/80">No connector registered.</p> : (con.raw || []).map((x) => (
                <div key={x.id} className="flex items-center gap-2"><StateDot state={x.online ? "running" : "stopped"} size={7} /><span className="text-fg">{x.name}</span><span className="text-muted">v{x.version} · seen {ago(x.last_seen)}</span></div>
              ))}
              {con.certDays != null && <p className="text-muted">Certificate: {con.certDays} days left (renews itself).</p>}
            </div>
          </Panel>
          <Panel>
            <PanelHead icon={History} title="Failed jobs" />
            <ul className="px-3 pb-3">
              {!failed.length && <li className="px-3 pb-2 text-[12.5px] text-muted/80">None among the latest jobs.</li>}
              {failed.map((j) => (
                <li key={j.id}><button onClick={() => setJob({ id: j.id, what: j.title, env: j.environment || client.name, by: j.created_by })} className="flex w-full items-start gap-3 rounded-xl px-3 py-2 text-left text-[12.5px] hover:bg-fg/[0.03]">
                  <Pill tone="orange">{j.status}</Pill><span className="min-w-0 flex-1"><span className="block text-fg">{j.title}</span><span className="block text-[11.5px] text-muted/80">{j.note || ""} {ago(j.created_at)} · {j.created_by}</span></span>
                </button></li>
              ))}
            </ul>
          </Panel>
        </div>
      </div>

      <CertAddresses open={editing} onClose={() => setEditing(false)} cid={cid} data={c} onSaved={() => { setEditing(false); certs.reload(); }} run={run} />
      <JobConsole job={job} onClose={() => setJob(null)} />
    </div>
  );
}

function DataSourcePanel({ source, canOperate, onConfigure }) {
  const connectors = source.connectors || [];
  const envs = source.envs || [];
  const needsUpdate = connectors.some((x) => x.version_ok === false);
  const lastSample = connectors.map((x) => x.last_sample).filter(Boolean).sort().pop() || null;
  const ociEnvs = envs.filter((e) => e.oci_ok).length;
  return (
    <Panel className="mb-5 flex flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4">
      <div className="flex flex-wrap items-center gap-2.5 text-[12.5px]">
        <span className="grid size-8 place-items-center rounded-xl bg-fg/[0.04] text-muted ring-1 ring-fg/10"><Cloud className="size-4" /></span>
        <span className="font-medium text-fg">OCI Monitoring API</span>
        <ArrowRight className="size-3.5 text-muted/60" />
        <span className="grid size-8 place-items-center rounded-xl bg-fg/[0.04] text-muted ring-1 ring-fg/10"><Cable className="size-4" /></span>
        <span className="font-medium text-fg">Connector</span>
        <ArrowRight className="size-3.5 text-muted/60" />
        <span className="grid size-8 place-items-center rounded-xl bg-accent/15 text-accent ring-1 ring-accent/40"><Radio className="size-4" /></span>
        <span className="font-medium text-fg">Pegasus</span>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-[12px] text-muted @4xl:ml-auto">
        <span>Last sample: <span className="text-fg">{lastSample ? ago(lastSample) : "not yet"}</span></span>
        {envs.length > 0 && <span>OCI: <span className="text-fg">{ociEnvs} of {envs.length} env{envs.length === 1 ? "" : "s"}</span></span>}
        {needsUpdate && <Pill tone="orange">Update connector</Pill>}
        {canOperate && <Button size="sm" variant="ghost" icon={Settings2} onClick={onConfigure}>Configure</Button>}
      </div>
    </Panel>
  );
}

function HostTile({ h, selected, onSelect }) {
  const hot = (h.alarms_open || 0) > 0 || (h.cpu != null && h.cpu >= 85) || (h.disk || []).some((d) => d.used_pct >= 85);
  return (
    <button type="button" onClick={onSelect} aria-pressed={selected}
      className={cx(
        "rounded-2xl border p-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent",
        selected ? "border-accent bg-accent/[0.06]" : hot ? "border-orange/35 bg-orange/[0.04] hover:border-orange/60" : "border-fg/[0.08] bg-surface hover:border-teal/50",
      )}>
      <div className="flex items-center gap-2">
        <span className="truncate font-mono text-[12.5px] font-medium text-fg">{h.host}</span>
        {h.alarms_open > 0 && <Pill tone="orange">{h.alarms_open} alarm{h.alarms_open === 1 ? "" : "s"}</Pill>}
        <span className="ml-auto rounded border border-fg/10 px-1.5 py-0.5 font-mono text-[10px] uppercase text-muted">{h.source || "ssh"}</span>
      </div>
      <div className="mt-0.5 text-[11px] text-muted/75">{h.env} · {h.sampled_at ? ago(h.sampled_at) : "no sample"}</div>
      <div className="mt-3 grid grid-cols-3 gap-2">
        <div>
          <div className="text-[10.5px] uppercase tracking-wider text-muted/70">CPU</div>
          <div className={cx("font-display text-[17px] font-bold tabular", h.cpu != null && h.cpu >= 85 ? "text-risk" : "text-fg")}>{h.cpu != null ? `${h.cpu.toFixed(1)}%` : "–"}</div>
        </div>
        <div>
          <div className="text-[10.5px] uppercase tracking-wider text-muted/70">Memory</div>
          <div className={cx("font-display text-[17px] font-bold tabular", h.mem != null && h.mem >= 90 ? "text-risk" : "text-fg")}>{h.mem != null ? `${h.mem.toFixed(1)}%` : "–"}</div>
        </div>
        <div>
          <div className="text-[10.5px] uppercase tracking-wider text-muted/70">Load 1m</div>
          <div className="font-display text-[17px] font-bold tabular text-fg">{h.load1 != null ? h.load1.toFixed(2) : "–"}</div>
        </div>
      </div>
      {(h.disk || []).length > 0 && (
        <div className="mt-3 space-y-1.5">
          {h.disk.slice(0, 3).map((d) => (
            <div key={d.mount}>
              <div className="mb-1 flex justify-between text-[11px]">
                <span className="font-mono text-muted/80">{d.mount}</span>
                <span className={cx("tabular", d.used_pct >= 85 ? "font-semibold text-risk" : "text-muted")}>{d.used_pct != null ? `${d.used_pct.toFixed(1)}%` : "–"}</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-fg/[0.06]">
                <div className={cx("h-full rounded-full transition-all", d.used_pct >= 85 ? "bg-orange" : "bg-teal")} style={{ width: `${Math.min(100, Math.max(0, d.used_pct || 0))}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="mt-3 grid grid-cols-2 gap-2 border-t border-fg/[0.06] pt-2.5 text-[11px]">
        <div>
          <span className="block text-[10px] uppercase tracking-wider text-muted/70">Disk R / W</span>
          <span className="font-mono tabular text-fg">{fmtBps(h.io?.read_bps)} / {fmtBps(h.io?.write_bps)}</span>
        </div>
        <div>
          <span className="block text-[10px] uppercase tracking-wider text-muted/70">Net In / Out</span>
          <span className="font-mono tabular text-fg">{fmtBps(h.net?.in_bps)} / {fmtBps(h.net?.out_bps)}</span>
        </div>
      </div>
    </button>
  );
}

function Stat({ icon: Icon, label, value, foot, bad }) {
  return (
    <Panel className={cx("p-4", bad && "ring-1 ring-orange/30")}>
      <div className="flex items-center gap-2 text-[12px] text-muted"><Icon className={cx("size-4", bad ? "text-risk" : "text-accent")} />{label}</div>
      <div className="mt-2 font-display text-[24px] font-extrabold text-fg">{value}</div>
      <div className="text-[11.5px] text-muted/80">{foot}</div>
    </Panel>
  );
}

function CertAddresses({ open, onClose, cid, data, onSaved, run }) {
  const [urls, setUrls] = useState("");
  const [days, setDays] = useState(30);
  useEffect(() => { if (open && data) { setUrls((data.urls || []).join("\n")); setDays(data.warn_days); } }, [open]);
  return (
    <Drawer open={open} onClose={onClose} width={540} eyebrow="Monitoring" title="Certificate addresses"
      footer={<><Button variant="ghost" className="ml-auto" onClick={onClose}>Cancel</Button><Button variant="primary" onClick={async () => { const ok = await run(async () => put(`/api/clients/${cid}/certs`, { urls, warn_days: Number(days) }), "Saved. The new list is checked on the next round."); if (ok) onSaved(); }}>Save</Button></>}>
      <div className="space-y-5">
        <Field label="Addresses" hint="One per line: a URL, host or host:port. The connector connects from inside the network, so internal names work."><textarea rows={8} className={cx(inputCls, "h-auto py-2 font-mono text-[12px]")} value={urls} onChange={(e) => setUrls(e.target.value)} placeholder="https://hr.example.edu/psp/ps/" /></Field>
        <Field label="Warn this many days ahead"><input type="number" min={1} max={365} className={inputCls} value={days} onChange={(e) => setDays(e.target.value)} /></Field>
      </div>
    </Drawer>
  );
}
