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
# disk activity and network traffic, per second: (API object, key) -> stored metric
IO_KEYS = ("read_bps", "write_bps", "read_iops", "write_iops")
NET_KEYS = ("in_bps", "out_bps")
RATE_METRICS = {**{("io", k): "io_" + k for k in IO_KEYS}, **{("net", k): "net_" + k for k in NET_KEYS}}
METRICS = {"cpu": "cpu", "mem": "mem", "load": "load", "disk": "disk",          # what /metrics accepts -> stored
           "disk_read_bps": "io_read_bps", "disk_write_bps": "io_write_bps",
           "disk_read_iops": "io_read_iops", "disk_write_iops": "io_write_iops",
           "net_in_bps": "net_in_bps", "net_out_bps": "net_out_bps"}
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
CREATE TABLE IF NOT EXISTS alarms (id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT NOT NULL, env TEXT,
  host TEXT, metric TEXT, mount TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL, title TEXT NOT NULL, value REAL,
  threshold REAL, source TEXT NOT NULL, ext_id TEXT, dedupe TEXT NOT NULL, state TEXT NOT NULL,
  first_seen REAL NOT NULL, last_seen REAL NOT NULL, cleared_at REAL, acked_by TEXT, acked_at REAL,
  ticket_system TEXT, ticket_key TEXT, ticket_url TEXT, ticket_error TEXT, ticket_sev TEXT,
  ticket_cleared INTEGER NOT NULL DEFAULT 0, ticket_tries INTEGER NOT NULL DEFAULT 0, ticket_next REAL, ticket_busy REAL);
CREATE INDEX IF NOT EXISTS alarms_client ON alarms (client_id, state, last_seen);
CREATE UNIQUE INDEX IF NOT EXISTS alarms_open_once ON alarms (client_id, dedupe) WHERE state='open';
CREATE TABLE IF NOT EXISTS alarm_rules (client_id TEXT PRIMARY KEY, rules TEXT NOT NULL, sla TEXT NOT NULL,
  updated_by TEXT, updated_at REAL, overrides TEXT, tickets TEXT);
CREATE TABLE IF NOT EXISTS domain_history (client_id TEXT NOT NULL, env TEXT NOT NULL, host_key TEXT NOT NULL,
  role TEXT NOT NULL, domain TEXT NOT NULL, state TEXT NOT NULL, planned INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL,
  job_id TEXT);
CREATE INDEX IF NOT EXISTS domain_history_env ON domain_history (client_id, env, at);
CREATE TABLE IF NOT EXISTS uptime_daily (client_id TEXT NOT NULL, env TEXT NOT NULL, date TEXT NOT NULL,
  observed_seconds REAL NOT NULL, down_seconds REAL NOT NULL, uptime_pct REAL NOT NULL, computed_at REAL NOT NULL,
  PRIMARY KEY (client_id, env, date));
