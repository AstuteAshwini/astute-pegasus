"""Monitoring operations: read-only, run every minute by the control plane's poll loop.

  metrics.host   CPU, memory, load, disk I/O, network traffic and disk use of one server, read over SSH from /proc
                 and df
  metrics.oci    the compartment's instance metrics from the OCI Monitoring API (namespace oci_computeagent)
  alarms.oci     the compartment's OCI alarms that are FIRING
  logs.read      the last lines of one PeopleSoft log from a fixed list (APPSRV, TUXLOG, SCHDLR, PIA), under
                 PS_CFG_HOME only

The OCI operations run inside the client's tenancy and sign in as the connector's own instance (an instance
principal: no keys stored anywhere). They need the `oci` Python SDK, installed by `install.sh --oci`; without it they
fail with "OCI SDK not installed" and host metrics carry on as before. One query per metric per compartment, never
per host, and a 429 from OCI (10 requests a second per tenancy) is retried with a back-off.

Same rule as everywhere else in the connector: the control plane names the operation and sends a server
description; the probe script is fixed here and only reads. Nothing it sends is run as a command.
"""
import importlib.util
import os
import re
import shlex
import time
from urllib.parse import urlparse

import requests

from .operations import OperationError, check_target

HANDLED = ("metrics.host", "metrics.oci", "alarms.oci", "logs.read")
SAFE_DOMAIN = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
# the only logs logs.read reads: id -> (server role, folder under PS_CFG_HOME, file pattern). {d} is the domain.
LOGS = {
    "appsrv": ("app", "appserv/{d}/LOGS", "APPSRV_*.LOG"),
    "tuxlog": ("app", "appserv/{d}/LOGS", "TUXLOG.*"),
    "prcs": ("prcs", "appserv/prcs/{d}/LOGS", "SCHDLR_*.LOG"),
    "web": ("web", "webserv/{d}/servers/*/logs", "PIA_weblogic.log"),
    "webout": ("web", "webserv/{d}/servers/*/logs", "PIA_stdout.log"),
}
MAX_LINES = 1000
MAX_BYTES = 192 * 1024      # fits in one output event
LOG_SCRIPT = r'''
fail() { echo "LOG|error|$1"; exit 3; }
[ -n "$PS_CFG_HOME" ] || fail "PS_CFG_HOME isn't set for $(id -un)"
CFG=$(cd "$PS_CFG_HOME" 2>/dev/null && pwd -P) || fail "PS_CFG_HOME ($PS_CFG_HOME) isn't a folder"
F=$(ls -1t -- "$CFG"/$SUB/$PAT 2>/dev/null | head -1)
[ -n "$F" ] || fail "no $PAT under $CFG/$SUB (as $(id -un))"
R=$(readlink -f -- "$F")
case "$R" in "$CFG"/*) ;; *) fail "$F points outside PS_CFG_HOME, so it wasn't read" ;; esac
[ -f "$R" ] && [ -r "$R" ] || fail "$R isn't a readable file"
echo "LOG|file|$R|$(stat -c %s -- "$R")|$(date -u -r "$R" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)"
tail -n "$LINES" -- "$R" | tail -c "$BYTES"
'''
OCID = re.compile(r"^ocid1\.(compartment|tenancy)\.oc\d+\.[A-Za-z0-9\-]*\.[A-Za-z0-9]{1,100}$")
OCI_API = "/20180401"
# OCI metric -> (query, our name or (group, key)). The disk and network metrics are cumulative counters in OCI;
# rate() turns them into a per-second rate ("the unit is per-second", MQL reference), which is what the API reports.
OCI_METRICS = {
    "CpuUtilization": ("CpuUtilization[1m].mean()", "cpu"),
    "MemoryUtilization": ("MemoryUtilization[1m].mean()", "mem"),
    "LoadAverage": ("LoadAverage[1m].mean()", "load1"),
    "DiskBytesRead": ("DiskBytesRead[1m].rate()", ("io", "read_bps")),
    "DiskBytesWritten": ("DiskBytesWritten[1m].rate()", ("io", "write_bps")),
    "DiskIopsRead": ("DiskIopsRead[1m].rate()", ("io", "read_iops")),
    "DiskIopsWritten": ("DiskIopsWritten[1m].rate()", ("io", "write_iops")),
    "NetworksBytesIn": ("NetworksBytesIn[1m].rate()", ("net", "in_bps")),
    "NetworksBytesOut": ("NetworksBytesOut[1m].rate()", ("net", "out_bps")),
}
OCI_PACE = 0.12             # seconds between OCI calls from one step: well under 10 a second
OCI_RETRIES = 4
OCI_BACKOFF = 1.0          # seconds before the first retry after a 429; doubles each time
# whole disks only (partitions, loop devices and device-mapper volumes would count the same bytes twice)
DISK_DEV = re.compile(r"^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme\d+n\d+)$")
# interfaces left out of network traffic: loopback, and virtual ones whose bytes also cross a real interface
VIRTUAL_IF = re.compile(r"^(lo|docker.*|veth.*|virbr.*|br-.*|cni.*|flannel.*|cali.*|vxlan.*|kube.*|tunl\d*|dummy.*)$")
CFG_TTL = 6 * 3600          # PS_CFG_HOME is looked up as the PeopleSoft owner at most this often per server
_cfg_cache = {}             # (address, port, os_user, env_script) -> (looked up at, PS_CFG_HOME or "")

