import { useState } from "react";
import { motion } from "motion/react";
import { Activity, BellRing, ExternalLink, Gauge, Waves, Cloud, Workflow, Radio, Settings2, HardDrive, ArrowUpDown, Cpu } from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { demoUsageHosts, demoHostSeries, demoAlarms, monitoringSource } from "../../shared/data.js";
import { Panel, PanelHead, Button, Pill, PageHeader, Segmented, inputCls } from "../kit.jsx";
import { useShell } from "../App.jsx";
import LiveMonitoring from "./LiveMonitoring.jsx";
import { MetricChart, DualSeriesChart, fmtBps, fmtIops } from "../parts/MetricChart.jsx";
import { useLive as useLiveMode } from "../../api/live.jsx";

export default function Monitoring() {
  return useLiveMode().live ? <LiveMonitoring /> : <DemoMonitoring />;
}

function DemoMonitoring() {
  const { go, askAgent } = useShell();
  const [range, setRange] = useState("6h");
  const [hostName, setHostName] = useState(demoUsageHosts[0]?.host || "");
  const [mount, setMount] = useState("/u01");
  const [ioUnit, setIoUnit] = useState("bps");
  const [acked, setAcked] = useState(() => new Set());

  const activeHost = demoUsageHosts.find((h) => h.host === hostName) || demoUsageHosts[0];
  const cpuS = demoHostSeries(activeHost.host, "cpu", range);
  const memS = demoHostSeries(activeHost.host, "mem", range);
  const diskS = demoHostSeries(activeHost.host, "disk", range, mount);
  const ioReadS = demoHostSeries(activeHost.host, ioUnit === "iops" ? "disk_read_iops" : "disk_read_bps", range);
  const ioWriteS = demoHostSeries(activeHost.host, ioUnit === "iops" ? "disk_write_iops" : "disk_write_bps", range);
  const netInS = demoHostSeries(activeHost.host, "net_in_bps", range);
  const netOutS = demoHostSeries(activeHost.host, "net_out_bps", range);

  const diskPct = activeHost.disk.find((d) => d.mount === mount)?.used_pct ?? activeHost.disk[0]?.used_pct;

  return (
    <div className="@container">
      <PageHeader eyebrow={<><Activity className="size-3.5" />Monitoring</>} title="Every instance, one view"
        sub="Metrics and alarms from the monitoring each client already has, next to patching and schedules. Today: OCI Monitoring."
        actions={<Button icon={ExternalLink} onClick={() => go("fleet")}>Open in OCI Console</Button>} />

      <Pipeline onConfigure={() => go("integrations")} />

      <div className="mt-4 space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-w-0 items-center gap-2 text-[12.5px]">
            <span className="font-medium text-muted">Server</span>
            <select aria-label="Server" value={activeHost.host} onChange={(e) => setHostName(e.target.value)}
              className={cx(inputCls, "h-9 w-auto max-w-full font-mono text-[12.5px]")}>
              {demoUsageHosts.map((h) => (
                <option key={h.host} value={h.host} className="bg-raised">{h.host} · {h.env} · {h.source.toUpperCase()}</option>
              ))}
            </select>
          </label>
          <div className="sm:ml-auto">
            <Segmented layoutId="mon-range" ariaLabel="Metric time range" value={range} onChange={setRange} options={["1h", "6h", "24h", "7d"]} />
          </div>
        </div>

        <Panel>
          <PanelHead icon={Gauge} title={<span>CPU usage <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>}
            meta={`${activeHost.env} · via ${activeHost.source === "oci" ? "OCI Monitoring" : "SSH"}`}
            action={<Pill tone={activeHost.cpu >= 85 ? "orange" : "teal"}>{activeHost.cpu.toFixed(1)}%</Pill>} />
          <MetricChart points={cpuS.points} stepSeconds={cpuS.step_seconds} range={range} threshold={85} heightClass="h-[160px] sm:h-[280px]" ariaLabel={`CPU usage for ${activeHost.host}`} />
        </Panel>

        <div className="grid grid-cols-1 gap-4 @4xl:grid-cols-2">
          <Panel>
            <PanelHead icon={Cpu} title={<span>Memory <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>}
              action={<div className="flex h-8 items-center"><Pill tone={activeHost.mem >= 90 ? "orange" : "teal"}>{activeHost.mem.toFixed(1)}%</Pill></div>} />
            <MetricChart points={memS.points} stepSeconds={memS.step_seconds} range={range} threshold={90} ariaLabel={`Memory usage for ${activeHost.host}`} />
          </Panel>

          <Panel>
            <PanelHead icon={HardDrive} title={<span>Disk usage <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>}
              action={
                <div className="flex h-8 flex-nowrap items-center gap-2">
                  <select aria-label="Disk mount" value={mount} onChange={(e) => setMount(e.target.value)}
                    className={cx(inputCls, "!h-8 !w-[92px] shrink-0 px-2 font-mono text-[12px]")}>
                    {activeHost.disk.map((d) => <option key={d.mount} value={d.mount} className="bg-raised">{d.mount}</option>)}
                  </select>
                  {diskPct != null && <Pill tone={diskPct >= 95 ? "orange" : diskPct >= 85 ? "apricot" : "teal"}>{diskPct.toFixed(1)}%</Pill>}
                </div>
              } />
            <MetricChart points={diskS.points} stepSeconds={diskS.step_seconds} range={range}
              thresholds={[{ value: 85, label: "warn 85%", tone: "apricot" }, { value: 95, label: "crit 95%", tone: "orange" }]}
              ariaLabel={`Disk usage for ${activeHost.host} (${mount})`} />
          </Panel>
        </div>

        <div className="grid grid-cols-1 gap-4 @4xl:grid-cols-2">
          <Panel>
            <PanelHead icon={HardDrive} title={<span>Disk activity <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>}
              action={<Segmented size="sm" layoutId="demo-io-unit" ariaLabel="Disk activity unit" value={ioUnit} onChange={setIoUnit} options={[{ value: "bps", label: "Throughput" }, { value: "iops", label: "IOPS" }]} />} />
            <DualSeriesChart series={[{ label: "Read", points: ioReadS.points }, { label: "Write", points: ioWriteS.points }]}
              stepSeconds={ioReadS.step_seconds} range={range} formatValue={ioUnit === "iops" ? fmtIops : fmtBps} ariaLabel={`Disk activity for ${activeHost.host}`} />
          </Panel>

          <Panel>
            <PanelHead icon={ArrowUpDown} title={<span>Network traffic <span className="ml-1 font-mono text-[13px] font-normal text-muted">{activeHost.host}</span></span>} />
            <DualSeriesChart series={[{ label: "In", points: netInS.points }, { label: "Out", points: netOutS.points }]}
              stepSeconds={netInS.step_seconds} range={range} formatValue={fmtBps} ariaLabel={`Network traffic for ${activeHost.host}`} />
          </Panel>
        </div>

        <div className="grid grid-cols-1 gap-3 @2xl:grid-cols-2 @5xl:grid-cols-3">
          {demoUsageHosts.map((h) => (
            <button key={h.host} type="button" onClick={() => setHostName(h.host)}
              className={cx("rounded-2xl border p-4 text-left transition-colors",
                h.host === activeHost.host ? "border-accent bg-accent/[0.06]" : h.alarms_open ? "border-orange/35 bg-orange/[0.04]" : "border-fg/[0.08] bg-surface hover:border-teal/50")}>
              <div className="flex items-center gap-2">
                <span className="font-mono text-[12.5px] font-medium text-fg">{h.host}</span>
                {h.alarms_open > 0 && <Pill tone="orange">{h.alarms_open} alarm</Pill>}
                <span className="ml-auto rounded border border-fg/10 px-1.5 py-0.5 font-mono text-[10px] uppercase text-muted">{h.source}</span>
              </div>
              <div className="mt-0.5 text-[11px] text-muted/75">{h.env}</div>
              <div className="mt-3 grid grid-cols-3 gap-2">
                <div><div className="text-[10px] uppercase text-muted/70">CPU</div><div className={cx("font-display text-[16px] font-bold tabular", h.cpu >= 85 ? "text-risk" : "text-fg")}>{h.cpu}%</div></div>
                <div><div className="text-[10px] uppercase text-muted/70">Memory</div><div className="font-display text-[16px] font-bold tabular text-fg">{h.mem}%</div></div>
                <div><div className="text-[10px] uppercase text-muted/70">Disk /u01</div><div className={cx("font-display text-[16px] font-bold tabular", h.disk[0].used_pct >= 85 ? "text-risk" : "text-fg")}>{h.disk[0].used_pct}%</div></div>
              </div>
              <div className="mt-2.5 grid grid-cols-2 gap-2 border-t border-fg/[0.06] pt-2 text-[11px]">
                <div><span className="block text-[10px] uppercase text-muted/70">Disk R / W</span><span className="font-mono tabular text-fg">{fmtBps(h.io.read_bps)} / {fmtBps(h.io.write_bps)}</span></div>
                <div><span className="block text-[10px] uppercase text-muted/70">Net In / Out</span><span className="font-mono tabular text-fg">{fmtBps(h.net.in_bps)} / {fmtBps(h.net.out_bps)}</span></div>
              </div>
            </button>
          ))}
        </div>

        <Panel>
          <PanelHead icon={BellRing} title="Alarms" meta={`${demoAlarms.length} open`} />
          <div className="space-y-2 px-4 pb-4">
            {demoAlarms.map((a) => {
              const isAcked = acked.has(a.id);
              return (
                <div key={a.id} className={cx("flex flex-wrap items-start gap-3 rounded-xl border px-3.5 py-3", a.severity === "critical" ? "border-orange/35 bg-orange/[0.05]" : "border-line bg-fg/[0.025]")}>
                  <span className={cx("mt-1.5 size-2 shrink-0 rounded-full", a.severity === "critical" ? "animate-pulse bg-orange" : "bg-apricot")} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[13px] font-medium text-fg">{a.title}</span>
                      <Pill tone={a.severity === "critical" ? "orange" : "apricot"}>{a.severity}</Pill>
                      <Pill tone="neutral">{a.source}</Pill>
                      {a.ticket && <span className="inline-flex items-center gap-1 rounded-full border border-accent/30 bg-accent/10 px-2 py-0.5 font-mono text-[11px] font-medium text-accent">{a.ticket.key}<ExternalLink className="size-3" /></span>}
                    </div>
                    <div className="mt-1 text-[11.5px] text-muted/80">{a.env} · <span className="font-mono">{a.host}</span> · {a.metric} {a.value}% (threshold {a.threshold}%)</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button size="sm" variant="cyan" onClick={() => askAgent(a.metric === "disk" ? `Clean up /u01 on ${a.host}` : `Why is ${a.host} CPU high?`)}>Investigate</Button>
                    <Button size="sm" disabled={isAcked} onClick={() => setAcked((s) => new Set([...s, a.id]))}>{isAcked ? "Acknowledged" : "Acknowledge"}</Button>
                  </div>
                </div>
              );
            })}
          </div>
        </Panel>
      </div>
    </div>
  );
}