"""
# columns added after the first release (app.init_db adds them to an existing database)
MIGRATIONS = {"alarms": [("ticket_system", "TEXT"), ("ticket_key", "TEXT"), ("ticket_url", "TEXT"),
                         ("ticket_error", "TEXT"), ("ticket_sev", "TEXT"),
                         ("ticket_cleared", "INTEGER NOT NULL DEFAULT 0"),
                         ("ticket_tries", "INTEGER NOT NULL DEFAULT 0"), ("ticket_next", "REAL"),
                         ("ticket_busy", "REAL")],
              "alarm_rules": [("overrides", "TEXT"), ("tickets", "TEXT")]}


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
    for (group, key), metric in RATE_METRICS.items():
        v = (data.get(group) or {}).get(key) if isinstance(data.get(group), dict) else None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            out.append((metric, "", float(v)))
    return out


def merge_sources(ssh, oci):
    """{host: [(metric, mount, value, source)]}: OCI's values (cpu, memory, load, disk activity, network traffic) win
    where OCI has them, metric by metric; everything else, and disk use always, comes from SSH."""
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
    """Drop raw samples, rollups and domain history past their retention. Returns rows removed."""
    now = now or time.time()
    n = c.execute("DELETE FROM metric_samples WHERE t<?", (now - RAW_KEEP,)).rowcount
    cut = now - UPTIME_KEEP          # each domain keeps its last state from before the cut-off: it's still its state
    n += c.execute("DELETE FROM domain_history WHERE at<? AND rowid NOT IN (SELECT MAX(rowid) FROM domain_history "
                   "WHERE at<? GROUP BY client_id, env, host_key, role, domain)", (cut, cut)).rowcount
    n += c.execute("DELETE FROM uptime_daily WHERE date<?", (day_of(now - 400 * 86400),)).rowcount
    for step, keep in ROLLUP_KEEP.items():
        n += c.execute("DELETE FROM metric_rollups WHERE step=? AND t<?", (step, now - keep)).rowcount
    return n


# ---------------------------------------------------------------- queries
def latest(c, cid):
    """{host: {"cpu": (value, t, source), "mem": ..., "load": ..., "io_read_bps": ..., "net_in_bps": ...,
    "disk": {mount: (value, t)}}}"""
    out = {}
    names = ("cpu", "mem", "load", "disk") + tuple(RATE_METRICS.values())
    for r in c.execute("SELECT host, metric, mount, value, t, source FROM metric_latest WHERE client_id=? AND "
                       f"metric IN ({','.join('?' * len(names))})", (cid, *names)):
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
    rate_times = [lv[m][1] for m in RATE_METRICS.values() if lv.get(m)]
    newest = max(times + rate_times + [t for _, t in lv["disk"].values()]) if times or rate_times or lv["disk"] else None
    # a mount that stopped being reported (unmounted, or PS_CFG_HOME moved) drops off after 15 minutes
    disk = [{"mount": m, "used_pct": r1(v)} for m, (v, t) in sorted(lv["disk"].items(), key=lambda x: (x[0] != "/u01", x[0]))
            if newest and newest - t <= 900]
    src = (cpu or mem or (None, None, None))[2]

    def rates(group, keys):
        # like disk mounts: a value that stopped coming (an older connector again) drops off after 15 minutes
        vals = {k: lv.get(RATE_METRICS[(group, k)]) for k in keys}
        vals = {k: r1(v[0]) if v and newest and newest - v[1] <= 900 else None for k, v in vals.items()}
        return vals if any(v is not None for v in vals.values()) else None
    return {"env": env, "host": host, "source": src if src else ("ssh" if lv["disk"] else None),
            "sampled_at": isoz(max(times)) if times else (isoz(newest) if newest else None),
            "cpu": r1(cpu[0]) if cpu else None, "mem": r1(mem[0]) if mem else None,
            "load1": round(load[0], 2) if load else None, "disk": disk,
            "io": rates("io", IO_KEYS), "net": rates("net", NET_KEYS), "alarms_open": alarms_open}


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


# ---------------------------------------------------------------- alarm rules and SLA targets
DEFAULT_RULES = [{"metric": "cpu", "warn": 85, "crit": None, "for_minutes": 10},
                 {"metric": "mem", "warn": 90, "crit": None, "for_minutes": 10},
                 {"metric": "disk", "warn": 85, "crit": 95, "for_minutes": 0}]
DEFAULT_SLA = {"prod": 99.9, "nonprod": 99.0}
RULE_METRICS = ("cpu", "mem", "disk")
LABELS = {"cpu": "CPU", "mem": "Memory", "disk": "Disk"}
CLEAR_MARGIN = 1.0          # an open alarm clears once the value is this far below its warning threshold


DEFAULT_TICKETS = {"enabled": False, "severities": ["critical"], "system": None}
SEVERITIES = ("warning", "critical")
TICKET_SYSTEMS = ("jira", "servicenow")


def get_rules(c, cid):
    """{rules, sla, overrides, tickets} for a client (defaults until someone saves them)."""
    import json
    r = c.execute("SELECT * FROM alarm_rules WHERE client_id=?", (cid,)).fetchone()
    if not r:
        return {"rules": [dict(x) for x in DEFAULT_RULES], "sla": dict(DEFAULT_SLA), "overrides": [],
                "tickets": dict(DEFAULT_TICKETS)}
    return {"rules": json.loads(r["rules"]), "sla": json.loads(r["sla"]),
            "overrides": json.loads(r["overrides"] or "[]"),
            "tickets": dict(DEFAULT_TICKETS, **json.loads(r["tickets"] or "{}"))}


def rules_for(rules, overrides, env):
    """{metric: rule} for one environment: its overrides, the client's defaults for the rest."""
    out = {r["metric"]: r for r in rules}
    for o in overrides or []:
        if env is not None and o.get("env") == env and o.get("metric") in out:
            out[o["metric"]] = o
    return out