HOST_PROBE = r'''
echo "MH|v1"
sample() {
  awk '{print "T'$1'|" $1}' /proc/uptime 2>/dev/null
  head -1 /proc/stat | sed 's/^/S'$1'|/'
  awk '$3 ~ /^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme[0-9]+n[0-9]+)$/ {print "D'$1'|" $3 "|" $4 "|" $6 "|" $8 "|" $10}' /proc/diskstats 2>/dev/null
  tail -n +3 /proc/net/dev 2>/dev/null | sed 's/:/ /' | awk '{print "N'$1'|" $1 "|" $2 "|" $10}'
}
sample 1
sleep 1
sample 2
grep -E '^(MemTotal|MemAvailable|MemFree|Buffers|Cached):' /proc/meminfo | sed 's/^/M|/'
sed 's/^/L|/' /proc/loadavg
P=__CFG__
if [ -n "__WANT__" ]; then
  P=$(__LOOKUP__ 2>/dev/null </dev/null | tail -1)
fi
case "$P" in /*) ;; *) P="" ;; esac
echo "C|$P"
for m in /u01 / "$P"; do
  [ -n "$m" ] && [ -e "$m" ] || continue
  df -P "$m" 2>/dev/null | tail -1 | awk -v m="$m" '{print "F|" m "|" $6 "|" $2 "|" $3 "|" $4}'
done
true
'''


def validate(op, step, ssh_user):
    if op == "logs.read":
        t = check_target(step.get("target"))
        kind = str(step.get("log") or "")
        if kind not in LOGS:
            raise OperationError("log must be one of " + ", ".join(sorted(LOGS)))
        role, sub, pat = LOGS[kind]
        if t["role"] != role:
            raise OperationError(f"the {kind} log is on {role} servers, not {t['role'] or 'this one'}")
        if not SAFE_DOMAIN.match(t["domain"] or "") or ".." in t["domain"]:
            raise OperationError("reading a log needs the server's domain name")
        try:
            lines = int(step.get("lines") or 200)
        except (TypeError, ValueError):
            raise OperationError("lines must be a number") from None
        return {"t": t, "log": kind, "lines": max(1, min(lines, MAX_LINES)), "sub": sub.format(d=t["domain"]),
                "pat": pat}
    if op in ("metrics.oci", "alarms.oci"):
        comp = str(step.get("compartment_id") or "")
        if not OCID.match(comp):
            raise OperationError("compartment_id must be an OCI compartment OCID")
        return {"compartment_id": comp}
    t = check_target(step.get("target"))
    if op == "metrics.host":
        return {"t": t}
    raise OperationError("unhandled operation")


