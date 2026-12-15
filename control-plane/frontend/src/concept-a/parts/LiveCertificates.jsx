// SSL certificate health for one customer: every address the connector checks from inside the customer's network,
// with who issued it, when it expires, whether it is trusted, and the ticket Pegasus keeps for certificates about to
// expire. Data: GET /api/clients/<cid>/certs (checked every CERT_CHECK_HOURS by the connector's tls.check).
import { Lock, RefreshCw, Pencil, Loader2, ExternalLink, CircleAlert, Check, ShieldAlert, Clock } from "lucide-react";
import { cx } from "../../shared/ui.jsx";
import { Panel, PanelHead, Button, Pill } from "../kit.jsx";
import { ago } from "../../api/live.jsx";
import { Loading } from "../liveKit.jsx";

// One place decides what "needs attention" means, so Monitoring, Mission Control and this section agree.
export function certNeedsAttention(x, warnDays = 30) {
  if (!x || x.pending) return false;
  return !!x.error || x.trusted === false || (x.days_left != null && x.days_left <= warnDays);
}

export function certExpiry(x, warnDays = 30) {
  if (x.pending) return { tone: "neutral", label: "Not checked yet", rank: 5 };
  if (x.error) return { tone: "orange", label: "Couldn't check", rank: 1 };
  const d = x.days_left;
  if (d == null) return { tone: "neutral", label: "Unknown", rank: 4 };
  if (d < 0) return { tone: "orange", label: `Expired ${-d} day${d === -1 ? "" : "s"} ago`, rank: 0 };
  if (d <= Math.min(7, warnDays)) return { tone: "orange", label: `${d} day${d === 1 ? "" : "s"} left`, rank: 1 };
  if (d <= warnDays) return { tone: "apricot", label: `${d} days left`, rank: 2 };
  return { tone: "teal", label: `${d} days left`, rank: 3 };
}

