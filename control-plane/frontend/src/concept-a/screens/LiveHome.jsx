// Mission Control on live data: KPI row, Needs you, Fleet briefing, Health monitor,
// Fleet constellation + Instance panel, Next 24 hours, and Exposure by component.
import { certNeedsAttention } from "../parts/LiveCertificates.jsx";
import { useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  Radar, Server, Cable, ShieldCheck, Ticket, Lock, KeyRound, History, CircleAlert, Check, ArrowRight, RefreshCw,
  Building2, BellRing, HardDrive, Layers, ShieldAlert, Activity, CalendarClock, Power, Bug, Clock3, ExternalLink, ListTodo,
} from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { severity } from "../../shared/data.js";
import { Panel, PanelHead, Button, Pill, PageHeader, StateDot, SEV, Drawer, TierTag, STATE_LABEL, ease } from "../kit.jsx";
import { useShell } from "../App.jsx";
import { get } from "../../api/client.js";
import { useLive, ago } from "../../api/live.jsx";
import { Banner, Loading, EmptyBox, fmtTime } from "../liveKit.jsx";
import Constellation from "./Constellation.jsx";
import { Stat as MiniStat, Section, JiraRow, Empty } from "../parts/bits.jsx";
import { envLink } from "../fleetExtras.js";

const sevTone = (s) => (s >= 9 ? "orange" : s >= 7 ? "apricot" : "neutral");
const COMP_NAME = {
  os: "Oracle Linux", weblogic: "WebLogic", tuxedo: "Tuxedo", jdk: "Java (JDK)", dbclient: "Database Client",
  ohs: "Oracle HTTP Server", peopletools: "PeopleTools",
};

