import { useCallback, useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "motion/react";
import { Bot, LogIn, ExternalLink, ArrowUp, Loader2, ShieldCheck, RefreshCw } from "lucide-react";
import { consoleAi } from "../../shared/data.js";
import { cx } from "../../shared/ui.jsx";
import { Drawer, Button, Pill } from "../kit.jsx";

// The app's existing Console AI: asks the client's OCI Console AI through your own OCI sign-in,
// via the helper on this computer. Pegasus never sees the session, the questions or the answers.
function DemoConsoleAi({ open, onClose }) {
  const [phase, setPhase] = useState("out");
  const [asked, setAsked] = useState(false);
  const [answered, setAnswered] = useState(false);
  const signIn = () => { setPhase("signing"); setTimeout(() => setPhase("in"), 1400); };
  const ask = () => { setAsked(true); setTimeout(() => setAnswered(true), 1600); };
  return (
    <Drawer open={open} onClose={onClose} width={480} eyebrow="Console AI" title={`${consoleAi.tenancy} · ${consoleAi.region}`}
      footer={phase === "in" ? (
        <div className="flex w-full items-center gap-2 rounded-xl border border-fg/10 bg-fg/[0.04] p-2">
          <input disabled={asked} defaultValue={asked ? "" : consoleAi.q} className="flex-1 bg-transparent px-2 text-[13px] text-fg outline-none" />
          <button onClick={ask} disabled={asked} className="grid size-8 place-items-center rounded-lg bg-accent text-on-accent disabled:bg-fg/10 disabled:text-muted/70"><ArrowUp className="size-4" /></button>
        </div>
      ) : <span className="text-[11.5px] text-muted/80">The helper listens on this computer only (127.0.0.1:8765).</span>}>
      <div className="space-y-4">
        <div className="flex items-start gap-3 rounded-xl border border-fg/[0.08] bg-fg/[0.03] p-3.5 text-[12.5px] leading-[19px] text-muted">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-accent" />
          Asks Parker's OCI Console AI through your own OCI sign-in, using the helper on this computer. Your session, questions and answers never reach the Pegasus server.
        </div>
        {phase !== "in" ? (
          <div className="py-8 text-center">
            <span className="mx-auto grid size-14 place-items-center rounded-2xl bg-navy text-cyan ring-1 ring-fg/10"><Bot className="size-6" /></span>
            <p className="mx-auto mt-3 max-w-xs text-[13px] text-muted/75">A console window opens. Sign in there (MFA included); it minimizes by itself and stays signed in.</p>
            <div className="mt-4 flex justify-center gap-2">
              <Button variant="primary" icon={phase === "signing" ? Loader2 : LogIn} onClick={signIn} disabled={phase === "signing"}>{phase === "signing" ? "Waiting for your sign-in…" : "Sign in to OCI"}</Button>
              <Button icon={ExternalLink}>Open OCI Console</Button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <Pill tone="cyan">Signed in · this session lasts as long as OCI keeps it alive</Pill>
            <AnimatePresence>
              {asked && (
                <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className="ml-auto max-w-[85%] rounded-2xl rounded-br-md bg-fg/[0.08] px-3.5 py-2 text-[13px]">{consoleAi.q}</motion.div>
              )}
              {asked && (
                <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.2 }}
                  className={cx("max-w-[92%] rounded-2xl rounded-bl-md border border-fg/[0.08] bg-navy/40 px-3.5 py-2.5 day:bg-[linear-gradient(160deg,#FFFFFF,#E6F4F1)] text-[13px] leading-[20px]", !answered && "text-muted/80")}>
                  {answered ? consoleAi.a : <span className="flex items-center gap-2"><Loader2 className="size-3.5 animate-spin text-accent" />Console AI is answering…</span>}
                </motion.div>
              )}
            </AnimatePresence>
          </div>
        )}
      </div>
    </Drawer>
  );
}

// Live: the same flow as the old page. The browser talks straight to the Console AI helper on this computer
// (127.0.0.1:8765, or the address saved in localStorage "pegasusAiHelper"); the Pegasus server is never involved.
export default function ConsoleAi({ open, onClose, target }) {
  if (!target?.live) return <DemoConsoleAi open={open} onClose={onClose} />;
  return <LiveConsoleAi open={open} onClose={onClose} target={target} />;
}

