"""Monitoring operations: read-only, run every minute by the control plane's poll loop.

  metrics.host   CPU, memory, load, disk I/O and disk use of one server, read over SSH from /proc and df

Same rule as everywhere else in the connector: the control plane names the operation and sends a server
description; the probe script is fixed here and only reads. Nothing it sends is run as a command.
"""
import re
import shlex
import time

from .operations import OperationError, check_target

HANDLED = ("metrics.host",)
# whole disks only (partitions, loop devices and device-mapper volumes would count the same bytes twice)
DISK_DEV = re.compile(r"^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme\d+n\d+)$")
CFG_TTL = 6 * 3600          # PS_CFG_HOME is looked up as the PeopleSoft owner at most this often per server
_cfg_cache = {}             # (address, port, os_user, env_script) -> (looked up at, PS_CFG_HOME or "")

HOST_PROBE = r'''
echo "MH|v1"
head -1 /proc/stat | sed 's/^/S1|/'
awk '$3 ~ /^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme[0-9]+n[0-9]+)$/ {print "D1|" $3 "|" $4 "|" $6 "|" $8 "|" $10}' /proc/diskstats 2>/dev/null
sleep 1
head -1 /proc/stat | sed 's/^/S2|/'
awk '$3 ~ /^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme[0-9]+n[0-9]+)$/ {print "D2|" $3 "|" $4 "|" $6 "|" $8 "|" $10}' /proc/diskstats 2>/dev/null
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
    """The probe's lines as {cpu, mem, load1, load5, load15, disk: [...], io: {...}, cfg_home}. Values it couldn't
    read are None. Raises ValueError when the probe didn't run at all."""
    if "MH|v1" not in (text or ""):
        first = next((l.strip() for l in (text or "").splitlines() if l.strip()), "no output")
        raise ValueError(first[:200])
    s, d, mem, out = {}, {"D1": {}, "D2": {}}, {}, {"cpu": None, "mem": None, "load1": None, "load5": None,
                                                     "load15": None, "disk": [], "io": None, "cfg_home": ""}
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
        out["io"] = {"read_bps": r, "write_bps": w, "read_iops": ri, "write_iops": wi}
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
    out(f"{t['host']}: cpu {data['cpu']}%, mem {data['mem']}%, load {data['load1']}, disk {disks or 'n/a'}\n")
    data["host"] = t["host"]
    return 0, data


def run(op, c, ctx, out):
    if op == "metrics.host":
        return run_host(c, ctx, out)
    raise OperationError("unhandled operation")
