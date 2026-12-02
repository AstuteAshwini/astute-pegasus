// Live time-series chart for host metrics (GET /api/clients/<cid>/metrics).
// Brand colours only (enforced by brand-lint.mjs). Gaps are left out, never zero-filled.
import { useEffect, useId, useState } from "react";
import { Gauge, Cpu, HardDrive, ArrowUpDown } from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { get } from "../../api/client.js";
import { ago } from "../../api/live.jsx";
import { useShell } from "../App.jsx";
import { Panel, PanelHead, Pill, Segmented, inputCls } from "../kit.jsx";
import { useGet } from "../liveKit.jsx";

export function fmtBps(v) {
  if (v == null || Number.isNaN(v)) return "–";
  if (v < 1024) return `${Math.round(v)} B/s`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB/s`;
  if (v < 1024 * 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB/s`;
  return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB/s`;
}

export function fmtIops(v) {
  if (v == null || Number.isNaN(v)) return "–";
  return `${Math.round(v)} IOPS`;
}

function fmtPointTime(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function buildTimeTicks(t0, t1, range) {
  const span = Math.max(0, t1 - t0);
  const crossesMidnight = new Date(t0).toDateString() !== new Date(t1).toDateString();
  const fmt = (ms) => {
    const d = new Date(ms);
    if (range === "7d" || range === "30d") {
      return d.toLocaleDateString([], { month: "short", day: "numeric" });
    }
    if (crossesMidnight) {
      return d.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    }
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  };
  const fracs = span < 60_000
    ? [0]
    : span < 10 * 60_000
      ? [0, 1]
      : span < 45 * 60_000
        ? [0, 0.5, 1]
        : [0, 0.25, 0.5, 0.75, 1];

  const out = [];
  const seen = new Set();
  for (const f of fracs) {
    const label = fmt(t0 + f * span);
    if (!seen.has(label)) {
      seen.add(label);
      out.push(label);
    }
  }
  return out;
}

// Normalized 0..100 SVG coordinates (preserveAspectRatio="none" plot).
function buildNormalizedSegments(points, stepSeconds, yMax) {
  const valid = points.filter((p) => p.avg != null);
  if (!valid.length) return { segs: [], coords: [], t0: 0, t1: 0 };
  const t0 = new Date(valid[0].t).getTime();
  const t1 = new Date(valid[valid.length - 1].t).getTime();
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xOf = (ms) => (valid.length === 1 ? 50 : ((ms - t0) / span) * 100);
  const yOf = (v) => 100 - (Math.max(0, Math.min(yMax, v)) / yMax) * 100;

  const segs = [];
  let cur = [];
  const coords = [];
  for (let i = 0; i < valid.length; i++) {
    const p = valid[i];
    const ms = new Date(p.t).getTime();
    const pt = { x: xOf(ms), y: yOf(p.avg), p, ms };
    coords.push(pt);
    if (cur.length && ms - cur[cur.length - 1].ms > gapMs) {
      segs.push(cur);
      cur = [pt];
    } else {
      cur.push(pt);
    }
  }
  if (cur.length) segs.push(cur);
  return { segs, coords, t0, t1 };
}

function segPath(seg) {
  if (seg.length < 2) return { line: "", area: "" };
  let d = `M${seg[0].x.toFixed(2)},${seg[0].y.toFixed(2)}`;
  for (let i = 1; i < seg.length; i++) {
    const [x0, y0] = [seg[i - 1].x, seg[i - 1].y];
    const [x1, y1] = [seg[i].x, seg[i].y];
    const mx = (x0 + x1) / 2;
    d += ` C${mx.toFixed(2)},${y0.toFixed(2)} ${mx.toFixed(2)},${y1.toFixed(2)} ${x1.toFixed(2)},${y1.toFixed(2)}`;
  }
  return { line: d, area: `${d} L${seg[seg.length - 1].x.toFixed(2)},100 L${seg[0].x.toFixed(2)},100 Z` };
}

export function MetricChart({
  points = [],
  stepSeconds = 300,
  range = "6h",
  unit = "%",
  threshold = 85,
  thresholds = null,
  loading = false,
  emptyText = "No data collected yet.",
  heightClass = "h-[160px] sm:h-[220px]",
  ariaLabel = "Metric history chart",
  labelBgClass = "bg-surface",
}) {
  const day = useShell().theme === "day";
  const gid = useId().replace(/:/g, "");
  const [hi, setHi] = useState(null);
  const isPct = unit === "%";
  const maxVal = isPct ? 100 : Math.max(4, ...points.map((p) => p.max ?? p.avg ?? 0)) * 1.15;

  if (loading && !points.length) {
    return <div className={cx("flex items-center justify-center text-[12.5px] text-muted", heightClass)}>Loading metrics…</div>;
  }

  const { segs, coords, t0, t1 } = buildNormalizedSegments(points, stepSeconds, maxVal);
  if (!coords.length) {
    return (
      <div className={cx("mx-5 mb-5 flex items-center justify-center rounded-xl border border-dashed border-fg/10 text-[13px] text-muted/80", heightClass)}>
        {emptyText}
      </div>
    );
  }

  const ticks = isPct ? [0, 25, 50, 75] : [0, maxVal * 0.25, maxVal * 0.5, maxVal * 0.75].map((v) => Number(v.toFixed(1)));
  const axisTimes = buildTimeTicks(t0, t1, range);
  const activeThresholds = isPct
    ? (thresholds || (threshold != null ? [{ value: threshold, label: `alarm at ${threshold}%`, tone: "orange" }] : []))
    : [];
  const topThreshold = activeThresholds.length ? Math.min(...activeThresholds.map((t) => t.value)) : null;

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const pctX = Math.max(0, Math.min(100, ((e.clientX - r.left) / r.width) * 100));
    let best = 0;
    let bestD = Infinity;
    for (let i = 0; i < coords.length; i++) {
      const d = Math.abs(coords[i].x - pctX);
      if (d < bestD) { bestD = d; best = i; }
    }
    setHi(best);
  };

  const active = hi != null ? coords[hi] : null;
  const strokeColor = day ? "#0B89A1" : "#00C6FF";

  return (
    <div className="px-5 pb-4">
      <div className={cx("relative", heightClass)} onMouseLeave={() => setHi(null)} onMouseMove={onMove}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="block h-full w-full overflow-visible" role="img" aria-label={ariaLabel}>
          <defs>
            <linearGradient id={`fill-${gid}`} x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stopColor="#00C6FF" stopOpacity="0.28" />
              <stop offset="100%" stopColor="#0B89A1" stopOpacity="0" />
            </linearGradient>
          </defs>
          {ticks.map((v) => {
            const yPos = 100 - (v / maxVal) * 100;
            return <line key={v} x1="0" x2="100" y1={yPos} y2={yPos} vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />;
          })}
          {activeThresholds.map((t) => (
            <line key={t.value} x1="0" x2="100" y1={100 - t.value} y2={100 - t.value} vectorEffect="non-scaling-stroke"
              stroke={t.tone === "apricot" ? "#FBB273" : "#FA9137"} strokeOpacity="0.75" strokeDasharray="5 4" />
          ))}
          {segs.map((seg, idx) => {
            if (seg.length < 2) return null;
            const { line, area } = segPath(seg);
            return (
              <g key={idx}>
                <path d={area} fill={`url(#fill-${gid})`} />
                <path d={line} fill="none" stroke={strokeColor} strokeWidth="2.2" vectorEffect="non-scaling-stroke" strokeLinecap="round" />
              </g>
            );
          })}
          {active && (
            <line x1={active.x} x2={active.x} y1="0" y2="100" vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />
          )}
        </svg>

        {/* Fixed-size HTML Y-axis labels */}
        {ticks.map((v) => (
          <span key={v} className={cx("pointer-events-none absolute left-1 z-[1] -translate-y-full rounded px-1 py-0.5 font-mono text-[11px] leading-none text-muted/75", labelBgClass)}
            style={{ top: `${100 - (v / maxVal) * 100}%`, marginTop: -1 }}>
            {v}{unit}
          </span>
        ))}

        {/* Fixed-size threshold tags */}
        {activeThresholds.map((t, idx) => {
          const below = t.value >= 92;
          const alignRight = activeThresholds.length > 1 && idx % 2 === 1;
          return (
            <span key={t.value}
              className={cx("pointer-events-none absolute z-[1] rounded px-1.5 py-0.5 font-mono text-[11px] leading-tight",
                alignRight ? "right-2" : "left-10",
                !below && "-translate-y-full",
                t.tone === "apricot" ? "bg-navy/80 text-warn day:bg-peach day:text-navy" : "bg-navy/80 text-orange day:bg-peach day:text-navy")}
              style={{ top: `${100 - t.value}%`, marginTop: below ? 2 : -2 }}>
              {t.label}
            </span>
          );
        })}

        {/* Single-point markers (HTML so they stay circular) */}
        {segs.map((seg, idx) => seg.length === 1 && (
          <span key={idx} className="pointer-events-none absolute size-2 -translate-x-1/2 -translate-y-1/2 rounded-full"
            style={{ left: `${seg[0].x}%`, top: `${seg[0].y}%`, background: strokeColor }} />
        ))}

        {/* Active hover dot */}
        {active && (
          <span className="pointer-events-none absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 bg-navy day:bg-white"
            style={{
              left: `${active.x}%`,
              top: `${active.y}%`,
              borderColor: topThreshold != null && active.p.avg >= topThreshold ? "#FA9137" : strokeColor,
            }} />
        )}

        {active && (
          <div className="pointer-events-none absolute top-1 z-10 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
            style={{ left: `calc(${active.x}% + ${active.x > 70 ? -148 : 10}px)` }}>
            <div className="font-mono text-muted/80">{fmtPointTime(active.p.t)}</div>
            <div className={cx("font-display text-[15px] font-bold tabular", topThreshold != null && active.p.avg >= topThreshold ? "text-risk" : "text-fg")}>
              {active.p.avg.toFixed(1)}{unit} <span className="text-[11px] font-normal text-muted">avg</span>
            </div>
            {active.p.max != null && active.p.max !== active.p.avg && (
              <div className="font-mono text-[11px] text-muted">peak {active.p.max.toFixed(1)}{unit}</div>
            )}
          </div>
        )}
      </div>
      <div className="mt-1.5 flex justify-between font-mono text-[11px] text-muted/70">
        {axisTimes.map((t, i) => <span key={i}>{t}</span>)}
      </div>
    </div>
  );
}