function fmtDate(s) {
  if (!s) return "";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? String(s).slice(0, 10) : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function addressNote(x) {
  // Show host:port under the address when the typed URL doesn't make it obvious.
  const u = String(x.url || "").toLowerCase();
  return !u.includes(x.host) || (x.port !== 443 && !u.includes(`:${x.port}`)) ? `${x.host}:${x.port}` : "";
}

function Summary({ rows, warnDays }) {
  const n = {
    ok: rows.filter((x) => !x.pending && !certNeedsAttention(x, warnDays)).length,
    soon: rows.filter((x) => !x.error && x.days_left != null && x.days_left >= 0 && x.days_left <= warnDays).length,
    expired: rows.filter((x) => !x.error && x.days_left != null && x.days_left < 0).length,
    untrusted: rows.filter((x) => !x.error && x.trusted === false && !(x.days_left < 0)).length,
    failed: rows.filter((x) => x.error).length,
    pending: rows.filter((x) => x.pending).length,
  };
  const items = [
    ["teal", `${n.ok} healthy`, true],
    ["apricot", `${n.soon} expiring within ${warnDays} days`, n.soon > 0],
    ["orange", `${n.expired} expired`, n.expired > 0],
    ["apricot", `${n.untrusted} not trusted`, n.untrusted > 0],
    ["orange", `${n.failed} couldn't be checked`, n.failed > 0],
    ["neutral", `${n.pending} not checked yet`, n.pending > 0],
  ].filter((i) => i[2]);
  return (
    <div className="flex flex-wrap gap-2 px-6 pb-3" role="list" aria-label="Certificate summary">
      {items.map(([tone, text]) => <span role="listitem" key={text}><Pill tone={tone}>{text}</Pill></span>)}
    </div>
  );
}

function Health({ x, warnDays }) {
  const e = certExpiry(x, warnDays);
  return (
    <div className="flex flex-col items-start gap-1">
      <Pill tone={e.tone}>{e.label}</Pill>
      {!x.error && x.trusted === false && !(x.days_left < 0) && (
        <span title={x.trust_problem || ""}><Pill tone="apricot" icon={ShieldAlert}>Not trusted</Pill></span>
      )}
    </div>
  );
}

function Details({ x }) {
  const sans = (x.sans || []).filter((s) => s && s !== x.subject);
  return (
    <>
      {x.subject && <div className="text-fg">{x.subject}</div>}
      {sans.length > 0 && <div className="text-[11.5px] text-muted/80">Also: {sans.slice(0, 4).join(", ")}{sans.length > 4 ? `, +${sans.length - 4} more` : ""}</div>}
      {x.trusted === false && x.trust_problem && !(x.days_left < 0) && <div className="text-[11.5px] text-warn">Not trusted: {x.trust_problem}</div>}
      {x.error && <div className="text-[11.5px] text-risk">{x.error}</div>}
    </>
  );
}

export function CertificatesSection({ data, loading, canOperate, isAdmin, onEdit, onCheck }) {
  const c = data;
  const warnDays = c?.warn_days ?? 30;
  const rows = (c?.certs || []).slice().sort((a, b) => {
    const ra = certExpiry(a, warnDays), rb = certExpiry(b, warnDays);
    return ra.rank - rb.rank || (a.days_left ?? 1e9) - (b.days_left ?? 1e9);
  });
  const due = rows.filter((x) => !x.error && x.days_left != null && x.days_left <= warnDays).length;
  const meta = !c ? "" : c.running ? "Checking now…"
    : `${c.checked ? `Checked ${ago(c.checked)}` : "Not checked yet"} · every ${c.every_hours} hours · warns ${warnDays} days ahead`;

  return (
    <Panel id="ssl-certificates" className="mb-5 scroll-mt-24">
      <PanelHead icon={Lock} title="SSL certificates" meta={meta}
        action={<>
          {isAdmin && <Button size="sm" variant="ghost" icon={Pencil} onClick={onEdit}>Addresses</Button>}
          {canOperate && rows.length > 0 && (
            <Button size="sm" icon={c?.running ? Loader2 : RefreshCw} disabled={c?.running || (c && !c.capable)} onClick={onCheck}>
              {c?.running ? "Checking…" : "Check now"}
            </Button>
          )}
        </>} />

      {loading && !c ? <Loading /> : !rows.length ? (
        <div className="px-6 pb-5 text-[12.5px] text-muted/80">
          No addresses yet. {isAdmin
            ? <>Add the URLs whose certificates matter (load balancer, PeopleSoft web, Integration Broker, other HTTPS endpoints) under <button className="text-accent underline-offset-2 hover:underline" onClick={onEdit}>Addresses</button>. The connector checks them every day from inside the network, so internal names work.</>
            : "An admin can add the addresses to check."}
        </div>
      ) : (
        <>
          <Summary rows={rows} warnDays={warnDays} />

          {/* Wide screens: a table like the old page */}
          <div className="hidden overflow-x-auto @3xl:block">
            <table className="w-full text-[12.5px]">
              <thead>
                <tr className="border-y border-fg/[0.06] text-left text-[11px] uppercase tracking-wider text-muted/70">
                  <th className="px-6 py-2 font-medium">Address</th>
                  <th className="px-3 py-2 font-medium">Certificate</th>
                  <th className="px-3 py-2 font-medium">Issued by</th>
                  <th className="px-3 py-2 font-medium">Expires</th>
                  <th className="px-6 py-2 font-medium">Health</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={`${x.host}:${x.port}`} className={cx("border-b border-fg/[0.04] align-top", certNeedsAttention(x, warnDays) && "bg-orange/[0.04]")}>
                    <td className="px-6 py-2.5">
                      <div className="break-all font-mono text-[12px] text-fg">{x.url}</div>
                      {addressNote(x) && <div className="font-mono text-[11px] text-muted/80">{addressNote(x)}</div>}
                    </td>
                    <td className="max-w-[320px] px-3 py-2.5"><Details x={x} /></td>
                    <td className="px-3 py-2.5 text-muted">{x.issuer || ""}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-muted">{fmtDate(x.not_after)}</td>
                    <td className="px-6 py-2.5"><Health x={x} warnDays={warnDays} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Narrow screens: one card per address */}
          <ul className="space-y-2 px-3 pb-3 @3xl:hidden">
            {rows.map((x) => {
              const bad = certNeedsAttention(x, warnDays);
              return (
                <li key={`${x.host}:${x.port}`} className={cx("flex items-start gap-3 rounded-xl px-3 py-2.5 text-[12.5px]", bad ? "bg-orange/[0.06] ring-1 ring-orange/25" : "ring-1 ring-fg/[0.06]")}>
                  <span className={cx("mt-0.5 grid size-6 shrink-0 place-items-center rounded-full", bad ? "bg-orange/15 text-risk" : x.pending ? "bg-fg/[0.06] text-muted" : "bg-accent/15 text-accent")}>
                    {bad ? <CircleAlert className="size-3.5" /> : x.pending ? <Clock className="size-3.5" /> : <Check className="size-3.5" />}
                  </span>
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="break-all font-mono text-[12px] text-fg">{x.url}</div>
                    <Details x={x} />
                    {(x.issuer || x.not_after) && <div className="text-[11.5px] text-muted/80">{x.issuer ? `${x.issuer} · ` : ""}{x.not_after ? `expires ${fmtDate(x.not_after)}` : ""}</div>}
                    <div className="pt-1"><Health x={x} warnDays={warnDays} /></div>
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}

      <div className="space-y-1.5 px-6 pb-5 text-[12px]">
        {c && !c.capable && rows.length > 0 && <p className="text-muted">Certificate checks need connector {c.need_version} or newer. Update the connectors on the Connectors screen.</p>}
        {c?.ticket && <p className="text-muted">{c.ticket_system} ticket for certificates expiring within {warnDays} days: <a href={c.ticket.url} target="_blank" rel="noopener" className="inline-flex items-center gap-1 text-accent">{c.ticket.key}<ExternalLink className="size-3" /></a></p>}
        {!c?.ticket && due > 0 && c && !c.ticketing && <p className="text-muted">{due} certificate{due === 1 ? " has" : "s have"} expired or expire{due === 1 ? "s" : ""} within {warnDays} days. Switch on Jira or ServiceNow on the Integrations screen to have Pegasus raise a ticket automatically.</p>}
        {c?.ticket_error && <p className="text-risk">Couldn't update the ticket: {c.ticket_error} Pegasus tries again within the hour.</p>}
      </div>
    </Panel>
  );
}