def _cfg_lookup(t, ssh_user):
    inner = 'printf "%s\\n" "$PS_CFG_HOME"'
    if t["env_script"]:
        inner = f". {shlex.quote(t['env_script'])} >/dev/null 2>&1; {inner}"
    if t["os_user"] and t["os_user"] != ssh_user:
        return f"sudo -n -iu {shlex.quote(t['os_user'])} bash -lc {shlex.quote(inner)}"
    return f"bash -lc {shlex.quote(inner)}"


def host_script(t, ssh_user, now=None):
    """The probe for one server, and whether it asks for PS_CFG_HOME (cached for CFG_TTL otherwise)."""
    now = now or time.time()
    key = (t["address"], t["ssh_port"], t["os_user"], t["env_script"])
    hit = _cfg_cache.get(key)
    want = not hit or now - hit[0] > CFG_TTL
    script = (HOST_PROBE.replace("__WANT__", "1" if want else "").replace("__LOOKUP__", _cfg_lookup(t, ssh_user) if want else "true")
              .replace("__CFG__", shlex.quote("" if want else hit[1])))
    return script, want, key


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_host(text):
    """The probe's lines as {cpu, mem, load1, load5, load15, disk: [...], io: {...}, net: {...}, cfg_home}. Values it
    couldn't read are None. io and net are per second between the two samples (timed by /proc/uptime, else 1 s).
    Raises ValueError when the probe didn't run at all."""
    if "MH|v1" not in (text or ""):
        first = next((l.strip() for l in (text or "").splitlines() if l.strip()), "no output")
        raise ValueError(first[:200])
    s, d, mem, out = {}, {"D1": {}, "D2": {}}, {}, {"cpu": None, "mem": None, "load1": None, "load5": None,
                                                     "load15": None, "disk": [], "io": None, "net": None,
                                                     "cfg_home": ""}
    nd, up = {"N1": {}, "N2": {}}, {}
    seen_mounts = set()
    for line in text.splitlines():
        p = line.strip().split("|")
        tag = p[0]
        if tag in ("S1", "S2") and len(p) == 2:
            f = p[1].split()
            if f and f[0] == "cpu":
                s[tag] = [int(x) for x in f[1:9] if x.isdigit()]
        elif tag in ("D1", "D2") and len(p) == 6 and DISK_DEV.match(p[1]):
            d[tag][p[1]] = [int(x) if x.isdigit() else 0 for x in p[2:6]]
        elif tag in ("N1", "N2") and len(p) == 4 and p[1] and not VIRTUAL_IF.match(p[1]):
            if p[2].isdigit() and p[3].isdigit():
                nd[tag][p[1]] = (int(p[2]), int(p[3]))
        elif tag in ("T1", "T2") and len(p) == 2 and _num(p[1]) is not None:
            up[tag] = _num(p[1])
        elif tag == "M" and len(p) == 2:
            m = re.match(r"^(\w+):\s+(\d+)", p[1])
            if m:
                mem[m.group(1)] = int(m.group(2))
        elif tag == "L" and len(p) == 2:
            f = p[1].split()
            if len(f) >= 3:
                out["load1"], out["load5"], out["load15"] = (_num(x) for x in f[:3])
        elif tag == "C" and len(p) == 2:
            out["cfg_home"] = p[1]
        elif tag == "F" and len(p) == 6:
            mount, size, used, avail = p[2], _num(p[3]), _num(p[4]), _num(p[5])
            if mount in seen_mounts or used is None or avail is None or used + avail <= 0:
                continue
            seen_mounts.add(mount)
            out["disk"].append({"mount": mount, "used_pct": round(used * 100.0 / (used + avail), 1),
                                "size_kb": int(size or 0), "avail_kb": int(avail)})
    if len(s.get("S1", [])) >= 4 and len(s.get("S2", [])) >= 4:
        a, b = s["S1"], s["S2"]
        total = sum(b) - sum(a)
        idle = (b[3] + (b[4] if len(b) > 4 else 0)) - (a[3] + (a[4] if len(a) > 4 else 0))
        if total > 0:
            out["cpu"] = round(max(0.0, min(100.0, (total - idle) * 100.0 / total)), 1)
    if mem.get("MemTotal"):
        avail = mem.get("MemAvailable")
        if avail is None:
            avail = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
        out["mem"] = round(max(0.0, min(100.0, (mem["MemTotal"] - avail) * 100.0 / mem["MemTotal"])), 1)
    secs = up["T2"] - up["T1"] if "T1" in up and "T2" in up else 1.0
    if not 0.5 <= secs <= 10:                   # clock oddities: fall back to the probe's one-second sleep
        secs = 1.0
    per_s = lambda v: round(v / secs, 1)
    if d["D1"] and d["D2"]:
        r = w = ri = wi = 0
        for dev, b in d["D2"].items():
            a = d["D1"].get(dev)
            if not a:
                continue
            ri += max(0, b[0] - a[0])
            r += max(0, b[1] - a[1]) * 512
            wi += max(0, b[2] - a[2])
            w += max(0, b[3] - a[3]) * 512
        out["io"] = {"read_bps": per_s(r), "write_bps": per_s(w), "read_iops": per_s(ri), "write_iops": per_s(wi)}
    if nd["N1"] and nd["N2"]:
        rx = tx = 0
        for dev, b in nd["N2"].items():
            a = nd["N1"].get(dev)
            if a:
                rx += max(0, b[0] - a[0])      # a counter that went back (wrapped, or the interface was reset): 0
                tx += max(0, b[1] - a[1])
        out["net"] = {"in_bps": per_s(rx), "out_bps": per_s(tx)}
    return out