const HELPER = (() => { try { return localStorage.getItem("pegasusAiHelper") || ""; } catch { return ""; } })() || "http://127.0.0.1:8765";
const CHATS = {}; // per customer, for as long as the page stays open (like the old page); never stored

async function helper(path, body) {
  const r = await fetch(HELPER + path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { method: "GET" });
  const j = await r.json().catch(() => ({}));
  if (!r.ok && !j.error) j.error = `The helper answered ${r.status}.`;
  return j;
}

function LiveConsoleAi({ open, onClose, target }) {
  const who = { tenancy: target.tenancy, region: target.region || "" };
  const [state, setState] = useState({ kind: "checking" }); // checking | down | error | out | signing | in
  const [log, setLog] = useState(() => CHATS[target.id] || []);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const poll = useRef(null);
  const bottom = useRef(null);
  const stop = () => { clearInterval(poll.current); poll.current = null; };

  const check = useCallback(async () => {
    try {
      const j = await helper("/status");
      if (j.error) { stop(); return setState({ kind: "error", text: j.error }); }
      const s = (j.sessions || []).find((x) => x.tenancy.toLowerCase() === who.tenancy.toLowerCase());
      if (s?.state === "ready") { stop(); return setState({ kind: "in" }); }
      if (s?.state === "signing_in") { if (!poll.current) poll.current = setInterval(check, 2500); return setState({ kind: "signing" }); }
      stop(); setState({ kind: "out" });
    } catch { stop(); setState({ kind: "down" }); }
  }, [who.tenancy]);

  useEffect(() => { if (open) { setLog(CHATS[target.id] || []); check(); } return stop; }, [open, target.id]);
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [log]);

  const act = async (what) => {
    if (what === "signin") setState({ kind: "opening" });
    try { const j = await helper(`/${what}`, who); if (j.error) return setState({ kind: "error", text: j.error }); } catch { /* fall through to a fresh check */ }
    check();
  };
  const push = (next) => { CHATS[target.id] = next; setLog(next); };
  const ask = async () => {
    const text = q.trim(); if (!text || busy) return;
    const base = [...(CHATS[target.id] || []), { who: "me", text }];
    push([...base, { who: "wait", text: "Console AI is working on it…" }]); setQ(""); setBusy(true);
    let j; try { j = await helper("/ask", { ...who, question: text }); } catch { j = { error: "Lost touch with the Console AI helper on this computer." }; }
    setBusy(false);
    push([...base, j.need_signin ? { who: "err", text: "Your OCI sign-in has ended. Sign in again in the console window, then ask again." } : j.error ? { who: "err", text: j.error } : { who: "ai", text: j.answer }]);
    check();
  };

  const ready = state.kind === "in";
  return (
    <Drawer open={open} onClose={onClose} width={480} eyebrow="Console AI" title={`${who.tenancy}${who.region ? ` · ${who.region}` : ""}`}
      footer={ready ? (
        <form onSubmit={(e) => { e.preventDefault(); ask(); }} className="flex w-full items-end gap-2 rounded-xl border border-fg/10 bg-fg/[0.04] p-2">
          <textarea rows={2} maxLength={2000} value={q} disabled={busy} onChange={(e) => setQ(e.target.value)} aria-label="Question for Console AI"
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); } }}
            placeholder={`Ask about ${target.name}'s OCI resources`} className="flex-1 resize-none bg-transparent px-2 py-1 text-[13px] text-fg outline-none placeholder:text-muted/60" />
          <button type="submit" aria-label="Ask" disabled={busy || !q.trim()} className="grid size-8 place-items-center rounded-lg bg-accent text-on-accent disabled:bg-fg/10 disabled:text-muted/70">{busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}</button>
        </form>
      ) : <span className="text-[11.5px] text-muted/80">The helper listens on this computer only ({HELPER.replace(/^https?:\/\//, "")}).</span>}>
      <div className="space-y-4">
        <div className="flex items-start gap-3 rounded-xl border border-fg/[0.08] bg-fg/[0.03] p-3.5 text-[12.5px] leading-[19px] text-muted">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-accent" />
          Asks {target.name}'s OCI Console AI through your own OCI sign-in, using the helper on this computer. Pegasus doesn't see or store the session, the questions or the answers.
        </div>

        {state.kind === "checking" && <p className="flex items-center gap-2 text-[12.5px] text-muted"><Loader2 className="size-3.5 animate-spin" />Looking for the helper on this computer…</p>}

        {state.kind === "down" && (
          <div className="space-y-2 rounded-xl border border-orange/25 bg-orange/[0.05] p-3.5 text-[12.5px] leading-[19px] text-muted">
            <p className="font-semibold text-fg">The Console AI helper isn't running on this computer.</p>
            <p>Start it: double-click <b className="text-fg">start-console-ai.bat</b> in Pegasus's console-ai folder, or run</p>
            <code className="block break-all rounded-lg bg-fg/[0.06] px-2.5 py-1.5 font-mono text-[11.5px] text-fg">python -m pegasus_console_ai --origin {window.location.origin}</code>
            <p>If the browser asks whether this site may reach devices on your network, allow it.</p>
            <Button size="sm" icon={RefreshCw} onClick={check}>Try again</Button>
          </div>
        )}

        {state.kind === "error" && (
          <div className="space-y-2 rounded-xl border border-orange/25 bg-orange/[0.05] p-3.5 text-[12.5px] text-muted">
            <p className="text-fg">{state.text}</p>
            <Button size="sm" icon={RefreshCw} onClick={check}>Try again</Button>
          </div>
        )}

        {(state.kind === "out" || state.kind === "opening" || state.kind === "signing") && (
          <div className="py-6 text-center">
            <span className="mx-auto grid size-14 place-items-center rounded-2xl bg-navy text-cyan ring-1 ring-fg/10"><Bot className="size-6" /></span>
            <p className="mx-auto mt-3 max-w-xs text-[13px] text-muted/75">
              {state.kind === "signing" ? <>Sign in to <b className="text-fg">{who.tenancy}</b> in the OCI Console window on this computer. This continues by itself once you're in.</>
                : <>Opens {who.tenancy}'s console on this computer. You sign in once (MFA included); after that it runs in the background.</>}
            </p>
            <div className="mt-4 flex justify-center gap-2">
              {state.kind === "signing"
                ? <Button icon={ExternalLink} onClick={() => act("show")}>Show that window</Button>
                : <Button variant="primary" icon={state.kind === "opening" ? Loader2 : LogIn} disabled={state.kind === "opening"} onClick={() => act("signin")}>{state.kind === "opening" ? "Opening the OCI Console…" : "Sign in to OCI"}</Button>}
              {target.url && <Button icon={ExternalLink} onClick={() => window.open(target.url, "_blank", "noopener")}>Open OCI Console</Button>}
            </div>
          </div>
        )}

        {ready && (
          <div className="flex items-center gap-2 text-[12px]">
            <Pill tone="teal">Signed in to {who.tenancy}</Pill>
            <button className="text-muted underline-offset-2 hover:text-fg hover:underline" onClick={() => act("signout")}>Sign out</button>
          </div>
        )}

        {(ready || log.length > 0) && (
          <div className="space-y-3" aria-live="polite">
            {!log.length && <p className="text-[12.5px] text-muted/80">Ask about {target.name}'s OCI resources, for example <i>which instances are stopped?</i></p>}
            {log.map((m, i) => (
              <div key={i} className={cx("whitespace-pre-wrap rounded-2xl px-3.5 py-2 text-[13px] leading-[20px]",
                m.who === "me" ? "ml-auto max-w-[85%] rounded-br-md bg-fg/[0.08] text-fg"
                  : m.who === "err" ? "max-w-[92%] rounded-bl-md border border-orange/30 bg-orange/[0.06] text-risk"
                  : m.who === "wait" ? "max-w-[92%] rounded-bl-md border border-fg/[0.08] text-muted"
                  : "max-w-[92%] rounded-bl-md border border-fg/[0.08] bg-navy/40 text-fg day:bg-[linear-gradient(160deg,#FFFFFF,#E6F4F1)]")}>
                {m.who === "wait" ? <span className="flex items-center gap-2"><Loader2 className="size-3.5 animate-spin text-accent" />{m.text}</span> : m.text}
              </div>
            ))}
            <div ref={bottom} />
          </div>
        )}
      </div>
    </Drawer>
  );
}