// Fetch disk activity (bps or iops) and network traffic (bps) for a single host.
export function useHostTraffic(cid, host, range, ioUnit = "bps") {
  const [io, setIo] = useState({ read: [], write: [], step: 300, loading: false });
  const [net, setNet] = useState({ inPts: [], outPts: [], step: 300, loading: false });

  useEffect(() => {
    if (!cid || !host) {
      setIo({ read: [], write: [], step: 300, loading: false });
      return;
    }
    let stop = false;
    setIo((prev) => ({ ...prev, loading: true }));
    const mRead = ioUnit === "iops" ? "disk_read_iops" : "disk_read_bps";
    const mWrite = ioUnit === "iops" ? "disk_write_iops" : "disk_write_bps";
    Promise.all([
      get(`/api/clients/${cid}/metrics?host=${encodeURIComponent(host)}&metric=${mRead}&range=${range}`).catch(() => null),
      get(`/api/clients/${cid}/metrics?host=${encodeURIComponent(host)}&metric=${mWrite}&range=${range}`).catch(() => null),
    ]).then(([r, w]) => {
      if (!stop) {
        setIo({
          read: r?.points || [],
          write: w?.points || [],
          step: r?.step_seconds || w?.step_seconds || 300,
          loading: false,
        });
      }
    });
    return () => { stop = true; };
  }, [cid, host, range, ioUnit]);

  useEffect(() => {
    if (!cid || !host) {
      setNet({ inPts: [], outPts: [], step: 300, loading: false });
      return;
    }
    let stop = false;
    setNet((prev) => ({ ...prev, loading: true }));
    Promise.all([
      get(`/api/clients/${cid}/metrics?host=${encodeURIComponent(host)}&metric=net_in_bps&range=${range}`).catch(() => null),
      get(`/api/clients/${cid}/metrics?host=${encodeURIComponent(host)}&metric=net_out_bps&range=${range}`).catch(() => null),
    ]).then(([i, o]) => {
      if (!stop) {
        setNet({
          inPts: i?.points || [],
          outPts: o?.points || [],
          step: i?.step_seconds || o?.step_seconds || 300,
          loading: false,
        });
      }
    });
    return () => { stop = true; };
  }, [cid, host, range]);

  return { io, net };
}