export default function LiveHome() {
  const { clients, me, loading } = useLive();
  const { go, setScope } = useShell();
  const [extra, setExtra] = useState({}); // cid -> { patching: {env: view}, certs, access, alarms, usage, uptime, schedules }
  const [busy, setBusy] = useState(false);
  const [stamp, setStamp] = useState(null);
  const [picked, setPicked] = useState(null);

  const loadExtra = async () => {
    setBusy(true);
    const out = {};
    await Promise.all(clients.map(async (c) => {
      const [patching, certs, access, alarms, usage, uptime, schedules] = await Promise.all([
        Promise.all(c.envs.map((e) => get(`/api/clients/${c.id}/patching?environment=${encodeURIComponent(e.name)}`).then((v) => [e.name, v]).catch(() => [e.name, null]))).then(Object.fromEntries),
        get(`/api/clients/${c.id}/certs`).catch(() => null),
        get(`/api/clients/${c.id}/access-requests`).catch(() => null),
        get(`/api/clients/${c.id}/alarms?state=open`).catch(() => null),
        get(`/api/clients/${c.id}/usage`).catch(() => null),
        get(`/api/clients/${c.id}/uptime?days=30`).catch(() => null),
        get(`/api/clients/${c.id}/schedules`).catch(() => null),
      ]);
      out[c.id] = { patching, certs, access, alarms, usage, uptime, schedules };
    }));
    setExtra(out); setBusy(false); setStamp(new Date().toISOString());
  };

  const ids = clients.map((c) => `${c.id}:${c.envs.length}`).join();
  useEffect(() => { if (clients.length) loadExtra(); }, [ids]);

  const rows = useMemo(() => clients.map((c) => {
    const x = extra[c.id] || {};
    const domains = c.envs.flatMap((e) => e.servers);
    const running = domains.filter((s) => s.state === "running").length;
    const envPatch = c.envs.map((e) => {
      const v = x.patching?.[e.name];
      if (!v) return { env: e, outstanding: null, comps: [], compScores: {}, top: 0, read: false, tickets: [] };
      const adv = v.advisory?.components || {};
      const comps = new Set();
      const compScores = {};
      let top = 0;
      for (const h of v.hosts || []) {
        for (const it of h.items || []) {
          if (it.status === "needed") {
            comps.add(it.component);
            const score = adv[it.component]?.max || 0;
            top = Math.max(top, score);
            compScores[it.component] = Math.max(compScores[it.component] || 0, score);
          }
        }
      }
      return {
        env: e,
        outstanding: v.outstanding,
        comps: [...comps],
        compScores,
        top,
        adv,
        read: (v.hosts || []).some((h) => h.checked),
        tickets: (v.change_requests || []).filter((t) => ["pending", "approved"].includes(t.status)),
      };
    });
    const warn = x.certs?.warn_days ?? 30;
    const certsBad = (x.certs?.certs || []).filter((r) => certNeedsAttention(r, warn));
    const accessPending = (x.access?.requests || []).filter((r) => r.status === "pending");
    const allOpenAlarms = (x.alarms?.alarms || []).filter((a) => a.state === "open");
    const unackedAlarms = allOpenAlarms.filter((a) => !a.acked_by);
    const usageHosts = x.usage?.hosts || [];
    const uptimeEnvs = x.uptime?.envs || [];
    const schedules = x.schedules?.schedules || [];
    const failed = (c.jobs || []).filter((j) => ["failed", "expired"].includes(j.status) && Date.now() - new Date(j.created_at) < 86400000);
    return {
      c, domains, running, envPatch, certsBad, certWarn: warn, accessPending,
      allOpenAlarms, openAlarms: unackedAlarms, usageHosts, uptimeEnvs, schedules, failed,
      outstanding: envPatch.reduce((n, p) => n + (p.outstanding || 0), 0),
      behind: envPatch.filter((p) => p.outstanding).length,
      top: Math.max(0, ...envPatch.map((p) => p.top || 0)),
      tickets: envPatch.flatMap((p) => (p.tickets || []).map((t) => ({ ...t, env: p.env.name }))),
    };
  }), [clients, extra]);

  const sum = (f) => rows.reduce((n, r) => n + f(r), 0);
  const allDomains = sum((r) => r.domains.length), allRunning = sum((r) => r.running);
  const cons = rows.map((r) => r.c.connector);
  const consOnline = cons.reduce((n, k) => n + k.online, 0), consAll = cons.reduce((n, k) => n + k.count, 0);
  const envs = sum((r) => r.c.envs.length);

  // Needs you
  const items = [];
  for (const r of rows) {
    const open = (route) => { setScope(r.c.id); go(route); };
    if (r.c.connector.status === "offline") items.push({ rank: 0, icon: Cable, tone: "orange", text: `${r.c.name}: ${r.c.connector.count ? `connector offline (seen ${r.c.connector.lastSeen})` : "no connector registered"}`, act: "Connectors", go: () => open("connectors") });
    for (const a of r.openAlarms) items.push({ rank: a.severity === "critical" ? 0 : 1, icon: BellRing, tone: a.severity === "critical" ? "orange" : "apricot", text: `${r.c.name}${a.env ? ` · ${a.env}` : ""}: ${a.title}${a.host ? ` (${a.host})` : ""}`, act: "Monitoring", go: () => open("monitoring") });
    for (const h of r.usageHosts) {
      const hasDiskAlarm = r.openAlarms.some((a) => a.host === h.host && a.metric === "disk");
      if (!hasDiskAlarm) {
        for (const d of h.disk || []) {
          if (d.used_pct != null && d.used_pct >= 85) {
            items.push({ rank: d.used_pct >= 95 ? 1 : 2, icon: HardDrive, tone: d.used_pct >= 95 ? "orange" : "apricot", text: `${r.c.name}${h.env ? ` · ${h.env}` : ""}: disk ${d.mount} at ${d.used_pct.toFixed(1)}% on ${h.host}`, act: "Monitoring", go: () => open("monitoring") });
          }
        }
      }
    }
    const down = r.domains.filter((s) => s.state === "stopped" || s.state === "unreachable");
    if (down.length) items.push({ rank: 1, icon: Server, tone: "orange", text: `${r.c.name}: ${down.length} domain${down.length === 1 ? "" : "s"} not running (${[...new Set(down.map((s) => s.host))].slice(0, 3).join(", ")})`, act: "Fleet", go: () => open("fleet") });
    for (const p of r.envPatch) if (p.outstanding) items.push({ rank: p.top >= 9 ? 1 : 2, icon: ShieldCheck, tone: sevTone(p.top), text: `${r.c.name} · ${p.env.name}: ${p.outstanding} update${p.outstanding === 1 ? "" : "s"} outstanding (${p.comps.join(", ")})${p.top ? `, highest CVSS ${p.top.toFixed(1)}` : ""}`, act: "Patching", go: () => open("patching") });
    for (const t of r.tickets) items.push({ rank: 2, icon: Ticket, tone: t.status === "approved" ? "cyan" : "apricot", text: `${r.c.name} · ${t.env}: ${t.jira_key} ${t.status === "approved" ? "approved, ready to apply" : "waiting for approval"}`, act: "Patching", go: () => open("patching") });
    for (const a of r.accessPending) items.push({ rank: 2, icon: KeyRound, tone: "apricot", text: `${r.c.name}: SSH access request from ${a.requested_by} (${a.summary})`, act: "SSH access", go: () => open("access") });
    for (const k of r.certsBad) items.push({ rank: k.error ? 2 : k.days_left <= 7 ? 1 : 2, icon: Lock, tone: k.days_left <= 7 ? "orange" : "apricot", text: `${r.c.name}: certificate for ${k.host} ${k.error ? `couldn't be checked (${k.error})` : k.days_left <= r.certWarn ? (k.days_left < 0 ? `expired ${-k.days_left} days ago` : `expires in ${k.days_left} days`) : `isn't trusted (${k.trust_problem || 'check the issuer'})`}`, act: "Monitoring", go: () => open("monitoring") });
    if (r.failed.length) items.push({ rank: 3, icon: History, tone: "apricot", text: `${r.c.name}: ${r.failed.length} job${r.failed.length === 1 ? "" : "s"} failed in the last 24 hours (${r.failed[0].title}${r.failed.length > 1 ? ", …" : ""})`, act: "Monitoring", go: () => open("monitoring") });
    for (const p of r.envPatch) if (p.outstanding === 0 && !p.read) items.push({ rank: 4, icon: ShieldCheck, tone: "neutral", text: `${r.c.name} · ${p.env.name}: patch levels never read`, act: "Patching", go: () => open("patching") });
  }
  items.sort((a, b) => a.rank - b.rank);

  // Enrich clients for Constellation (domain state, maxCvss, scheduled window label)
  const constellationClients = useMemo(() => rows.map((r) => ({
    ...r.c,
    envs: r.c.envs.map((e) => {
      const ep = r.envPatch.find((p) => p.env.id === e.id);
      const sched = r.schedules.find((s) => s.enabled && s.environment === e.name);
      const win = sched ? `${r.c.name.split(" ")[0]} ${e.name} · ${sched.action || "scheduled"} ${sched.time || ""}`.trim() : null;
      return { ...e, behind: ep?.outstanding || 0, maxCvss: ep?.top || 0, window: win };
    }),
  })), [rows]);

  return (
    <div className="@container">
      <PageHeader eyebrow={<><Radar className="size-3.5" />Mission Control</>} title={me ? `Good ${greeting()}, ${me.first}` : "Mission Control"}
        sub={`Every customer you can see, in one place. ${stamp ? `Updated ${ago(stamp)}.` : ""}`}
        actions={<Button icon={RefreshCw} onClick={loadExtra} disabled={busy}>{busy ? "Refreshing…" : "Refresh"}</Button>} />

      {loading && !clients.length ? <Loading text="Loading customers…" /> : !clients.length ? <Banner tone="warn">No customers yet. An admin adds them from the customer picker or Fleet.</Banner> : <>
        {/* KPI Row */}
        <div className="mb-5 grid grid-cols-2 gap-4 @4xl:grid-cols-5">
          <KpiStat icon={Building2} label="Customers" value={clients.length} foot={`${envs} environments`} />
          <KpiStat icon={Server} label="Domains running" value={`${allRunning} of ${allDomains}`} bad={allRunning < allDomains} foot={`${allDomains - allRunning} not running or unknown`} />
          <KpiStat icon={Cable} label="Connectors online" value={`${consOnline} of ${consAll}`} bad={consOnline < consAll || consAll < clients.length} foot={consAll < clients.length ? `${clients.length - rows.filter((r) => r.c.connector.count).length} customer(s) without one` : "heartbeat every 30 s"} />
          <KpiStat icon={ShieldCheck} label="Updates outstanding" value={busy && !stamp ? "…" : sum((r) => r.outstanding)} bad={sum((r) => r.outstanding) > 0} foot={`${sum((r) => r.behind)} environment(s) behind`} />
          <KpiStat icon={Ticket} label="Open change tickets" value={busy && !stamp ? "…" : sum((r) => r.tickets.length)} foot={`${sum((r) => r.accessPending.length)} SSH access request(s) waiting`} />
        </div>

        {/* Fleet briefing (only non-empty categories) */}
        {stamp && <LiveFleetBriefing rows={rows} />}

        {/* Health monitor (3-card row) */}
        <LiveHealthMonitor rows={rows} stamp={stamp} clients={clients} />

        {/* Constellation + Customers + Needs you + Next 24h + Exposure */}
        <div className="mt-5 grid grid-cols-1 gap-5 @4xl:grid-cols-12">
          <div className="@4xl:col-span-8">
            <Constellation clientsData={constellationClients} onSelect={setPicked} selected={picked?.id} />
          </div>

          <Panel className="@4xl:col-span-4 h-full">
            <PanelHead icon={Building2} title="Customers" meta="open one to work on it" />
            <ul className="px-2 pb-2">
              {rows.map((r) => (
                <li key={r.c.id}><button onClick={() => { setScope(r.c.id); go(`fleet/${r.c.id}`); }} className="group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left hover:bg-fg/[0.03]">
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-navy font-mono text-[10px] text-cyan">{r.c.code}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[13px] text-fg">{r.c.name}</span>
                    <span className="flex items-center gap-1.5 text-[11.5px] text-muted/80"><StateDot state={r.c.connector.status === "offline" ? "stopped" : "running"} size={6} />{r.c.envs.length} env · {r.running}/{r.domains.length} running{stamp ? ` · ${r.outstanding} outstanding` : ""}</span>
                  </span>
                  {r.top > 0 && <Pill tone={sevTone(r.top)}>CVSS {r.top.toFixed(1)}</Pill>}
                  <ArrowRight className="size-3.5 text-muted/70 group-hover:text-accent" />
                </button></li>
              ))}
            </ul>
          </Panel>

          <Panel className="@4xl:col-span-12">
            <PanelHead icon={CircleAlert} title="Needs you" meta={stamp ? `${items.length} item${items.length === 1 ? "" : "s"}` : "Gathering…"} />
            {!stamp ? <Loading /> : !items.length ? <div className="flex items-center gap-2 px-6 pb-6 text-[13px] text-muted"><Check className="size-4 text-accent" />Nothing needs attention right now.</div> : (
              <ul className="px-3 pb-3">
                {items.slice(0, 14).map((it, i) => (
                  <li key={i}><button onClick={it.go} className="group flex w-full items-start gap-3 rounded-xl px-3 py-2.5 text-left hover:bg-fg/[0.03]">
                    <span className={cx("mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg", it.tone === "orange" ? "bg-orange/15 text-risk" : it.tone === "apricot" ? "bg-apricot/20 text-warn" : "bg-accent/10 text-accent")}><it.icon className="size-3.5" /></span>
                    <span className="min-w-0 flex-1 text-[12.5px] text-fg">{it.text}</span>
                    <span className="flex shrink-0 items-center gap-1 text-[11.5px] text-muted group-hover:text-accent">{it.act}<ArrowRight className="size-3" /></span>
                  </button></li>
                ))}
                {items.length > 14 && <li className="px-3 py-1 text-[11.5px] text-muted/80">and {items.length - 14} more</li>}
              </ul>
            )}
          </Panel>

          <div className="@4xl:col-span-8">
            <LiveNext24 rows={rows} stamp={stamp} />
          </div>

          <div className="@4xl:col-span-4">
            <LiveExposure rows={rows} stamp={stamp} />
          </div>
        </div>
      </>}

      <LiveInstancePanel env={picked} rows={rows} onClose={() => setPicked(null)} onPick={setPicked} />
    </div>
  );
}