function Pipeline({ onConfigure }) {
  const nodes = [
    { icon: Cloud, label: "OCI Monitoring", sub: "metrics + alarms" },
    { icon: Workflow, label: "Connector Hub", sub: "routes out of OCI" },
    { icon: Waves, label: "OCI Streaming", sub: "pegasus-metrics" },
    { icon: Radio, label: "Pegasus", sub: "this view", me: true },
  ];
  return (
    <Panel className="flex flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4">
      <div className="flex min-w-0 flex-1 items-center">
        {nodes.map((n, i) => (
          <div key={n.label} className="flex min-w-0 flex-1 items-center last:flex-none">
            <div className="flex items-center gap-2.5">
              <span className={cx("grid size-9 place-items-center rounded-xl ring-1", n.me ? "bg-accent/15 text-accent ring-accent/40 shadow-[0_0_20px_-4px_#00C6FF]" : "bg-fg/[0.04] text-muted ring-fg/10")}><n.icon className="size-4" /></span>
              <span className="whitespace-nowrap"><span className="block text-[12.5px] font-medium text-fg">{n.label}</span><span className="block text-[11px] text-muted/80">{n.sub}</span></span>
            </div>
            {i < nodes.length - 1 && (
              <div className="relative mx-3 h-px min-w-6 flex-1 bg-fg/10">
                {[0, 1].map((k) => (
                  <motion.span key={k} className="absolute -top-[2px] size-[5px] rounded-full bg-accent shadow-[0_0_8px_#00C6FF]"
                    animate={{ left: ["0%", "100%"], opacity: [0, 1, 0] }} transition={{ duration: 1.8, repeat: Infinity, delay: k * 0.9 + i * 0.3, ease: "linear" }} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      <div className="flex items-center gap-4 border-l border-fg/[0.07] pl-6 text-[12px]">
        <span className="flex items-center gap-1.5 text-accent"><span className="size-1.5 animate-pulse rounded-full bg-accent" />{monitoringSource.status}</span>
        <span className="text-muted/70">{monitoringSource.tenancies} tenancies · lag <span className="tabular text-fg">{monitoringSource.lag}</span></span>
        <Button size="sm" variant="ghost" icon={Settings2} onClick={onConfigure}>Configure</Button>
      </div>
    </Panel>
  );
}

const TIMES = ["1:12 PM", "2:12", "3:12", "4:12", "5:12", "6:12", "7:12 PM"];
function BigChart({ data }) {
  const day = useShell().theme === "day";
  const W = 680, H = 240;
  const { line, area } = sparkPath(data, W, H, 6);
  const [hi, setHi] = useState(null);
  const step = (W - 12) / (data.length - 1);
  const y = (v) => H - 6 - (v / 100) * (H - 12);
  return (
    <div className="px-5 pb-4">
      <div className="relative" onMouseLeave={() => setHi(null)}
        onMouseMove={(e) => { const r = e.currentTarget.getBoundingClientRect(); const i = Math.round(((e.clientX - r.left) / r.width) * (W - 12) / step); setHi(Math.max(0, Math.min(data.length - 1, i))); }}>
        <svg viewBox={`0 0 ${W} ${H}`} className="block w-full">
          <defs>
            <linearGradient id="bigfill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#FA9137" stopOpacity="0.35" /><stop offset="60%" stopColor="#0B89A1" stopOpacity="0.12" /><stop offset="100%" stopColor="#0B89A1" stopOpacity="0" /></linearGradient>
            <linearGradient id="bigline" x1="0" x2="1" y1="0" y2="0"><stop offset="0%" stopColor={day ? "#0B89A1" : "#00C6FF"} /><stop offset="70%" stopColor={day ? "#0B89A1" : "#00C6FF"} /><stop offset="100%" stopColor="#FA9137" /></linearGradient>
          </defs>
          {[0, 25, 50, 75].map((v) => (
            <g key={v}><line x1="0" x2={W} y1={y(v)} y2={y(v)} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} /><text x="4" y={y(v) - 4} className="fill-muted font-mono text-[10px]" opacity="0.45">{v}%</text></g>
          ))}
          <line x1="0" x2={W} y1={y(85)} y2={y(85)} stroke="#FA9137" strokeOpacity="0.7" strokeDasharray="5 4" />
          <rect x="40" y={y(85) - 17} width="84" height="15" rx="4" fill={day ? "#FDD8B9" : "#003C51"} fillOpacity={day ? 1 : 0.7} /><text x="46" y={y(85) - 6} className={day ? "fill-navy font-mono text-[10.5px]" : "fill-orange font-mono text-[10.5px]"}>alarm at 85%</text>
          <motion.path d={area} fill="url(#bigfill)" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 1 }} />
          <motion.path d={line} fill="none" stroke="url(#bigline)" strokeWidth="2.2" strokeLinecap="round" initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 1.6, ease }} />
          {hi != null && (
            <g>
              <line x1={6 + hi * step} x2={6 + hi * step} y1="0" y2={H} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />
              <circle cx={6 + hi * step} cy={y(data[hi])} r="4.5" fill={day ? "#FFFFFF" : "#003C51"} stroke={data[hi] >= 85 ? "#FA9137" : day ? "#0B89A1" : "#00C6FF"} strokeWidth="2" />
            </g>
          )}
        </svg>
        {hi != null && (
          <div className="pointer-events-none absolute top-1 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-[0_12px_30px_-8px_#003C51] day:shadow-pop"
            style={{ left: `calc(${((6 + hi * step) / W) * 100}% + ${hi > data.length * 0.7 ? -120 : 10}px)` }}>
            <div className="font-mono text-muted/80">{hi === data.length - 1 ? "now" : `${Math.round((data.length - 1 - hi) * 7.5)} min ago`}</div>
            <div className={cx("font-display text-[15px] font-bold tabular", data[hi] >= 85 ? "text-risk" : "text-fg")}>{data[hi].toFixed(1)}%</div>
          </div>
        )}
      </div>
      <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted/70">{TIMES.map((t) => <span key={t}>{t}</span>)}</div>
    </div>
  );
}

function HostTile({ h, i }) {
  const day = useShell().theme === "day";
  const hot = h.alarm === "critical";
  const cpu = h.cpu[h.cpu.length - 1], mem = h.mem[h.mem.length - 1];
  return (
    <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.1 + i * 0.05, ease, duration: 0.5 }}
      className={cx("rounded-2xl border p-4", hot ? "border-orange/30 bg-orange/[0.04]" : "border-fg/[0.08] bg-surface")}>
      <div className="flex items-center gap-2">
        <span className="font-mono text-[12.5px] text-fg">{h.host}</span>
        {h.alarm && <span className={cx("size-1.5 rounded-full", hot ? "bg-orange" : h.alarm === "warning" ? "bg-apricot" : "bg-silver")} />}
        <span className="ml-auto text-[11px] text-muted/80">{h.role}</span>
      </div>
      <div className="text-[11px] text-muted/70">{h.env}</div>
      <div className="mt-3 grid grid-cols-2 gap-3">
        <Metric label="CPU" v={cpu} data={h.cpu} color={hot ? "#FA9137" : day ? "#0B89A1" : "#00C6FF"} id={`c${i}`} />
        <Metric label="Memory" v={mem} data={h.mem} color="#0B89A1" id={`m${i}`} />
      </div>
      <div className="mt-3">
        <div className="mb-1 flex justify-between text-[11px]"><span className="text-muted/80">/u01 block volume</span><span className={cx("tabular", h.disk >= 85 ? "text-risk" : "text-muted")}>{h.disk}%</span></div>
        <div className="h-1.5 overflow-hidden rounded-full bg-fg/[0.06]">
          <motion.div className={cx("h-full rounded-full", h.disk >= 85 ? "bg-orange" : "bg-teal")} initial={{ width: 0 }} animate={{ width: `${h.disk}%` }} transition={{ duration: 1, ease, delay: 0.2 }} />
        </div>
      </div>
    </motion.div>
  );
}

function Metric({ label, v, data, color, id }) {
  return (
    <div>
      <div className="flex items-baseline justify-between"><span className="text-[10.5px] uppercase tracking-wider text-muted/70">{label}</span><span className={cx("font-display text-[15px] font-bold tabular", v >= 85 ? "text-risk" : "text-fg")}>{Math.round(v)}%</span></div>
      <Sparkline id={id} data={data} width={130} height={30} stroke={color} />
    </div>
  );
}