def _pct(v, what, low=0):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not ((low <= v <= 100) if low else (0 < v <= 100)):
        raise ValueError(f"{what} must be a number between {low} and 100, or empty.")
    return round(float(v), 1) if v != int(v) else int(v)


def clean_rules(body):
    """The body of PUT alarm-rules, checked. Every metric must be there once. Raises ValueError with a sentence."""
    if not isinstance(body, dict) or not isinstance(body.get("rules"), list) or not isinstance(body.get("sla"), dict):
        raise ValueError("Send rules (a list) and sla (prod and nonprod).")
    rules = {}
    for r in body["rules"]:
        if not isinstance(r, dict) or r.get("metric") not in RULE_METRICS:
            raise ValueError("Each rule needs a metric: cpu, mem or disk.")
        m = r["metric"]
        if m in rules:
            raise ValueError(f"{LABELS[m]} is listed twice.")
        warn, crit = _pct(r.get("warn"), f"{LABELS[m]} warning"), _pct(r.get("crit"), f"{LABELS[m]} critical")
        if warn is not None and crit is not None and crit <= warn:
            raise ValueError(f"{LABELS[m]}: the critical threshold must be above the warning one.")
        fm = r.get("for_minutes", 0)
        if isinstance(fm, bool) or not isinstance(fm, int) or not 0 <= fm <= 1440:
            raise ValueError(f"{LABELS[m]}: for_minutes must be a whole number from 0 to 1440.")
        rules[m] = {"metric": m, "warn": warn, "crit": crit, "for_minutes": fm}
    missing = [LABELS[m] for m in RULE_METRICS if m not in rules]
    if missing:
        raise ValueError(f"Missing a rule for {', '.join(missing)}.")
    sla = {}
    for tier in ("prod", "nonprod"):
        v = body["sla"].get(tier)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 50 <= v <= 100:
            raise ValueError(f"The {tier} SLA must be a percentage between 50 and 100.")
        sla[tier] = float(v)
    return {"rules": [rules[m] for m in RULE_METRICS], "sla": sla}