def run_host(c, ctx, out):
    t = c["t"]
    script, want, key = host_script(t, ctx.runner.user)
    code, text = ctx.sh(t, "bash -s", stdin=script, timeout=60)
    try:
        data = parse_host(text)
    except ValueError as e:
        out(f"{t['host']}: couldn't read metrics ({e})\n")
        return 1, {"host": t["host"], "error": str(e)}
    if want:
        _cfg_cache[key] = (time.time(), data["cfg_home"])
    disks = ", ".join(f"{x['mount']} {x['used_pct']}%" for x in data["disk"])
    n = data.get("net")
    net = n and f", net in {n['in_bps']:.0f} B/s out {n['out_bps']:.0f} B/s"
    out(f"{t['host']}: cpu {data['cpu']}%, mem {data['mem']}%, load {data['load1']}, disk {disks or 'n/a'}{net or ''}\n")
    data["host"] = t["host"]
    return 0, data


# ---------------------------------------------------------------- OCI Monitoring
class OCIError(Exception):
    pass


_signed = {}                # endpoint override -> (when, OCIMonitoring) signed by the instance principal


def oci_endpoint_override(config=None):
    """PEGASUS_OCI_ENDPOINT, or "oci": {"endpoint": ...} in config.json: a different Monitoring endpoint (a private
    endpoint, or the dev stack's stand-in). Plain http is only accepted for localhost, and is used unsigned."""
    return (os.environ.get("PEGASUS_OCI_ENDPOINT") or ((config or {}).get("oci") or {}).get("endpoint") or "").rstrip("/")


def is_local_http(url):
    u = urlparse(url)
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


def sdk_available(config=None):
    return importlib.util.find_spec("oci") is not None or is_local_http(oci_endpoint_override(config))