// Two-line chart (e.g. Disk read/write or Network in/out) with legend and dynamic Y scale.
export function DualSeriesChart({ series = [], stepSeconds = 300, range = "6h", formatValue = fmtBps, loading = false, emptyText = "No data collected yet.", ariaLabel = "Traffic chart" }) {
  const day = useShell().theme === "day";
  const [hiRatio, setHiRatio] = useState(null);

  const palette = [day ? "#0B89A1" : "#00C6FF", "#FA9137"];
  const allValid = series.flatMap((s) => (s.points || []).filter((p) => p.avg != null));
  const allTimes = allValid.map((p) => new Date(p.t).getTime());

  const legend = (
    <div className="mb-2 flex flex-wrap items-center gap-4 px-5 text-[11.5px] text-muted">
      {series.map((s, idx) => (
        <span key={s.label} className="inline-flex items-center gap-1.5">
          <span className="size-2.5 rounded-full" style={{ background: palette[idx % palette.length] }} />
          <span className="text-fg">{s.label}</span>
        </span>
      ))}
    </div>
  );

  if (loading && !allTimes.length) {
    return (
      <div className="pb-4">
        {legend}
        <div className="flex h-[160px] sm:h-[220px] items-center justify-center text-[12.5px] text-muted">Loading metrics…</div>
      </div>
    );
  }

  if (!allTimes.length) {
    return (
      <div className="pb-4">
        {legend}
        <div className="mx-5 flex h-[160px] sm:h-[220px] items-center justify-center rounded-xl border border-dashed border-fg/10 text-[13px] text-muted/80">
          {emptyText}
        </div>
      </div>
    );
  }

  const maxVal = Math.max(1, ...allValid.map((p) => p.max ?? p.avg ?? 0)) * 1.15;
  const yPct = (v) => 100 - (Math.max(0, Math.min(maxVal, v)) / maxVal) * 100;
  const t0 = Math.min(...allTimes);
  const t1 = Math.max(...allTimes);
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xPct = (ms) => (span <= 1 ? 50 : ((ms - t0) / span) * 100);

  const ticks = [0, 0.25, 0.5, 0.75].map((f) => maxVal * f);
  const axisTimes = buildTimeTicks(t0, t1, range);

  const activeMs = hiRatio != null ? t0 + hiRatio * span : null;
  const activeVals = activeMs != null ? series.map((s, idx) => {
    const valid = (s.points || []).filter((p) => p.avg != null);
    let best = null, bestD = Infinity;
    for (const p of valid) {
      const d = Math.abs(new Date(p.t).getTime() - activeMs);
      if (d < bestD) { bestD = d; best = p; }
    }
    return { label: s.label, color: palette[idx % palette.length], point: best };
  }).filter((v) => v.point) : [];

  return (
    <div className="pb-4">
      {legend}
      <div className="px-5">
        <div className="relative h-[160px] sm:h-[220px]" onMouseLeave={() => setHiRatio(null)}
          onMouseMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            setHiRatio(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)));
          }}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="block h-full w-full overflow-visible" role="img" aria-label={ariaLabel}>
            {ticks.map((v, ti) => (
              <line key={ti} x1="0" x2="100" y1={yPct(v)} y2={yPct(v)} vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />
            ))}
            {series.map((s, idx) => {
              const color = palette[idx % palette.length];
              const valid = (s.points || []).filter((p) => p.avg != null);
              const segs = [];
              let cur = [];
              for (const p of valid) {
                const ms = new Date(p.t).getTime();
                const pt = { x: xPct(ms), y: yPct(p.avg), ms };
                if (cur.length && ms - cur[cur.length - 1].ms > gapMs) { segs.push(cur); cur = [pt]; }
                else cur.push(pt);
              }
              if (cur.length) segs.push(cur);
              return (
                <g key={s.label}>
                  {segs.map((seg, si) => seg.length >= 2 && (
                    <path key={si} d={segPath(seg).line} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinecap="round" />
                  ))}
                </g>
              );
            })}
            {hiRatio != null && <line x1={hiRatio * 100} x2={hiRatio * 100} y1="0" y2="100" vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />}
          </svg>

          {/* Fixed-size HTML Y-axis labels */}
          {ticks.map((v, ti) => (
            <span key={ti} className="pointer-events-none absolute left-1 z-[1] -translate-y-full rounded bg-surface px-1 py-0.5 font-mono text-[11px] leading-none text-muted/75"
              style={{ top: `${yPct(v)}%`, marginTop: -1 }}>
              {formatValue(v)}
            </span>
          ))}

          {/* Single-point markers */}
          {series.map((s, idx) => {
            const valid = (s.points || []).filter((p) => p.avg != null);
            if (valid.length !== 1) return null;
            const ms = new Date(valid[0].t).getTime();
            return (
              <span key={s.label} className="pointer-events-none absolute size-2 -translate-x-1/2 -translate-y-1/2 rounded-full"
                style={{ left: `${xPct(ms)}%`, top: `${yPct(valid[0].avg)}%`, background: palette[idx % palette.length] }} />
            );
          })}

          {hiRatio != null && activeVals.length > 0 && (
            <div className="pointer-events-none absolute top-1 z-10 min-w-44 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
              style={{ left: `calc(${hiRatio * 100}% + ${hiRatio > 0.65 ? -190 : 12}px)` }}>
              <div className="mb-1 font-mono text-muted/80">{fmtPointTime(activeVals[0].point.t)}</div>
              {activeVals.map((v) => (
                <div key={v.label} className="flex items-center gap-2">
                  <span className="size-2 rounded-full" style={{ background: v.color }} />
                  <span className="text-fg">{v.label}</span>
                  <span className="ml-auto font-mono tabular text-fg">{formatValue(v.point.avg)}</span>
                </div>
              ))}
            </div>
          )}
        </div>
        <div className="mt-1.5 flex justify-between font-mono text-[11px] text-muted/70">
          {axisTimes.map((t, i) => <span key={i}>{t}</span>)}
        </div>
      </div>
    </div>
  );
}