// ── Live Fleet Briefing (hides empty sections) ──────────────────────────────────────────────────
const BRIEF_ICON = { patching: CalendarClock, downtime: Power, advisory: Bug };
const BRIEF_TONE = {
  patching: "bg-accent/10 text-accent ring-accent/25 day:bg-[linear-gradient(135deg,#FFFFFF,#E6F4F1)] day:text-teal day:ring-teal/25",
  downtime: "bg-fg/[0.05] text-muted ring-fg/10 day:bg-[linear-gradient(135deg,#FFFFFF,#F6F6F6)] day:text-navy day:ring-fg/10",
  advisory: "bg-orange/10 text-risk ring-orange/30 day:bg-[linear-gradient(135deg,#FDD8B9,#FBB273)] day:text-navy day:ring-apricot/60",
};

function LiveFleetBriefing({ rows }) {
  const patchingLines = [];
  const downtimeLines = [];
  const advisoryLines = [];
  const seenAdv = new Set();

  for (const r of rows) {
    for (const p of r.envPatch) {
      if (p.outstanding > 0) {
        patchingLines.push({
          text: `${r.c.name} · ${p.env.name} · ${p.outstanding} update${p.outstanding === 1 ? "" : "s"}`,
          meta: `${p.comps.join(", ")}${p.top ? ` · highest CVSS ${p.top.toFixed(1)}` : ""}`,
        });
      }
      if (p.adv) {
        for (const [comp, info] of Object.entries(p.adv)) {
          if ((info?.max || 0) >= 7 && !seenAdv.has(comp)) {
            seenAdv.add(comp);
            advisoryLines.push({
              text: `${COMP_NAME[comp] || comp} · CVSS ${info.max.toFixed(1)}`,
              meta: `${info.count || 1} advisory item${info.count === 1 ? "" : "s"}`,
            });
          }
        }
      }
    }
    for (const ue of r.uptimeEnvs) {
      for (const inc of ue.incidents || []) {
        downtimeLines.push({
          text: `${r.c.name} · ${ue.env} · ${inc.minutes} min`,
          meta: `${inc.reason} · ${fmtTime(inc.start)}`,
        });
      }
    }
  }

  const blocks = [
    { kind: "patching", title: "Outstanding patching", lines: patchingLines.slice(0, 4) },
    { kind: "downtime", title: "Recent downtime", lines: downtimeLines.slice(0, 4) },
    { kind: "advisory", title: "High-severity advisories", lines: advisoryLines.slice(0, 4) },
  ].filter((b) => b.lines.length > 0);

  if (!blocks.length) return null;

  return (
    <motion.section initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.4, ease }}
      className="mb-5 overflow-hidden rounded-2xl border border-line bg-surface shadow-card">
      <div className={cx("grid grid-cols-1 gap-px bg-fg/[0.06]", blocks.length === 2 ? "@3xl:grid-cols-2" : blocks.length >= 3 ? "@3xl:grid-cols-3" : "")}>
        {blocks.map((b) => {
          const Icon = BRIEF_ICON[b.kind];
          return (
            <div key={b.kind} className="bg-surface px-5 py-4 day:bg-white">
              <div className="mb-2.5 flex items-center gap-2">
                <span className={cx("grid size-7 place-items-center rounded-lg ring-1", BRIEF_TONE[b.kind])}><Icon className="size-3.5" strokeWidth={2.2} /></span>
                <span className="font-display text-[13.5px] font-bold text-fg">{b.title}</span>
                <span className="ml-auto text-[11px] text-muted/70">{b.lines.length}</span>
              </div>
              <ul className="space-y-2">
                {b.lines.map((l, i) => (
                  <li key={i} className="text-[12.5px] leading-[17px]">
                    <span className="block text-fg">{l.text}</span>
                    <span className="block text-[11.5px] text-muted/80">{l.meta}</span>
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </div>
    </motion.section>
  );
}

// ── Live Health Monitor (3-card row) ────────────────────────────────────────────────────────────
const tileCls = "relative flex flex-col overflow-hidden rounded-2xl border border-line bg-surface p-5 shadow-card";

function LiveHealthMonitor({ rows, stamp, clients }) {
  const { go, setScope } = useShell();
  const allEnvs = rows.flatMap((r) => r.envPatch);
  const totalEnvs = allEnvs.length || 1;
  const behindEnvs = allEnvs.filter((p) => (p.outstanding || 0) > 0).length;
  const currentEnvs = allEnvs.length - behindEnvs;
  const pct = allEnvs.length ? Math.round((currentEnvs / totalEnvs) * 100) : 0;

  const prodCrit = rows.reduce((n, r) => n + r.envPatch.filter((p) => p.env.tier === "PRD" && p.top >= 9).length, 0);
  const openAlarms = rows.flatMap((r) => r.allOpenAlarms);
  const critAlarms = openAlarms.filter((a) => a.severity === "critical").length;
  const warnAlarms = openAlarms.filter((a) => a.severity !== "critical").length;
  const hostsOverThreshold = rows.reduce((n, r) => n + r.usageHosts.filter((h) => (h.cpu != null && h.cpu >= 85) || (h.mem != null && h.mem >= 90) || (h.disk || []).some((d) => d.used_pct >= 85)).length, 0);

  const sevCounts = ["critical", "high", "medium", "none"].map((k) => ({
    k,
    n: allEnvs.filter((p) => {
      const s = severity(p.top || 0);
      return k === "none" ? !p.top : s === k;
    }).length,
  }));

  const runningEnvs = rows.reduce((n, r) => n + r.c.envs.filter((e) => e.state === "running").length, 0);
  const stoppedEnvs = rows.reduce((n, r) => n + r.c.envs.filter((e) => e.state === "stopped").length, 0);
  const unknownEnvs = Math.max(0, allEnvs.length - runningEnvs - stoppedEnvs);
  const uptimes = rows.flatMap((r) => r.uptimeEnvs.map((u) => u.uptime_pct).filter((v) => v != null));
  const avgUptime = uptimes.length ? (uptimes.reduce((a, b) => a + b, 0) / uptimes.length).toFixed(2) : null;
  const consOnline = rows.filter((r) => r.c.connector.status !== "offline").length;

  return (
    <div className="grid grid-cols-1 gap-5 @4xl:grid-cols-3">
      {/* Patching: current vs behind */}
      <div className={cx(tileCls, "day:bg-[linear-gradient(160deg,#FFFFFF_50%,#E6F4F1)]")}>
        <TileHead icon={Layers} label="Patching: current vs behind" meta={stamp ? `${allEnvs.length} envs` : "Loading…"} />
        <div className="mt-3 flex items-center gap-5">
          <Donut parts={[{ v: currentEnvs, c: "#0B89A1" }, { v: behindEnvs, c: "#FBB273" }]} label={stamp ? `${pct}%` : "…"} sub="current" />
          <div className="min-w-0 flex-1 space-y-1.5 text-[12.5px]">
            <HRow dot="bg-teal" label="Up to date" v={currentEnvs} />
            <HRow dot="bg-apricot" label="Behind (≥ 1 update)" v={behindEnvs} />
          </div>
        </div>
        <div className="mt-4 space-y-2 border-t border-fg/[0.08] pt-3">
          {rows.map((r) => {
            const total = r.c.envs.length || 1;
            const cur = r.c.envs.length - r.behind;
            return (
              <button key={r.c.id} onClick={() => { setScope(r.c.id); go(`fleet/${r.c.id}`); }} className="group flex w-full items-center gap-3 text-left text-[12px]">
                <span className="w-24 truncate text-fg group-hover:text-accent">{r.c.name}</span>
                <span className="flex h-2 flex-1 overflow-hidden rounded-full bg-fg/[0.06]">
                  <span className="h-full bg-teal" style={{ width: `${(cur / total) * 100}%` }} />
                  <span className="h-full bg-apricot" style={{ width: `${(r.behind / total) * 100}%` }} />
                </span>
                <span className="w-10 text-right tabular text-muted/80">{cur}/{r.c.envs.length}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Vulnerability exposure & alarms */}
      <div className={cx(tileCls, "day:bg-[linear-gradient(160deg,#FFFFFF_45%,#FDD8B9)]")}>
        <TileHead icon={ShieldAlert} label="Exposure & alarms" meta="CVSS + host alarms" />
        <div className="mt-3 flex items-end gap-2">
          <span className="font-display text-[36px] font-extrabold leading-none tracking-[-0.02em] text-risk day:text-navy">{stamp ? prodCrit : "…"}</span>
          <span className="mb-1 text-[12.5px] text-muted/80">prod envs at CVSS ≥ 9</span>
        </div>
        <div className="mt-4 flex h-3 overflow-hidden rounded-full bg-fg/[0.06]">
          {sevCounts.map((s) => s.n > 0 && (
            <span key={s.k} title={`${s.n} environments`} style={{ width: `${(s.n / totalEnvs) * 100}%` }}
              className={cx("block h-full", s.k === "none" ? "bg-teal/40 day:bg-mint" : SEV[s.k].bg)} />
          ))}
        </div>
        <div className="mt-3 space-y-1.5 border-t border-fg/[0.08] pt-3 text-[12px]">
          <HRow dot="bg-orange" label="Critical alarms open" v={critAlarms} />
          <HRow dot="bg-apricot" label="Warning alarms open" v={warnAlarms} />
          <HRow dot="bg-teal" label="Hosts over threshold" v={hostsOverThreshold} />
        </div>
      </div>

      {/* Reachability & uptime */}
      <div className={cx(tileCls, "day:bg-[linear-gradient(160deg,#FFFFFF_50%,#F2E8C4)]")}>
        <TileHead icon={Activity} label="Reachability & uptime" meta="last 30 days" />
        <div className="mt-3 flex items-end gap-2">
          <span className="font-display text-[36px] font-extrabold leading-none tracking-[-0.02em] text-fg">{avgUptime != null ? `${avgUptime}%` : "–"}</span>
          <span className="mb-1 text-[12.5px] text-muted/80">{avgUptime != null ? "mean uptime" : "no uptime data yet"}</span>
        </div>
        <div className="mt-4 grid grid-cols-3 gap-2">
          {[["running", runningEnvs], ["stopped", stoppedEnvs], ["unknown", unknownEnvs]].map(([s, n]) => (
            <div key={s} className="rounded-xl border border-fg/[0.08] bg-well px-3 py-2.5 day:bg-white/70">
              <div className="flex items-center gap-1.5 text-[11px] text-muted/80"><StateDot state={s} size={7} />{STATE_LABEL[s]}</div>
              <div className="mt-1 font-display text-[20px] font-bold tabular text-fg">{n}</div>
            </div>
          ))}
        </div>
        <div className="mt-auto flex items-center gap-2 border-t border-fg/[0.08] pt-3 text-[12px]">
          <Cable className="size-3.5 text-accent" />
          <span className="text-fg">{consOnline} of {clients.length} client connectors online</span>
        </div>
      </div>
    </div>
  );
}

function TileHead({ icon: Icon, label, meta }) {
  return (
    <div className="flex items-center gap-2.5 text-[12.5px] text-muted">
      <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-accent/10 text-accent ring-1 ring-accent/25 day:bg-white day:text-teal day:ring-teal/25"><Icon className="size-3.5" strokeWidth={2.2} /></span>
      <span className="font-medium text-fg">{label}</span>
      <span className="ml-auto truncate text-[11px] text-muted/70">{meta}</span>
    </div>
  );
}
function HRow({ dot, label, v }) {
  return <div className="flex items-center gap-2"><span className={cx("size-2 shrink-0 rounded-full", dot)} /><span className="min-w-0 flex-1 truncate text-muted">{label}</span><span className="font-medium tabular text-fg">{v}</span></div>;
}
function Donut({ parts, label, sub, size = 88, stroke = 10 }) {
  const total = Math.max(1, parts.reduce((n, p) => n + p.v, 0));
  const r = (size - stroke) / 2, c = 2 * Math.PI * r;
  let off = 0;
  return (
    <div className="relative grid shrink-0 place-items-center" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="currentColor" strokeOpacity="0.08" strokeWidth={stroke} className="text-fg" />
        {parts.map((p, i) => {
          const len = (p.v / total) * c;
          const el = <circle key={i} cx={size / 2} cy={size / 2} r={r} fill="none" stroke={p.c} strokeWidth={stroke} strokeDasharray={`${len} ${c - len}`} strokeDashoffset={-off} />;
          off += len;
          return el;
        })}
      </svg>
      <span className="absolute text-center"><span className="block font-display text-[19px] font-extrabold leading-none text-fg">{label}</span><span className="text-[10.5px] text-muted/80">{sub}</span></span>
    </div>
  );
}

// ── Live Instance Panel (slide-in drawer when clicking a Constellation node) ────────────────────
function LiveInstancePanel({ env, rows, onClose, onPick }) {
  const { go, setScope } = useShell();
  const row = env ? rows.find((r) => r.c.id === env.clientId) : null;
  const ep = row?.envPatch.find((p) => p.env.id === env?.id);
  const ue = row?.uptimeEnvs.find((u) => u.env === env?.name);
  const alarms = (row?.allOpenAlarms || []).filter((a) => a.env === env?.name);
  const sched = (row?.schedules || []).find((s) => s.enabled && s.environment === env?.name);
  const open = () => { setScope(env.clientId); go(envLink(env.clientId, env.id)); };

  return (
    <Drawer open={!!env} onClose={onClose} width={580} eyebrow={`Instance · ${env?.client || ""}`} title={env ? `${env.client} · ${env.name}` : ""}
      footer={<Button variant="primary" className="ml-auto" iconRight={ExternalLink} onClick={open}>Open in Fleet</Button>}>
      {env && (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center gap-2">
            <TierTag tier={env.tier} />
            <span className="flex items-center gap-1.5 text-[12.5px] text-muted"><StateDot state={env.state} size={7} />{STATE_LABEL[env.state] || env.state}</span>
            <span className="text-[12px] text-muted/80">· {env.hosts.length} servers{row?.c.cloud ? ` · ${row.c.cloud} ${row.c.region}` : ""}</span>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <MiniStat label="Patching" value={ep?.outstanding ? `${ep.outstanding} behind` : "Current"} tone={ep?.outstanding ? "warn" : "ok"} />
            <MiniStat label="Top CVSS" value={ep?.top ? ep.top.toFixed(1) : "–"} tone={ep?.top >= 9 ? "risk" : ep?.top ? "warn" : "ok"} mono />
            <MiniStat label="Uptime (30 days)" value={ue?.uptime_pct != null ? `${ue.uptime_pct}%` : "–"} sub={ue?.sla != null ? `SLA ${ue.sla}%` : undefined} />
            <MiniStat label="Schedule" value={sched ? `${sched.action || "Scheduled"} ${sched.time || ""}` : "None"} small />
          </div>

          <Section icon={CircleAlert} title="Open alarms" count={alarms.length}>
            {alarms.length ? alarms.map((a) => (
              <div key={a.id} className="flex items-center gap-2 py-1 text-[12.5px] text-fg">
                <span className={cx("size-2 rounded-full", a.severity === "critical" ? "bg-orange" : "bg-apricot")} />
                <span>{a.title}</span>
                {a.host && <span className="ml-auto font-mono text-[11px] text-muted">{a.host}</span>}
              </div>
            )) : <Empty>No open alarms</Empty>}
          </Section>

          <Section icon={ListTodo} title="Manual steps" count={(env.manualSteps || []).length}>
            {env.manualSteps?.length ? env.manualSteps.map((t) => (
              <div key={t} className="flex items-center gap-2 py-1 text-[12.5px] text-fg"><span className="size-1.5 rounded-full bg-accent" />{t}</div>
            )) : <Empty>None</Empty>}
          </Section>

          <Section icon={Ticket} title="Active ticket">
            {ep?.tickets?.length ? <JiraRow j={{ key: ep.tickets[0].jira_key, status: ep.tickets[0].status, title: ep.tickets[0].summary || ep.tickets[0].scope }} /> : <Empty>No open change ticket</Empty>}
          </Section>

          <Section icon={Server} title="Servers" count={env.servers.length}>
            <div className="divide-y divide-fg/[0.06] rounded-xl border border-fg/[0.08]">
              {env.servers.map((s) => {
                const u = row?.usageHosts.find((h) => h.host === s.host);
                return (
                  <div key={s.key || s.host} className="flex items-center gap-3 px-3 py-2 text-[12px]">
                    <StateDot state={s.state} size={7} />
                    <span className="font-mono text-fg">{s.host}</span>
                    <span className="text-muted/70">{s.domain}</span>
                    <span className="ml-auto tabular text-muted">{u?.cpu != null ? `${Math.round(u.cpu)}% CPU` : "–"}</span>
                  </div>
                );
              })}
            </div>
          </Section>

          {row && row.c.envs.length > 1 && (
            <div>
              <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-muted/80">Other instances at {env.client}</div>
              <div className="flex flex-wrap gap-2">
                {row.c.envs.filter((e) => e.id !== env.id).map((e) => (
                  <button key={e.id} onClick={() => onPick({ ...e, client: env.client, clientId: env.clientId })}
                    className="flex items-center gap-1.5 rounded-lg border border-fg/10 bg-fg/[0.03] px-2.5 py-1.5 text-[12px] text-fg hover:border-accent/50 day:bg-white">
                    <StateDot state={e.state} size={6} />{e.name}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </Drawer>
  );
}

// ── Next 24 hours ───────────────────────────────────────────────────────────────────────────────
function LiveNext24({ rows, stamp }) {
  const items = [];
  for (const r of rows) {
    for (const s of r.schedules) {
      if (!s.enabled) continue;
      items.push({
        key: `s-${r.c.id}-${s.id}`,
        title: `${r.c.name} · ${s.environment}`,
        detail: `${s.action || "Schedule"} · ${s.days || "daily"} ${s.time || ""}`.trim(),
        pill: s.time_zone || r.c.tz || "local",
        tone: "teal",
      });
    }
    for (const t of r.tickets) {
      if (t.status === "approved" || t.status === "pending") {
        items.push({
          key: `t-${r.c.id}-${t.id}`,
          title: `${r.c.name} · ${t.env}`,
          detail: `${t.jira_key} · ${t.status === "approved" ? "approved change window" : "awaiting approval"}`,
          pill: t.status,
          tone: t.status === "approved" ? "cyan" : "apricot",
        });
      }
    }
  }

  return (
    <Panel className="h-full">
      <PanelHead icon={Clock3} title="Next 24 hours" meta="Active schedules and change windows" />
      {!stamp ? <Loading /> : !items.length ? (
        <div className="px-5 pb-5"><EmptyBox>No scheduled windows or jobs in the next 24 hours.</EmptyBox></div>
      ) : (
        <div className="divide-y divide-fg/[0.06] px-5 pb-4">
          {items.slice(0, 8).map((it) => (
            <div key={it.key} className="flex flex-wrap items-center gap-3 py-2.5 text-[12.5px]">
              <span className="font-medium text-fg">{it.title}</span>
              <span className="text-muted/85">{it.detail}</span>
              <Pill tone={it.tone} className="ml-auto">{it.pill}</Pill>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}

// ── Exposure by component ───────────────────────────────────────────────────────────────────────
function LiveExposure({ rows, stamp }) {
  const byComp = new Map();
  for (const r of rows) {
    for (const p of r.envPatch) {
      for (const comp of p.comps) {
        const cur = byComp.get(comp) || { comp, envs: new Set(), score: 0 };
        cur.envs.add(`${r.c.id}|${p.env.name}`);
        cur.score = Math.max(cur.score, p.compScores[comp] || 0);
        byComp.set(comp, cur);
      }
    }
  }
  const list = [...byComp.values()]
    .map((x) => ({ name: COMP_NAME[x.comp] || x.comp, envs: x.envs.size, score: x.score }))
    .sort((a, b) => b.score - a.score || b.envs - a.envs);

  return (
    <Panel className="h-full">
      <PanelHead icon={Layers} title="Exposure by component" meta="Outstanding updates" />
      {!stamp ? <Loading /> : !list.length ? (
        <div className="px-5 pb-5"><EmptyBox>No outstanding component exposure.</EmptyBox></div>
      ) : (
        <div className="space-y-3.5 px-5 pb-5 pt-1">
          {list.map((x) => {
            const sev = SEV[severity(x.score)];
            return (
              <div key={x.name}>
                <div className="mb-1.5 flex items-baseline text-[12.5px]">
                  <span className="text-fg">{x.name}</span>
                  <span className="ml-2 text-[11px] text-muted/80">{x.envs} env{x.envs === 1 ? "" : "s"}</span>
                  <span className={cx("ml-auto font-mono text-[12px] tabular", sev.text)}>{x.score ? x.score.toFixed(1) : "–"}</span>
                </div>
                <div className="h-1.5 overflow-hidden rounded-full bg-fg/[0.06]">
                  <div className={cx("h-full rounded-full", sev.bg)} style={{ width: `${Math.min(100, Math.max(8, x.score * 10))}%` }} />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Panel>
  );
}

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "morning" : h < 18 ? "afternoon" : "evening";
}

function KpiStat({ icon: Icon, label, value, foot, bad }) {
  return (
    <Panel className={cx("p-4", bad && "ring-1 ring-orange/30")}>
      <div className="flex items-center gap-2 text-[12px] text-muted"><Icon className={cx("size-4", bad ? "text-risk" : "text-accent")} />{label}</div>
      <div className="mt-2 font-display text-[26px] font-extrabold text-fg">{value}</div>
      <div className="text-[11.5px] text-muted/80">{foot}</div>
    </Panel>
  );
}