class OCIMonitoring:
    """The two Monitoring API calls Pegasus needs, signed by the instance principal."""

    def __init__(self, endpoint, signer, session=None):
        self.endpoint, self.signer, self.s = endpoint, signer, session or requests.Session()
        self.calls, self.last = 0, 0.0

    @classmethod
    def connect(cls, config=None):
        override = oci_endpoint_override(config)
        if override and is_local_http(override):
            return cls(override, None)
        try:
            import oci  # noqa: F401  (optional dependency)
            from oci.auth.signers import InstancePrincipalsSecurityTokenSigner
        except ImportError:
            raise OCIError("OCI SDK not installed on the connector: run install.sh --oci (or pip install oci)") from None
        hit = _signed.get(override)
        if hit and time.time() - hit[0] < 3600:             # the signer refreshes its own token; reuse it a while
            return hit[1]
        try:
            signer = InstancePrincipalsSecurityTokenSigner()
        except Exception as e:                   # not on OCI, or no dynamic group yet
            hint = "only works on an OCI compute instance" if "compute instance" in str(e) else str(e)[:150]
            raise OCIError(f"Couldn't sign in as this instance (instance principal): {hint}") from None
        api = cls(override or f"https://telemetry.{signer.region}.oraclecloud.com", signer)
        _signed[override] = (time.time(), api)
        return api

    def call(self, method, path, params, body=None):
        url = self.endpoint + OCI_API + path
        for attempt in range(OCI_RETRIES + 1):
            wait = OCI_PACE - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                r = self.s.request(method, url, params=params, json=body, auth=self.signer, timeout=30)
            except requests.RequestException as e:
                raise OCIError(f"Couldn't reach OCI Monitoring at {self.endpoint}: {e.__class__.__name__}") from None
            if r.status_code == 429 and attempt < OCI_RETRIES:
                try:
                    delay = float(r.headers.get("Retry-After") or 0)
                except ValueError:
                    delay = 0
                time.sleep(min(max(delay, OCI_BACKOFF * 2 ** attempt), 30))
                continue
            if r.status_code in (401, 403, 404):
                raise OCIError("Not authorised: check the IAM policy (read metrics, read alarms and read instances "
                               "in the compartment, for the connector's dynamic group)")
            if r.status_code == 429:
                raise OCIError("OCI is rate-limiting this tenancy (429); the next round will try again")
            if r.status_code >= 400:
                try:
                    msg = r.json().get("message") or r.text[:200]
                except ValueError:
                    msg = r.text[:200]
                raise OCIError(f"OCI Monitoring said {r.status_code}: {msg}")
            return r
        raise OCIError("OCI is rate-limiting this tenancy")

    def summarize(self, compartment, query, minutes=5, now=None):
        now = now or time.time()
        fmt = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
        r = self.call("POST", "/metrics/actions/summarizeMetricsData", {"compartmentId": compartment},
                      {"namespace": "oci_computeagent", "query": query, "startTime": fmt(now - minutes * 60),
                       "endTime": fmt(now), "resolution": "1m"})
        return r.json() if isinstance(r.json(), list) else []

    def firing_alarms(self, compartment):
        out, page = [], None
        for _ in range(20):
            params = {"compartmentId": compartment, "status": "FIRING", "limit": 1000}
            if page:
                params["page"] = page
            r = self.call("GET", "/alarms/status", params)
            out += [a for a in (r.json() or []) if isinstance(a, dict) and a.get("status", "FIRING") == "FIRING"]
            page = r.headers.get("opc-next-page")
            if not page:
                break
        return out


