// Live time-series chart for host metrics (GET /api/clients/<cid>/metrics).
// Brand colours only (enforced by brand-lint.mjs). Gaps are left out, never zero-filled.
import { useEffect, useId, useState } from "react";
import { cx } from "../../shared/ui.jsx";
import { get } from "../../api/client.js";
import { useShell } from "../App.jsx";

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

function fmtAxisTime(iso, range) {
  if (!iso) return "";
  const d = new Date(iso);
  if (range === "7d" || range === "30d") return d.toLocaleDateString([], { month: "short", day: "numeric" });
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function fmtPointTime(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function buildSegments(points, stepSeconds, W, H, pad, yMax) {
  const valid = points.filter((p) => p.avg != null);
  if (!valid.length) return { segs: [], coords: [] };
  const t0 = new Date(valid[0].t).getTime();
  const t1 = new Date(valid[valid.length - 1].t).getTime();
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xOf = (ms) => (valid.length === 1 ? W / 2 : pad + ((ms - t0) / span) * (W - pad * 2));
  const yOf = (v) => H - pad - (Math.max(0, Math.min(yMax, v)) / yMax) * (H - pad * 2);

  const segs = [];
  let cur = [];
  const coords = [];
  for (let i = 0; i < valid.length; i++) {
    const p = valid[i];
    const ms = new Date(p.t).getTime();
    const pt = { x: xOf(ms), y: yOf(p.avg), yMax: p.max != null ? yOf(p.max) : null, p, ms };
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
  if (!seg.length) return { line: "", area: "" };
  if (seg.length === 1) return { line: "", area: "" };
  let d = `M${seg[0].x.toFixed(1)},${seg[0].y.toFixed(1)}`;
  for (let i = 1; i < seg.length; i++) {
    const [x0, y0] = [seg[i - 1].x, seg[i - 1].y];
    const [x1, y1] = [seg[i].x, seg[i].y];
    const mx = (x0 + x1) / 2;
    d += ` C${mx.toFixed(1)},${y0.toFixed(1)} ${mx.toFixed(1)},${y1.toFixed(1)} ${x1.toFixed(1)},${y1.toFixed(1)}`;
  }
  return { line: d, area: `${d} L${seg[seg.length - 1].x.toFixed(1)},234 L${seg[0].x.toFixed(1)},234 Z` };
}

export function MetricChart({ points = [], stepSeconds = 300, range = "6h", unit = "%", threshold = 85, loading = false, emptyText = "No data collected yet." }) {
  const day = useShell().theme === "day";
  const gid = useId().replace(/:/g, "");
  const [hi, setHi] = useState(null);
  const W = 680, H = 240, pad = 6;
  const isPct = unit === "%";
  const maxVal = isPct ? 100 : Math.max(4, ...points.map((p) => p.max ?? p.avg ?? 0)) * 1.15;
  const y = (v) => H - pad - (v / maxVal) * (H - pad * 2);

  if (loading && !points.length) {
    return <div className="flex h-[240px] items-center justify-center text-[12.5px] text-muted">Loading metrics…</div>;
  }

  const { segs, coords } = buildSegments(points, stepSeconds, W, H, pad, maxVal);
  if (!coords.length) {
    return (
      <div className="flex h-[240px] items-center justify-center rounded-xl border border-dashed border-fg/10 mx-5 mb-5 text-[13px] text-muted/80">
        {emptyText}
      </div>
    );
  }

  const ticks = isPct ? [0, 25, 50, 75] : [0, maxVal * 0.25, maxVal * 0.5, maxVal * 0.75].map((v) => Number(v.toFixed(1)));
  const axisTimes = coords.length > 1
    ? [0, 0.25, 0.5, 0.75, 1].map((f) => fmtAxisTime(coords[Math.round(f * (coords.length - 1))].p.t, range))
    : [fmtAxisTime(coords[0].p.t, range)];

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    let best = 0;
    let bestD = Infinity;
    for (let i = 0; i < coords.length; i++) {
      const d = Math.abs(coords[i].x - px);
      if (d < bestD) { bestD = d; best = i; }
    }
    setHi(best);
  };

  const active = hi != null ? coords[hi] : null;
  return (
    <div className="px-5 pb-4">
      <div className="relative" onMouseLeave={() => setHi(null)} onMouseMove={onMove}>
        <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" role="img" aria-label="Metric history chart">
          <defs>
            <linearGradient id={`fill-${gid}`} x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stopColor="#00C6FF" stopOpacity="0.28" />
              <stop offset="100%" stopColor="#0B89A1" stopOpacity="0" />
            </linearGradient>
          </defs>
          {ticks.map((v) => (
            <g key={v}>
              <line x1="0" x2={W} y1={y(v)} y2={y(v)} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />
              <text x="4" y={y(v) - 4} className="fill-muted font-mono text-[10px]" opacity="0.5">{v}{unit}</text>
            </g>
          ))}
          {isPct && threshold != null && (
            <g>
              <line x1="0" x2={W} y1={y(threshold)} y2={y(threshold)} stroke="#FA9137" strokeOpacity="0.7" strokeDasharray="5 4" />
              <rect x="40" y={y(threshold) - 17} width="84" height="15" rx="4" fill={day ? "#FDD8B9" : "#003C51"} fillOpacity={day ? 1 : 0.7} />
              <text x="46" y={y(threshold) - 6} className={day ? "fill-navy font-mono text-[10.5px]" : "fill-orange font-mono text-[10.5px]"}>alarm at {threshold}%</text>
            </g>
          )}
          {segs.map((seg, idx) => {
            const { line, area } = segPath(seg);
            return seg.length === 1 ? (
              <circle key={idx} cx={seg[0].x} cy={seg[0].y} r="3.5" fill={day ? "#0B89A1" : "#00C6FF"} />
            ) : (
              <g key={idx}>
                <path d={area} fill={`url(#fill-${gid})`} />
                <path d={line} fill="none" stroke={day ? "#0B89A1" : "#00C6FF"} strokeWidth="2.2" strokeLinecap="round" />
              </g>
            );
          })}
          {active && (
            <g>
              <line x1={active.x} x2={active.x} y1="0" y2={H} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />
              <circle cx={active.x} cy={active.y} r="4.5" fill={day ? "#FFFFFF" : "#003C51"} stroke={isPct && threshold != null && active.p.avg >= threshold ? "#FA9137" : day ? "#0B89A1" : "#00C6FF"} strokeWidth="2" />
            </g>
          )}
        </svg>
        {active && (
          <div className="pointer-events-none absolute top-1 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
            style={{ left: `calc(${(active.x / W) * 100}% + ${active.x > W * 0.7 ? -148 : 10}px)` }}>
            <div className="font-mono text-muted/80">{fmtPointTime(active.p.t)}</div>
            <div className={cx("font-display text-[15px] font-bold tabular", isPct && threshold != null && active.p.avg >= threshold ? "text-risk" : "text-fg")}>
              {active.p.avg.toFixed(1)}{unit} <span className="text-[11px] font-normal text-muted">avg</span>
            </div>
            {active.p.max != null && active.p.max !== active.p.avg && (
              <div className="font-mono text-[11px] text-muted">peak {active.p.max.toFixed(1)}{unit}</div>
            )}
          </div>
        )}
      </div>
      <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted/70">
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
  const W = 680, H = 200, pad = 6;

  const palette = [day ? "#0B89A1" : "#00C6FF", "#FA9137"];
  const allValid = series.flatMap((s) => (s.points || []).filter((p) => p.avg != null));
  const allTimes = allValid.map((p) => new Date(p.t).getTime());

  if (loading && !allTimes.length) {
    return <div className="flex h-[200px] items-center justify-center text-[12.5px] text-muted">Loading metrics…</div>;
  }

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

  if (!allTimes.length) {
    return (
      <div className="pb-4">
        {legend}
        <div className="mx-5 flex h-[180px] items-center justify-center rounded-xl border border-dashed border-fg/10 text-[13px] text-muted/80">
          {emptyText}
        </div>
      </div>
    );
  }

  const maxVal = Math.max(1, ...allValid.map((p) => p.max ?? p.avg ?? 0)) * 1.15;
  const y = (v) => H - pad - (Math.max(0, Math.min(maxVal, v)) / maxVal) * (H - pad * 2);
  const t0 = Math.min(...allTimes);
  const t1 = Math.max(...allTimes);
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xOf = (ms) => (span <= 1 ? W / 2 : pad + ((ms - t0) / span) * (W - pad * 2));

  const ticks = [0, 0.25, 0.5, 0.75].map((f) => maxVal * f);
  const axisTimes = [0, 0.25, 0.5, 0.75, 1].map((f) => fmtAxisTime(new Date(t0 + f * span).toISOString(), range));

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
        <div className="relative" onMouseLeave={() => setHiRatio(null)}
          onMouseMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            setHiRatio(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)));
          }}>
          <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" role="img" aria-label={ariaLabel}>
            {ticks.map((v, ti) => (
              <g key={ti}>
                <line x1="0" x2={W} y1={y(v)} y2={y(v)} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />
                <text x="4" y={y(v) - 4} className="fill-muted font-mono text-[10px]" opacity="0.5">{formatValue(v)}</text>
              </g>
            ))}
            {series.map((s, idx) => {
              const color = palette[idx % palette.length];
              const valid = (s.points || []).filter((p) => p.avg != null);
              const segs = [];
              let cur = [];
              for (const p of valid) {
                const ms = new Date(p.t).getTime();
                const pt = { x: xOf(ms), y: y(p.avg), ms };
                if (cur.length && ms - cur[cur.length - 1].ms > gapMs) { segs.push(cur); cur = [pt]; }
                else cur.push(pt);
              }
              if (cur.length) segs.push(cur);
              return (
                <g key={s.label}>
                  {segs.map((seg, si) => {
                    if (seg.length === 1) return <circle key={si} cx={seg[0].x} cy={seg[0].y} r="3" fill={color} />;
                    let d = `M${seg[0].x.toFixed(1)},${seg[0].y.toFixed(1)}`;
                    for (let i = 1; i < seg.length; i++) {
                      const [x0, y0] = [seg[i - 1].x, seg[i - 1].y];
                      const [x1, y1] = [seg[i].x, seg[i].y];
                      const mx = (x0 + x1) / 2;
                      d += ` C${mx.toFixed(1)},${y0.toFixed(1)} ${mx.toFixed(1)},${y1.toFixed(1)} ${x1.toFixed(1)},${y1.toFixed(1)}`;
                    }
                    return <path key={si} d={d} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" />;
                  })}
                </g>
              );
            })}
            {hiRatio != null && <line x1={pad + hiRatio * (W - pad * 2)} x2={pad + hiRatio * (W - pad * 2)} y1="0" y2={H} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />}
          </svg>
          {hiRatio != null && activeVals.length > 0 && (
            <div className="pointer-events-none absolute top-1 min-w-44 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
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
        <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted/70">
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
  const W = 760, H = 230, pad = 6;
  const y = (v) => H - pad - (v / 100) * (H - pad * 2);

  const shown = seriesList.filter((s) => !hidden[s.host]);
  const allTimes = shown.flatMap((s) => (s.points || []).filter((p) => p.avg != null).map((p) => new Date(p.t).getTime()));

  if (loading && !allTimes.length) {
    return <div className="flex h-[230px] items-center justify-center text-[12.5px] text-muted">Loading environment metrics…</div>;
  }
  if (!allTimes.length) {
    return (
      <div className="flex h-[230px] items-center justify-center rounded-xl border border-dashed border-fg/10 text-[13px] text-muted/80">
        No data collected yet.
      </div>
    );
  }

  const t0 = Math.min(...allTimes);
  const t1 = Math.max(...allTimes);
  const span = Math.max(t1 - t0, 1);
  const gapMs = (stepSeconds || 300) * 1000 * 2.5;
  const xOf = (ms) => (span <= 1 ? W / 2 : pad + ((ms - t0) / span) * (W - pad * 2));

  const axisTimes = [0, 0.25, 0.5, 0.75, 1].map((f) => fmtAxisTime(new Date(t0 + f * span).toISOString(), range));

  const activeMs = hiRatio != null ? t0 + hiRatio * span : null;
  const activeVals = activeMs != null ? shown.map((s, idx) => {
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
      <div className="relative" onMouseLeave={() => setHiRatio(null)}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          const ratio = Math.max(0, Math.min(1, ((e.clientX - r.left) * W - pad) / (W - pad * 2) / (r.width / W)));
          // Simpler normalized position across [0, 1]
          const norm = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
          setHiRatio(norm);
        }}>
        <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" role="img" aria-label="Environment host metrics chart">
          {[0, 25, 50, 75, 100].map((v) => (
            <g key={v}>
              <line x1="0" x2={W} y1={y(v)} y2={y(v)} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity={day ? 0.08 : 0.05} />
              <text x="4" y={y(v) - 4} className="fill-muted font-mono text-[10px]" opacity="0.5">{v}%</text>
            </g>
          ))}
          {threshold != null && <line x1="0" x2={W} y1={y(threshold)} y2={y(threshold)} stroke="#FA9137" strokeOpacity="0.7" strokeDasharray="5 4" />}
          {shown.map((s) => {
            const i = seriesList.indexOf(s);
            const color = day && i === 1 ? "#003C51" : !day && i === 1 ? "#E6F4F1" : HOST_COLORS[i % HOST_COLORS.length];
            const valid = (s.points || []).filter((p) => p.avg != null);
            const segs = [];
            let cur = [];
            for (const p of valid) {
              const ms = new Date(p.t).getTime();
              const pt = { x: xOf(ms), y: y(p.avg), ms };
              if (cur.length && ms - cur[cur.length - 1].ms > gapMs) { segs.push(cur); cur = [pt]; }
              else cur.push(pt);
            }
            if (cur.length) segs.push(cur);
            const dim = focus && focus !== s.host;
            return (
              <g key={s.host} className="cursor-pointer" onClick={() => onFocus?.(focus === s.host ? null : s.host)}>
                {segs.map((seg, si) => seg.length === 1 ? (
                  <circle key={si} cx={seg[0].x} cy={seg[0].y} r="3" fill={color} fillOpacity={dim ? 0.2 : 1} />
                ) : (
                  <path key={si} d={segPath(seg).line} fill="none" stroke={color} strokeWidth={focus === s.host ? 3 : 1.8} strokeOpacity={dim ? 0.2 : 1} strokeLinecap="round" />
                ))}
              </g>
            );
          })}
          {hiRatio != null && <line x1={pad + hiRatio * (W - pad * 2)} x2={pad + hiRatio * (W - pad * 2)} y1="0" y2={H} stroke={day ? "#003C51" : "#FFFFFF"} strokeOpacity="0.25" />}
        </svg>
        {hiRatio != null && activeVals.length > 0 && (
          <div className="pointer-events-none absolute top-1 min-w-44 rounded-lg border border-fg/10 bg-raised px-2.5 py-1.5 text-[11.5px] shadow-pop"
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
      <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted/70">
        {axisTimes.map((t, i) => <span key={i}>{t}</span>)}
      </div>
    </div>
  );
}