def clean_overrides(items, envs):
    """Per-environment levels from PUT alarm-rules. envs: the client's environment names."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError("overrides must be a list.")
    out, seen = [], set()
    by_lower = {e.lower(): e for e in envs}
    for o in items:
        if not isinstance(o, dict):
            raise ValueError("Each override needs env, metric, warn, crit and for_minutes.")
        env = by_lower.get(str(o.get("env") or "").strip().lower())
        if not env:
            raise ValueError(f"There's no environment called {str(o.get('env') or '').strip() or '(empty)'}.")
        m = o.get("metric")
        if m not in RULE_METRICS:
            raise ValueError(f"{env}: each override needs a metric: cpu, mem or disk.")
        if (env, m) in seen:
            raise ValueError(f"{env}: {LABELS[m]} is overridden twice.")
        seen.add((env, m))
        what = f"{env} {LABELS[m]}"
        warn, crit = _pct(o.get("warn"), f"{what} warning", low=1), _pct(o.get("crit"), f"{what} critical", low=1)
        if warn is not None and crit is not None and crit <= warn:
            raise ValueError(f"{what}: the critical threshold must be above the warning one.")
        fm = o.get("for_minutes", 0)
        if isinstance(fm, bool) or not isinstance(fm, int) or not 0 <= fm <= 120:
            raise ValueError(f"{what}: for_minutes must be a whole number from 0 to 120.")
        out.append({"env": env, "metric": m, "warn": warn, "crit": crit, "for_minutes": fm})
    return out


def clean_tickets(t, connected_systems, default_system):
    """The tickets settings from PUT alarm-rules. connected_systems: the ticketing systems set up for the client."""
    if t is None:
        return None
    if not isinstance(t, dict):
        raise ValueError("tickets must be an object with enabled, severities and system.")
    enabled = t.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("tickets.enabled must be true or false.")
    sev = t.get("severities", DEFAULT_TICKETS["severities"])
    if not isinstance(sev, list) or any(x not in SEVERITIES for x in sev):
        raise ValueError("tickets.severities can be warning and critical.")
    system = t.get("system") or default_system
    if system not in TICKET_SYSTEMS:
        raise ValueError("tickets.system must be jira or servicenow.")
    if enabled and system not in connected_systems:
        raise ValueError("Connect Jira or ServiceNow first")
    if enabled and not sev:
        raise ValueError("Choose which severities raise a ticket.")
    return {"enabled": enabled, "severities": [x for x in SEVERITIES if x in sev], "system": system}


def put_rules(c, cid, clean, who, now=None):
    """clean: {rules, sla} and optionally overrides and tickets (left as they were when missing)."""
    import json
    have = get_rules(c, cid)
    overrides = clean.get("overrides") if clean.get("overrides") is not None else have["overrides"]
    tickets = clean.get("tickets") if clean.get("tickets") is not None else have["tickets"]
    c.execute("INSERT INTO alarm_rules (client_id, rules, sla, overrides, tickets, updated_by, updated_at) "
              "VALUES (?,?,?,?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET rules=excluded.rules, sla=excluded.sla, "
              "overrides=excluded.overrides, tickets=excluded.tickets, updated_by=excluded.updated_by, "
              "updated_at=excluded.updated_at",
              (cid, json.dumps(clean["rules"]), json.dumps(clean["sla"]), json.dumps(overrides), json.dumps(tickets),
               who, now or time.time()))


# ---------------------------------------------------------------- alarms: open, escalate, clear
def alarm_view(r):
    return {"id": r["id"], "severity": r["severity"], "title": r["title"], "env": r["env"], "host": r["host"],
            "metric": r["metric"], "value": r1(r["value"]), "source": r["source"],
            "threshold": None if r["threshold"] is None else (int(r["threshold"]) if r["threshold"] == int(r["threshold"])
                                                               else r["threshold"]),
            "state": r["state"], "first_seen": isoz(r["first_seen"]), "last_seen": isoz(r["last_seen"]),
            "cleared_at": isoz(r["cleared_at"]), "acked_by": r["acked_by"], "acked_at": isoz(r["acked_at"]),
            "ticket": {"key": r["ticket_key"], "url": r["ticket_url"]} if r["ticket_key"] else None,
            "ticket_error": r["ticket_error"] or None}


def _held(c, cid, host, metric, mount, threshold, minutes, now):
    """True if every sample of the last `minutes` is at or above threshold, and there are samples going back that
    far (a host that only just started reporting hasn't been high for ten minutes yet)."""
    window = minutes * 60
    r = c.execute("SELECT MIN(value) v, MIN(t) first FROM metric_samples WHERE client_id=? AND host=? AND metric=? "
                  "AND mount=? AND t>=? AND t<=?", (cid, host, metric, mount, now - window - 45, now + 1)).fetchone()
    return r["v"] is not None and r["v"] >= threshold and r["first"] <= now - window + 75


def level(c, cid, host, metric, mount, value, rule, now):
    """(severity, threshold) the value is at under the rule, or (None, None)."""
    for sev, key in (("critical", "crit"), ("warning", "warn")):
        th = rule.get(key)
        if th is None or value < th:
            continue
        if rule.get("for_minutes") and not _held(c, cid, host, metric, mount, th, rule["for_minutes"], now):
            continue
        return sev, th
    return None, None


def title_for(metric, mount, value):
    return f"{LABELS.get(metric, metric)}{' ' + mount if mount else ''} at {value:.0f}%"


def upsert_alarm(c, cid, dedupe, now, **f):
    """Open an alarm, or update the open one with this dedupe key. Returns ("opened" | "escalated" | "updated", id)."""
    r = c.execute("SELECT * FROM alarms WHERE client_id=? AND dedupe=? AND state='open'", (cid, dedupe)).fetchone()
    if r:
        c.execute("UPDATE alarms SET severity=?, title=?, value=?, threshold=?, last_seen=?, env=COALESCE(?, env) "
                  "WHERE id=?", (f["severity"], f["title"], f.get("value"), f.get("threshold"), now, f.get("env"),
                                 r["id"]))
        up = r["severity"] == "warning" and f["severity"] == "critical"
        return ("escalated" if up else "updated"), r["id"]
    cur = c.execute("INSERT INTO alarms (client_id, env, host, metric, mount, severity, title, value, threshold, source, "
                    "ext_id, dedupe, state, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?)",
                    (cid, f.get("env"), f.get("host"), f.get("metric"), f.get("mount") or "", f["severity"], f["title"],
                     f.get("value"), f.get("threshold"), f["source"], f.get("ext_id"), dedupe, now, now))
    return "opened", cur.lastrowid


def ticket_backoff(tries):
    """Seconds to wait before trying a ticket again after `tries` failures: 1, 2, 4 ... minutes, at most an hour."""
    return min(60 * 2 ** max(tries - 1, 0), 3600) - 5      # a little under, so the next round's tick qualifies


def clear_alarm(c, alarm_id, now):
    c.execute("UPDATE alarms SET state='cleared', cleared_at=?, last_seen=? WHERE id=? AND state='open'",
              (now, now, alarm_id))


def evaluate(c, cid, by_host, envs, rules, now, overrides=None):
    """Check this round's samples against the rules: open, escalate, keep or clear one alarm per host, metric and
    mount. by_host: {host: [(metric, mount, value, source)]}; envs: {host: env}; overrides: per-environment levels
    that beat the client's rules. Returns [(event, alarm id)] for the alarms opened or escalated (the ones worth an
    email)."""
    events = []
    for host, values in by_host.items():
        rule_of = rules_for(rules, overrides, envs.get(host))
        seen = set()
        for metric, mount, value, _src in values:
            rule = rule_of.get(metric)
            if not rule:
                continue
            key = f"pegasus|{host}|{metric}|{mount}"
            seen.add(key)
            sev, th = level(c, cid, host, metric, mount, value, rule, now)
            if sev:
                ev, aid = upsert_alarm(c, cid, key, now, severity=sev, title=title_for(metric, mount, value),
                                       value=value, threshold=th, env=envs.get(host), host=host, metric=metric,
                                       mount=mount, source="pegasus")
                if ev in ("opened", "escalated"):
                    events.append((ev, aid))
                continue
            r = c.execute("SELECT * FROM alarms WHERE client_id=? AND dedupe=? AND state='open'", (cid, key)).fetchone()
            if not r:
                continue
            if rule.get("warn") is not None and value >= rule["warn"] - CLEAR_MARGIN:
                c.execute("UPDATE alarms SET value=?, last_seen=?, title=? WHERE id=?",          # not clearly down yet
                          (value, now, title_for(metric, mount, value), r["id"]))
            else:
                clear_alarm(c, r["id"], now)
        # a mount no longer reported on a host that did report this round: its disk alarm clears
        for r in c.execute("SELECT id, dedupe FROM alarms WHERE client_id=? AND host=? AND source='pegasus' AND "
                           "state='open' AND metric='disk'", (cid, host)).fetchall():
            if r["dedupe"] not in seen and any(m == "disk" for m, _, _, _ in values):
                clear_alarm(c, r["id"], now)
    return events


# ---------------------------------------------------------------- uptime, from domain status history
# domain_history keeps each domain's state only when it changes (running / stopped / unreachable), from status
# checks, starts, stops and patching. A stop Pegasus was asked to do (a stop, restart, clear cache, schedule or
# patching job) is planned, and stays planned until the domain is seen running again: planned downtime doesn't count
# against uptime. An environment is down while any of its domains is stopped or unreachable without being planned.
DOWN = ("stopped", "unreachable")
UPTIME_KEEP = 400 * 86400


def record_history(c, cid, env, host_key, role, domain, state, at, job_id=None, deliberate=False):
    """Remember a domain's state if it changed. Returns True when a row was written."""
    if state not in ("running",) + DOWN or not env:
        return False
    prev = c.execute("SELECT state, planned FROM domain_history WHERE client_id=? AND env=? AND host_key=? AND role=? "
                     "AND domain=? AND at<=? ORDER BY at DESC, rowid DESC LIMIT 1",
                     (cid, env, host_key or "", role or "", domain or "", at)).fetchone()
    planned = 0
    if state in DOWN:
        planned = 1 if deliberate or (prev and prev["state"] in DOWN and prev["planned"]) else 0
    if prev and prev["state"] == state and prev["planned"] == planned:
        return False
    c.execute("INSERT INTO domain_history (client_id, env, host_key, role, domain, state, planned, at, job_id) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (cid, env, host_key or "", role or "", domain or "", state, planned, at, job_id))
    return True


def day_of(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d")


def midnight(t):
    return bucket(t, 86400)


def describe_down(keys, hosts):
    """'Domain down: APPDOM', 'Domains down: A, B', or 'Server unreachable: host'."""
    unreach = sorted({hosts.get(k[0], k[0]) for k, st in keys if st == "unreachable"})
    down = sorted({k[2] for k, st in keys if st == "stopped"})
    parts = []
    if down:
        parts.append(("Domain down: " if len(down) == 1 else "Domains down: ") + ", ".join(down))
    if unreach:
        parts.append(("Server unreachable: " if len(unreach) == 1 else "Servers unreachable: ") + ", ".join(unreach))
    return "; ".join(parts) or "Down"


def uptime(c, cid, env, keys, start, end, hosts=None):
    """Uptime of one environment between start and end (epoch seconds).

    keys: the environment's current domains as (host_key, role, domain); history of removed domains is ignored.
    Returns {"uptime_pct", "observed", "down", "days": [{"date", "uptime_pct", "observed", "down"}],
    "incidents": [{"start", "end", "minutes", "reason"}]}. Time before the first status Pegasus saw for the
    environment isn't counted; days with nothing observed are left out; uptime_pct is None with nothing observed."""
    hosts = hosts or {}
    keys = set(keys)
    rows = [r for r in c.execute("SELECT host_key, role, domain, state, planned, at FROM domain_history WHERE "
                                 "client_id=? AND env=? AND at<? ORDER BY at, rowid", (cid, env, end))
            if (r["host_key"], r["role"], r["domain"]) in keys]
    empty = {"uptime_pct": None, "observed": 0, "down": 0, "days": [], "incidents": []}
    if not rows:
        return empty
    obs_start = max(start, rows[0]["at"])
    if obs_start >= end:
        return empty
    cur, i = {}, 0
    while i < len(rows) and rows[i]["at"] <= obs_start:
        r = rows[i]
        cur[(r["host_key"], r["role"], r["domain"])] = (r["state"], r["planned"])
        i += 1

    def down_now():
        return [(k, st) for k, (st, pl) in cur.items() if st in DOWN and not pl]
    intervals, since, reason = [], None, None
    d = down_now()
    if d:
        since, reason = obs_start, describe_down(d, hosts)
    for r in rows[i:]:
        cur[(r["host_key"], r["role"], r["domain"])] = (r["state"], r["planned"])
        d = down_now()
        if d and since is None:
            since, reason = r["at"], describe_down(d, hosts)
        elif not d and since is not None:
            intervals.append((since, r["at"], reason, False))
            since = None
    if since is not None:
        intervals.append((since, end, reason, True))
    days, total_down = [], 0.0
    t = midnight(obs_start)
    while t < end:
        a, b = max(t, obs_start), min(t + 86400, end)
        if b > a:
            down = sum(max(0.0, min(b, y) - max(a, x)) for x, y, _, _ in intervals)
            days.append({"date": day_of(t), "uptime_pct": round(100.0 * (1 - down / (b - a)), 2), "observed": b - a,
                         "down": down})
            total_down += down
        t += 86400
    observed = end - obs_start
    return {"uptime_pct": round(100.0 * (1 - total_down / observed), 2), "observed": observed, "down": total_down,
            "days": days,
            "incidents": [{"start": isoz(x), "end": None if ongoing else isoz(y), "minutes": int(round((y - x) / 60)),
                           "reason": why} for x, y, why, ongoing in intervals]}


def store_daily(c, cid, env, days, now, today):
    """Keep finished days (not today) in uptime_daily, for reports."""
    for d in days:
        if d["date"] < today:
            c.execute("INSERT INTO uptime_daily (client_id, env, date, observed_seconds, down_seconds, uptime_pct, "
                      "computed_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(client_id, env, date) DO UPDATE SET "
                      "observed_seconds=excluded.observed_seconds, down_seconds=excluded.down_seconds, "
                      "uptime_pct=excluded.uptime_pct, computed_at=excluded.computed_at",
                      (cid, env, d["date"], d["observed"], d["down"], d["uptime_pct"], now))


# ---------------------------------------------------------------- monthly usage report
def month_bounds(month):
    """'2026-11' -> (start, end) epoch seconds (UTC). Raises ValueError."""
    y, m = (int(x) for x in month.split("-"))
    if not (2000 <= y <= 2100 and 1 <= m <= 12) or len(month) != 7:
        raise ValueError("month must look like 2026-11")
    start = dt.datetime(y, m, 1, tzinfo=dt.timezone.utc)
    end = dt.datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=dt.timezone.utc)
    return start.timestamp(), end.timestamp()


REPORT_RATES = {"io_read_bps": "disk_read_bps_avg", "io_write_bps": "disk_write_bps_avg",
                "net_in_bps": "net_in_bps_avg", "net_out_bps": "net_out_bps_avg"}


def month_usage(c, cid, start, end):
    """{host: {"cpu_avg", "cpu_max", "mem_avg", "mem_max", "disk_max_pct", "disk_read_bps_avg", "disk_write_bps_avg",
    "net_in_bps_avg", "net_out_bps_avg"}} from the daily rollups in [start, end)."""
    out = {}
    names = ("cpu", "mem", "disk") + tuple(REPORT_RATES)
    for r in c.execute("SELECT host, metric, SUM(avg * n) / SUM(n) a, MAX(max) m FROM metric_rollups WHERE client_id=? "
                       f"AND step=86400 AND t>=? AND t<? AND metric IN ({','.join('?' * len(names))}) "
                       "GROUP BY host, metric", (cid, start, end, *names)):
        h = out.setdefault(r["host"], {})
        if r["metric"] == "disk":
            h["disk_max_pct"] = r1(r["m"])
        elif r["metric"] in REPORT_RATES:
            h[REPORT_RATES[r["metric"]]] = r1(r["a"])
        else:
            h[f"{r['metric']}_avg"], h[f"{r['metric']}_max"] = r1(r["a"]), r1(r["m"])
    return out