def ctx_config(ctx):
    import json
    try:
        with open(ctx.config_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def latest_point(series):
    pts = [p for p in series.get("aggregatedDatapoints") or [] if isinstance(p.get("value"), (int, float))]
    return max(pts, key=lambda p: str(p.get("timestamp") or ""))["value"] if pts else None


def run_oci_metrics(c, ctx, out):
    comp = c["compartment_id"]
    try:
        api = OCIMonitoring.connect(ctx_config(ctx))
        hosts, series = {}, 0
        for name, (query, key) in OCI_METRICS.items():
            for s in api.summarize(comp, query):
                dims = s.get("dimensions") or {}
                host = str(dims.get("resourceDisplayName") or "")[:253]
                v = latest_point(s)
                if not host or v is None:
                    continue
                series += 1
                h = hosts.setdefault(host, {"resource_id": dims.get("resourceId")})
                if isinstance(key, tuple):
                    h.setdefault(key[0], {})[key[1]] = round(float(v), 1)
                else:
                    h[key] = round(float(v), 2)
    except OCIError as e:
        out(f"OCI metrics for {comp}: {e}\n")
        return 1, {"compartment_id": comp, "error": str(e)}
    out(f"OCI metrics for {comp}: {series} series from {len(hosts)} instance(s) in {api.calls} calls\n")
    return 0, {"compartment_id": comp, "hosts": hosts, "series": series}


def run_oci_alarms(c, ctx, out):
    comp = c["compartment_id"]
    try:
        api = OCIMonitoring.connect(ctx_config(ctx))
        alarms = api.firing_alarms(comp)
    except OCIError as e:
        out(f"OCI alarms for {comp}: {e}\n")
        return 1, {"compartment_id": comp, "error": str(e)}
    clean = [{"id": str(a.get("id") or "")[:255], "name": str(a.get("displayName") or "OCI alarm")[:200],
              "severity": str(a.get("severity") or "WARNING").upper()[:20],
              "triggered": str(a.get("timestampTriggered") or "")[:40],
              "summary": str(a.get("alarmSummary") or "")[:300]} for a in alarms if a.get("id")]
    out(f"OCI alarms for {comp}: {len(clean)} firing\n")
    return 0, {"compartment_id": comp, "alarms": clean}


# ---------------------------------------------------------------- logs
def log_script(c):
    head = (f"SUB={shlex.quote(c['sub'])}\nPAT={shlex.quote(c['pat'])}\nLINES={int(c['lines'])}\n"
            f"BYTES={MAX_BYTES}\n")
    t = c["t"]
    if t["env_script"]:
        head = f". {shlex.quote(t['env_script'])} >/dev/null 2>&1\n" + head
    return head + LOG_SCRIPT


def run_logs(c, ctx, out):
    t = c["t"]
    wrapper = "bash -l -s"
    if t["os_user"] and t["os_user"] != ctx.runner.user:
        wrapper = f"sudo -n -iu {shlex.quote(t['os_user'])} bash -l -s"
    code, text = ctx.sh(t, wrapper, stdin=log_script(c), timeout=120)
    first, _, body = text.partition("\n")
    p = first.strip().split("|")
    if p[0] != "LOG" or len(p) < 3 or p[1] != "file":
        why = p[2] if p[0] == "LOG" and len(p) > 2 else (first.strip() or "no answer")[:300]
        out(f"Couldn't read the {c['log']} log on {t['host']}: {why}\n")
        return 1, {"error": why}
    path, size, mtime = p[2], int(p[3]) if len(p) > 3 and p[3].isdigit() else None, p[4] if len(p) > 4 else ""
    if len(body.encode()) > MAX_BYTES:
        body = body.encode()[-MAX_BYTES:].decode("utf-8", "replace")
    n = body.count("\n")
    out(f"== {path} on {t['host']} (last {n} lines; file changed {mtime or 'unknown'}) ==\n")
    out(body if body.endswith("\n") or not body else body + "\n")
    return 0, {"file": path, "size": size, "lines": n, "modified": mtime}


def run(op, c, ctx, out):
    if op == "logs.read":
        return run_logs(c, ctx, out)
    if op == "metrics.host":
        return run_host(c, ctx, out)
    if op == "metrics.oci":
        return run_oci_metrics(c, ctx, out)
    if op == "alarms.oci":
        return run_oci_alarms(c, ctx, out)
    raise OperationError("unhandled operation")
