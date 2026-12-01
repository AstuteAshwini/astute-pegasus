"""Monitoring storage and maths: host metric samples, rollups, and the queries behind /usage and /metrics.

Kept apart from app.py so the arithmetic can be tested on a bare SQLite connection. Every function takes the
connection `c` (rows as sqlite3.Row) and plain values; nothing here knows about Flask or sessions.

Retention
  metric_samples   raw samples, one row per value                     48 hours
  metric_rollups   step 300 (5 minutes)                                  7 days
                   step 3600 (1 hour)                                   90 days
                   step 86400 (1 day, UTC)                         13 months (400 days)
Each rollup keeps the average and the maximum of what it covers, and n (how many raw samples), so the next level up
is an n-weighted average of averages and the maximum of maxima.
"""
import datetime as dt
import time

RAW_KEEP = 48 * 3600
ROLLUP_KEEP = {300: 7 * 86400, 3600: 90 * 86400, 86400: 400 * 86400}
STEPS = (300, 3600, 86400)
RANGES = {"1h": (3600, 60), "6h": (6 * 3600, 300), "24h": (86400, 300), "7d": (7 * 86400, 3600),
          "30d": (30 * 86400, 86400)}
METRICS = {"cpu": "cpu", "mem": "mem", "load": "load", "disk": "disk"}      # what /metrics accepts
PERCENT = {"cpu", "mem", "disk"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS metric_samples (client_id TEXT NOT NULL, host TEXT NOT NULL, metric TEXT NOT NULL,
  mount TEXT NOT NULL DEFAULT '', t REAL NOT NULL, value REAL NOT NULL, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS metric_samples_series ON metric_samples (client_id, host, metric, mount, t);
CREATE INDEX IF NOT EXISTS metric_samples_t ON metric_samples (t);
CREATE TABLE IF NOT EXISTS metric_rollups (client_id TEXT NOT NULL, host TEXT NOT NULL, metric TEXT NOT NULL,
  mount TEXT NOT NULL DEFAULT '', step INTEGER NOT NULL, t REAL NOT NULL, avg REAL NOT NULL, max REAL NOT NULL,
  n INTEGER NOT NULL, PRIMARY KEY (client_id, host, metric, mount, step, t));
CREATE INDEX IF NOT EXISTS metric_rollups_t ON metric_rollups (step, t);
CREATE TABLE IF NOT EXISTS metric_latest (client_id TEXT NOT NULL, host TEXT NOT NULL, metric TEXT NOT NULL,
  mount TEXT NOT NULL DEFAULT '', t REAL NOT NULL, value REAL NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (client_id, host, metric, mount));
CREATE TABLE IF NOT EXISTS locks (name TEXT PRIMARY KEY, owner TEXT NOT NULL, until REAL NOT NULL);
"""


def isoz(t):
    """ISO 8601 UTC with a Z, as the monitoring contract has it."""
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def bucket(t, step):
    return int(t // step) * step


def r1(v):
    return None if v is None else round(float(v), 1)


# ---------------------------------------------------------------- the lock that keeps the loop to one process
def take_lock(c, name, owner, ttl, now=None):
    """True if `owner` holds the lock `name` for the next ttl seconds (taken, renewed, or taken over once the
    previous holder's lease ran out). Atomic in SQLite, so two processes never both get it."""
    now = now or time.time()
    c.execute("INSERT INTO locks (name, owner, until) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET "
              "owner=excluded.owner, until=excluded.until WHERE locks.until<? OR locks.owner=excluded.owner",
              (name, owner, now + ttl, now))
    r = c.execute("SELECT owner FROM locks WHERE name=?", (name,)).fetchone()
    return bool(r and r["owner"] == owner)


# ---------------------------------------------------------------- samples
def host_values(data):
    """[(metric, mount, value)] from a metrics.host (or metrics.oci) result for one host. Missing values are left out
    (null, never 0)."""
    out = []
    for key, metric in (("cpu", "cpu"), ("mem", "mem"), ("load1", "load")):
        v = data.get(key)
        if isinstance(v, (int, float)):
            out.append((metric, "", float(v)))
    for d in data.get("disk") or []:
        if isinstance(d, dict) and isinstance(d.get("used_pct"), (int, float)) and d.get("mount"):
            out.append(("disk", str(d["mount"])[:200], float(d["used_pct"])))
    io = data.get("io") or {}
    for key in ("read_bps", "write_bps", "read_iops", "write_iops"):
        if isinstance(io.get(key), (int, float)):
            out.append(("io_" + key, "", float(io[key])))
    return out


def merge_sources(ssh, oci):
    """{host: [(metric, mount, value, source)]}: OCI's cpu and memory win where OCI has them; everything else, and
    disk always, comes from SSH."""
    out = {}
    for host, values in ssh.items():
        out[host] = [(m, mnt, v, "ssh") for m, mnt, v in values]
    for host, values in oci.items():
        have = {m for m, _, _ in values}
        keep = [x for x in out.get(host, []) if x[0] not in have or x[0] == "disk"]
        out[host] = keep + [(m, mnt, v, "oci") for m, mnt, v in values if m != "disk"]
    return out


def store_samples(c, cid, by_host, t):
    """Write one round of samples (by_host: {host: [(metric, mount, value, source)]}) and the latest values."""
    rows = [(cid, h, m, mnt, t, v, src) for h, vals in by_host.items() for m, mnt, v, src in vals]
    if not rows:
        return 0
    c.executemany("INSERT INTO metric_samples (client_id, host, metric, mount, t, value, source) VALUES "
                  "(?,?,?,?,?,?,?)", rows)
    c.executemany("INSERT INTO metric_latest (client_id, host, metric, mount, t, value, source) VALUES "
                  "(?,?,?,?,?,?,?) ON CONFLICT(client_id, host, metric, mount) DO UPDATE SET t=excluded.t, "
                  "value=excluded.value, source=excluded.source", rows)
    return len(rows)


# ---------------------------------------------------------------- rollups
def rollup(c, now=None, since=None):
    """Recompute every rollup bucket that new samples may have touched: 5-minute buckets from raw samples, hourly
    from 5-minute, daily from hourly. `since` (default: two buckets back at each level) widens the window, e.g.
    after the loop was stopped for a while."""
    now = now or time.time()
    src = None
    for step in STEPS:
        start = bucket(min(since, now - 2 * step) if since else now - 2 * step, step)
        if src is None:
            c.execute("INSERT INTO metric_rollups (client_id, host, metric, mount, step, t, avg, max, n) "
                      "SELECT client_id, host, metric, mount, ?, CAST(t / ? AS INTEGER) * ? AS b, AVG(value), "
                      "MAX(value), COUNT(*) FROM metric_samples WHERE t>=? GROUP BY client_id, host, metric, mount, b "
                      "ON CONFLICT(client_id, host, metric, mount, step, t) DO UPDATE SET avg=excluded.avg, "
                      "max=excluded.max, n=excluded.n", (step, step, step, start))
        else:
            c.execute("INSERT INTO metric_rollups (client_id, host, metric, mount, step, t, avg, max, n) "
                      "SELECT client_id, host, metric, mount, ?, CAST(t / ? AS INTEGER) * ? AS b, "
                      "SUM(avg * n) / SUM(n), MAX(max), SUM(n) FROM metric_rollups WHERE step=? AND t>=? "
                      "GROUP BY client_id, host, metric, mount, b "
                      "ON CONFLICT(client_id, host, metric, mount, step, t) DO UPDATE SET avg=excluded.avg, "
                      "max=excluded.max, n=excluded.n", (step, step, step, src, start))
        src = step


def cleanup(c, now=None):
    """Drop raw samples and rollups past their retention. Returns rows removed."""
    now = now or time.time()
    n = c.execute("DELETE FROM metric_samples WHERE t<?", (now - RAW_KEEP,)).rowcount
    for step, keep in ROLLUP_KEEP.items():
        n += c.execute("DELETE FROM metric_rollups WHERE step=? AND t<?", (step, now - keep)).rowcount
    return n


# ---------------------------------------------------------------- queries
def latest(c, cid):
    """{host: {"cpu": (value, t, source), "mem": ..., "load": ..., "disk": {mount: (value, t)}}}"""
    out = {}
    for r in c.execute("SELECT host, metric, mount, value, t, source FROM metric_latest WHERE client_id=? AND "
                       "metric IN ('cpu','mem','load','disk')", (cid,)):
        h = out.setdefault(r["host"], {"disk": {}})
        if r["metric"] == "disk":
            h["disk"][r["mount"]] = (r["value"], r["t"])
        else:
            h[r["metric"]] = (r["value"], r["t"], r["source"])
    return out


def usage_entry(env, host, lv, alarms_open=0):
    """One /usage host entry. A host with nothing collected yet has nulls, never zeros."""
    lv = lv or {"disk": {}}
    cpu, mem, load = lv.get("cpu"), lv.get("mem"), lv.get("load")
    times = [x[1] for x in (cpu, mem, load) if x]
    newest = max(times + [t for _, t in lv["disk"].values()]) if times or lv["disk"] else None
    # a mount that stopped being reported (unmounted, or PS_CFG_HOME moved) drops off after 15 minutes
    disk = [{"mount": m, "used_pct": r1(v)} for m, (v, t) in sorted(lv["disk"].items(), key=lambda x: (x[0] != "/u01", x[0]))
            if newest and newest - t <= 900]
    src = (cpu or mem or (None, None, None))[2]
    return {"env": env, "host": host, "source": src if src else ("ssh" if lv["disk"] else None),
            "sampled_at": isoz(max(times)) if times else (isoz(newest) if newest else None),
            "cpu": r1(cpu[0]) if cpu else None, "mem": r1(mem[0]) if mem else None,
            "load1": round(load[0], 2) if load else None, "disk": disk, "alarms_open": alarms_open}


def mounts(c, cid, host):
    return [r["mount"] for r in c.execute("SELECT mount FROM metric_latest WHERE client_id=? AND host=? AND "
                                          "metric='disk' ORDER BY mount", (cid, host))]


def series(c, cid, host, metric, rng, mount="", now=None):
    """(step seconds, [{"t", "avg", "max"}]) for a chart. 1h comes from raw samples in 60-second buckets; longer
    ranges from rollups. Buckets without samples are left out."""
    now = now or time.time()
    span, step = RANGES[rng]
    start = now - span
    if step == 60:
        rows = c.execute("SELECT CAST(t / 60 AS INTEGER) * 60 AS b, AVG(value) a, MAX(value) m FROM metric_samples "
                         "WHERE client_id=? AND host=? AND metric=? AND mount=? AND t>=? GROUP BY b ORDER BY b",
                         (cid, host, metric, mount, bucket(start, 60))).fetchall()
    else:
        rows = c.execute("SELECT t AS b, avg a, max m FROM metric_rollups WHERE client_id=? AND host=? AND metric=? "
                         "AND mount=? AND step=? AND t>=? ORDER BY t",
                         (cid, host, metric, mount, step, bucket(start, step))).fetchall()
    rnd = r1 if metric in PERCENT else (lambda v: round(v, 2))
    return step, [{"t": isoz(r["b"]), "avg": rnd(r["a"]), "max": rnd(r["m"])} for r in rows]