// Multi-host overlay chart for EnvDrawer Monitoring tab.
export const HOST_COLORS = ["#0B89A1", "#003C51", "#FBB273", "#00C6FF", "#6D6E71", "#FA9137"];

export function MultiHostChart({ seriesList = [], stepSeconds = 300, range = "6h", threshold = 85, focus, hidden = {}, onFocus, loading = false }) {
  const day = useShell().theme === "day";
  const [hiRatio, setHiRatio] = useState(null);
  const yPct = (v) => 100 - v;

  const shown = seriesList.filter((s) => !hidden[s.host]);
  const allTimes = shown.flatMap((s) => (s.points || []).filter((p) => p.avg != null).map((p) => new Date(p.t).getTime()));

  if (loading && !allTimes.length) {
    return <div className="flex h-[160px] sm:h-[220px] items-center justify-center text-[12.5px] text-muted">Loading environment metrics…</div>;
  }
  if (!allTimes.length) {
    return (
      <div className="flex h-[160px] sm:h-[220px] items-center justify-center rounded-xl border border-dashed border-fg/10 text-[13px] text-muted/80">
        No data collected yet.
      </div>
    );
  }

  const t0 = Math.min(...allTimes);
  const t1 = Math.max(...allTimes);
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xPct = (ms) => (span <= 1 ? 50 : ((ms - t0) / span) * 100);

  const axisTimes = buildTimeTicks(t0, t1, range);

  const activeMs = hiRatio != null ? t0 + hiRatio * span : null;
  const activeVals = activeMs != null ? shown.map((s) => {
    const valid = (s.points || []).filter((p) => p.avg != null);
    let best = null, bestD = Infinity;
    for (const p of valid) {
      const d = Math.abs(new Date(p.t).getTime() - activeMs);
      if (d < bestD) { bestD = d; best = p; }
    }
    return { host: s.host, idx: seriesList.indexOf(s), point: best };
  }).filter((v) => v.point) : [];

  return (
    <div>
      <div className="relative h-[160px] sm:h-[220px]" onMouseLeave={() => setHiRatio(null)}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          setHiRatio(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)));
        }}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="block h-full w-full overflow-visible" role="img" aria-label="Environment host metrics chart">
          {[0, 25, 50, 75, 100].map((v) => (
            <line key={v} x1="0" x2="100" y1={yPct(v)} y2={yPct(v)} vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />
          ))}
          {threshold != null && <line x1="0" x2="100" y1={yPct(threshold)} y2={yPct(threshold)} vectorEffect="non-scaling-stroke" stroke="#FA9137" strokeOpacity="0.7" strokeDasharray="5 4" />}
          {shown.map((s) => {
            const i = seriesList.indexOf(s);
            const color = day && i === 1 ? "#003C51" : !day && i === 1 ? "#E6F4F1" : HOST_COLORS[i % HOST_COLORS.length];
            const valid = (s.points || []).filter((p) => p.avg != null);
            const segs = [];
            let cur = [];
            for (const p of valid) {
              const ms = new Date(p.t).getTime();
              const pt = { x: xPct(ms), y: yPct(p.avg), ms };
              if (cur.length && ms - cur[cur.length - 1].ms > gapMs) { segs.push(cur); cur = [pt]; }
              else cur.push(pt);
            }
            if (cur.length) segs.push(cur);
            const dim = focus && focus !== s.host;
            return (
              <g key={s.host} className="cursor-pointer" onClick={() => onFocus?.(focus === s.host ? null : s.host)}>
                {segs.map((seg, si) => seg.length >= 2 && (
                  <path key={si} d={segPath(seg).line} fill="none" stroke={color} strokeWidth={focus === s.host ? 3 : 1.8} vectorEffect="non-scaling-stroke" strokeOpacity={dim ? 0.2 : 1} strokeLinecap="round" />
                ))}
              </g>
            );
          })}
          {hiRatio != null && <line x1={hiRatio * 100} x2={hiRatio * 100} y1="0" y2="100" vectorEffect="non-scaling-stroke" stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />}
        </svg>

        {[0, 25, 50, 75].map((v) => (
          <span key={v} className="pointer-events-none absolute left-1 z-[1] -translate-y-full rounded bg-well px-1 py-0.5 font-mono text-[11px] leading-none text-muted/75 day:bg-white"
            style={{ top: `${yPct(v)}%`, marginTop: -1 }}>
            {v}%
          </span>
        ))}

        {hiRatio != null && activeVals.length > 0 && (
          <div className="pointer-events-none absolute top-1 z-10 min-w-44 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
            style={{ left: `calc(${hiRatio * 100}% + ${hiRatio > 0.65 ? -190 : 12}px)` }}>
            <div className="mb-1 font-mono text-muted/80">{fmtPointTime(activeVals[0].point.t)}</div>
            {activeVals.map(({ host, idx, point }) => (
              <div key={host} className="flex items-center gap-2">
                <span className="size-2 rounded-full" style={{ background: HOST_COLORS[idx % HOST_COLORS.length] }} />
                <span className="font-mono text-fg">{host}</span>
                <span className={cx("ml-auto tabular", threshold != null && point.avg >= threshold ? "font-semibold text-risk day:text-navy" : "text-fg")}>
                  {point.avg.toFixed(1)}%
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="mt-1.5 flex justify-between font-mono text-[11px] text-muted/70">
        {axisTimes.map((t, i) => <span key={i}>{t}</span>)}
      </div>
    </div>
  );
}

// Five-panel host metrics view: CPU (full width), Memory + Disk usage, Disk activity + Network traffic.
// Each panel fetches its own series via useGet in parallel and renders its own loading/empty state.
export function HostMetricsGrid({ cid, hostObj, range = "6h", columns = 2, every = 30000 }) {
  const host = hostObj?.host || null;
  const availableMounts = (hostObj?.disk || []).map((d) => d.mount);
  const [mount, setMount] = useState("/u01");
  const activeMount = availableMounts.includes(mount) ? mount : (availableMounts[0] || "/u01");
  const [ioUnit, setIoUnit] = useState("bps");
  const ioLayoutId = useId();

  const metricUrl = (m, extra = "") => (cid && host ? `/api/clients/${cid}/metrics?host=${encodeURIComponent(host)}&metric=${m}&range=${range}${extra}` : null);

  const cpuQ = useGet(metricUrl("cpu"), { every });
  const memQ = useGet(metricUrl("mem"), { every });
  const diskQ = useGet(metricUrl("disk", activeMount ? `&mount=${encodeURIComponent(activeMount)}` : ""), { every });
  const ioReadQ = useGet(metricUrl(ioUnit === "iops" ? "disk_read_iops" : "disk_read_bps"), { every });
  const ioWriteQ = useGet(metricUrl(ioUnit === "iops" ? "disk_write_iops" : "disk_write_bps"), { every });
  const netInQ = useGet(metricUrl("net_in_bps"), { every });
  const netOutQ = useGet(metricUrl("net_out_bps"), { every });

  if (!host) return null;

  const diskPct = hostObj?.disk?.find((d) => d.mount === activeMount)?.used_pct ?? null;
  const rowCls = columns === 1 ? "grid grid-cols-1 gap-4" : "grid grid-cols-1 gap-4 @4xl:grid-cols-2";
  const cpuMeta = [
    hostObj?.env,
    hostObj?.source ? `via ${hostObj.source === "oci" ? "OCI Monitoring" : "SSH"}` : null,
    hostObj?.sampled_at ? `sampled ${ago(hostObj.sampled_at)}` : null,
  ].filter(Boolean).join(" · ");

  return (
    <div className="space-y-4">
      {/* 1. CPU usage — full width */}
      <Panel>
        <PanelHead icon={Gauge}
          title={<span>CPU usage <span className="ml-1 font-mono text-[13px] font-normal text-muted">{host}</span></span>}
          meta={cpuMeta}
          action={hostObj?.cpu != null && <Pill tone={hostObj.cpu >= 85 ? "orange" : "teal"}>{hostObj.cpu.toFixed(1)}%</Pill>} />
        <MetricChart
          points={cpuQ.data?.points || []}
          stepSeconds={cpuQ.data?.step_seconds || 300}
          range={range}
          threshold={85}
          loading={cpuQ.loading}
          heightClass="h-[160px] sm:h-[280px]"
          ariaLabel={`CPU usage for ${host}`}
          emptyText="No data collected yet."
        />
      </Panel>

      {/* 2. Memory + Disk usage */}
      <div className={rowCls}>
        <Panel>
          <PanelHead icon={Cpu}
            title={<span>Memory <span className="ml-1 font-mono text-[13px] font-normal text-muted">{host}</span></span>}
            action={<div className="flex h-8 items-center">{hostObj?.mem != null && <Pill tone={hostObj.mem >= 90 ? "orange" : "teal"}>{hostObj.mem.toFixed(1)}%</Pill>}</div>} />
          <MetricChart
            points={memQ.data?.points || []}
            stepSeconds={memQ.data?.step_seconds || 300}
            range={range}
            threshold={90}
            loading={memQ.loading}
            ariaLabel={`Memory usage for ${host}`}
            emptyText="No data collected yet."
          />
        </Panel>

        <Panel>
          <PanelHead icon={HardDrive}
            title={<span>Disk usage <span className="ml-1 font-mono text-[13px] font-normal text-muted">{host}</span></span>}
            meta={availableMounts.length === 1 ? activeMount : undefined}
            action={
              <div className="flex h-8 flex-nowrap items-center gap-2">
                {availableMounts.length > 1 && (
                  <select aria-label="Disk mount" value={activeMount} onChange={(e) => setMount(e.target.value)}
                    className={cx(inputCls, "!h-8 !w-[92px] shrink-0 px-2 font-mono text-[12px]")}>
                    {availableMounts.map((m) => <option key={m} value={m} className="bg-raised">{m}</option>)}
                  </select>
                )}
                {diskPct != null && (
                  <Pill tone={diskPct >= 95 ? "orange" : diskPct >= 85 ? "apricot" : "teal"}>{diskPct.toFixed(1)}%</Pill>
                )}
              </div>
            } />
          <MetricChart
            points={diskQ.data?.points || []}
            stepSeconds={diskQ.data?.step_seconds || 300}
            range={range}
            thresholds={[
              { value: 85, label: "warn 85%", tone: "apricot" },
              { value: 95, label: "crit 95%", tone: "orange" },
            ]}
            loading={diskQ.loading}
            ariaLabel={`Disk usage for ${host} (${activeMount})`}
            emptyText="No data collected yet."
          />
        </Panel>
      </div>

      {/* 3. Disk activity + Network traffic */}
      <div className={rowCls}>
        <Panel>
          <PanelHead icon={HardDrive}
            title={<span>Disk activity <span className="ml-1 font-mono text-[13px] font-normal text-muted">{host}</span></span>}
            action={
              <Segmented size="sm" layoutId={`io-unit-${ioLayoutId}`} ariaLabel="Disk activity unit" value={ioUnit} onChange={setIoUnit}
                options={[{ value: "bps", label: "Throughput" }, { value: "iops", label: "IOPS" }]} />
            } />
          <DualSeriesChart
            series={[
              { label: "Read", points: ioReadQ.data?.points || [] },
              { label: "Write", points: ioWriteQ.data?.points || [] },
            ]}
            stepSeconds={ioReadQ.data?.step_seconds || ioWriteQ.data?.step_seconds || 300}
            range={range}
            formatValue={ioUnit === "iops" ? fmtIops : fmtBps}
            loading={ioReadQ.loading || ioWriteQ.loading}
            ariaLabel={`Disk activity for ${host}`}
          />
        </Panel>

        <Panel>
          <PanelHead icon={ArrowUpDown}
            title={<span>Network traffic <span className="ml-1 font-mono text-[13px] font-normal text-muted">{host}</span></span>} />
          <DualSeriesChart
            series={[
              { label: "In", points: netInQ.data?.points || [] },
              { label: "Out", points: netOutQ.data?.points || [] },
            ]}
            stepSeconds={netInQ.data?.step_seconds || netOutQ.data?.step_seconds || 300}
            range={range}
            formatValue={fmtBps}
            loading={netInQ.loading || netOutQ.loading}
            ariaLabel={`Network traffic for ${host}`}
          />
        </Panel>
      </div>
    </div>
  );
}
