"""Monitoring, phase 1: the metrics.host operation, the poll loop's light jobs, rollups and /usage and /metrics."""
import sqlite3
import time

import pytest

from conftest import drain, wait_job
from fakes import FakeServers
from pegasus_cloud import app as cp, monitoring as mon
from pegasus_connector import monitoring as cmon, operations, patching, policy

PROBE = """MH|v1
S1|cpu  1000 0 500 8000 100 0 0 0 0 0
D1|sda|100|2000|300|4000
S2|cpu  1300 0 600 8550 150 0 0 0 0 0
D2|sda|110|4048|320|8096
M|MemTotal:       1000000 kB
M|MemFree:         100000 kB
M|MemAvailable:    250000 kB
L|1.50 1.20 0.90 3/500 999
C|/u01/cfg
F|/u01|/u01|1000|725|275
F|/|/|1000|401|599
F|/u01/cfg|/u01|1000|725|275
"""


def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


def ctx():
    return cp.app.app_context()


@pytest.fixture
def clean(env):
    """Each test starts without samples or monitoring jobs, and the connector counts as online."""
    env["agent"].heartbeat()
    c = cp.connect()
    for t in ("metric_samples", "metric_rollups", "metric_latest", "locks", "alarms"):
        c.execute(f"DELETE FROM {t}")
    c.execute("DELETE FROM jobs WHERE kind IN ('metrics','oci_test') AND status IN ('queued','running')")
    c.close()
    yield c
    c = cp.connect()
    c.execute("DELETE FROM jobs WHERE kind IN ('metrics','oci_test') AND status IN ('queued','running')")
    c.close()


def metrics_round(env):
    with ctx():
        jid = cp.queue_metrics(env["cid"])
    assert jid
    drain(env)
    return wait_job(env, jid)


# ---------------------------------------------------------------- the connector side
def test_probe_parsing():
    d = cmon.parse_host(PROBE)
    # cpu: total delta 300+100+550+50 = 1000, idle+iowait delta 550+50 = 600 -> 40%
    assert d["cpu"] == 40.0
    assert d["mem"] == 75.0                                  # MemAvailable wins over MemFree
    assert (d["load1"], d["load5"], d["load15"]) == (1.5, 1.2, 0.9)
    assert [x["mount"] for x in d["disk"]] == ["/u01", "/"]  # PS_CFG_HOME on /u01 isn't counted twice
    assert d["disk"][0]["used_pct"] == 72.5
    assert d["io"] == {"read_bps": 2048 * 512, "write_bps": 4096 * 512, "read_iops": 10, "write_iops": 20}
    assert d["cfg_home"] == "/u01/cfg"


def test_probe_without_memavailable_and_missing_values():
    d = cmon.parse_host("MH|v1\nM|MemTotal: 1000 kB\nM|MemFree: 100 kB\nM|Buffers: 100 kB\nM|Cached: 300 kB\n")
    assert d["mem"] == 50.0 and d["cpu"] is None and d["load1"] is None and d["disk"] == []
    with pytest.raises(ValueError):
        cmon.parse_host("sudo: a password is required\n")


def test_probe_is_fixed_and_owner_lookup_cached():
    cmon._cfg_cache.clear()
    t = operations.check_target({"host": "h1", "ip": "10.0.0.5", "os_user": "psadm2", "env_script": "/u01/pt/psconfig.sh"})
    script, want, key = cmon.host_script(t, "opc", now=1000)
    assert want and "sudo -n -iu psadm2" in script and "/proc/stat" in script
    cmon._cfg_cache[key] = (1000, "/u01/cfg; rm -rf /")
    script, want, _ = cmon.host_script(t, "opc", now=2000)
    assert not want and "sudo" not in script and "P='/u01/cfg; rm -rf /'" in script     # quoted, never run
    assert cmon.host_script(t, "opc", now=1000 + cmon.CFG_TTL + 1)[1]
    with pytest.raises(operations.OperationError):
        patching.validate("metrics.host", {"target": {"host": "h; reboot", "ip": "1.2.3.4"}}, "opc")


def test_metrics_op_is_read_only():
    assert "metrics.host" in operations.READ_ONLY_OPERATIONS and "metrics.host" in operations.OPERATIONS
    job = {"params": {"steps": [{"op": "metrics.host", "target": {"host": "h", "ip": "10.0.0.1"}}]}}
    policy.check(dict(policy.DEFAULT, read_only=True), job)          # allowed when the client made it read-only
    with pytest.raises(ValueError):
        policy.check(dict(policy.DEFAULT, paused=True), job)          # paused still refuses everything


# ---------------------------------------------------------------- the poll loop
def test_round_collects_every_host_and_stays_out_of_recent_jobs(env, clean):
    env["fake"].metrics.update({"hrdevapp01": {"cpu": 41.2, "mem": 63.0, "load1": 1.2,
                                               "disk": {"/u01": 72.5, "/": 40.1},
                                               "io": {"read_bps": 1843200, "write_bps": 524288, "read_iops": 42,
                                                      "write_iops": 17},
                                               "net": {"in_bps": 262144, "out_bps": 1048576}}})
    try:
        j = metrics_round(env)
    finally:
        env["fake"].metrics.clear()
    assert j["status"] == "succeeded" and j["kind"] == "metrics"
    assert {s["host"] for s in j["steps"]} == {"hrdevweb01", "hrdevapp01", "hrprdapp01"}   # each server once
    hosts = env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]
    app1 = [h for h in hosts if h["host"] == "hrdevapp01"][0]
    assert app1 == {"env": "HRDEV", "host": "hrdevapp01", "source": "ssh", "sampled_at": app1["sampled_at"],
                    "cpu": 41.2, "mem": 63.0, "load1": 1.2,
                    "disk": [{"mount": "/u01", "used_pct": 72.5}, {"mount": "/", "used_pct": 40.1}],
                    "io": {"read_bps": 1843200.0, "write_bps": 524288.0, "read_iops": 42.0, "write_iops": 17.0},
                    "net": {"in_bps": 262144.0, "out_bps": 1048576.0}, "alarms_open": 0}
    assert app1["sampled_at"].endswith("Z")
    assert {h["env"] for h in hosts} == {"HRDEV", "HRPRD"}
    d = env["admin"].get(u(env, "/api/clients/{cid}")).json()
    assert all(x["kind"] != "metrics" for x in d["jobs"])
    con = [c for c in d["connectors"]][0]
    assert cp.connect().execute("SELECT last_sample FROM connectors WHERE id=?", (con["id"],)).fetchone()[0]


def test_unreachable_host_is_null_not_zero(env, clean):
    env["fake"].metrics_down.add("hrprdapp01")
    try:
        metrics_round(env)
    finally:
        env["fake"].metrics_down.clear()
    prd = [h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"] if h["host"] == "hrprdapp01"][0]
    assert prd["cpu"] is None and prd["mem"] is None and prd["sampled_at"] is None and prd["disk"] == []


def test_history_endpoint(env, clean):
    metrics_round(env)
    metrics_round(env)
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=cpu&range=1h")).json()
    assert r["step_seconds"] == 60 and r["metric"] == "cpu" and r["range"] == "1h" and r["points"]
    p = r["points"][-1]
    assert p["t"].endswith("Z") and p["max"] >= p["avg"]
    with ctx():
        mon.rollup(cp.db())
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=disk&range=6h")).json()
    assert r["step_seconds"] == 300 and r["mount"] == "/u01" and r["points"]
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=load&range=7d")).json()
    assert r["step_seconds"] == 3600 and r["points"]
    assert env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=disk&range=1h&mount=/")).ok
    assert env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=nope&metric=cpu&range=1h")).status_code == 404
    assert env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=swap")).status_code == 400
    assert env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&metric=cpu&range=2y")).status_code == 400


def test_round_skipped_while_busy_offline_or_already_waiting(env, clean):
    with ctx():
        first = cp.queue_metrics(env["cid"])
        assert first and cp.queue_metrics(env["cid"]) is None              # one waiting: that minute is dropped
        cp.db().execute("DELETE FROM jobs WHERE id=?", (first,))
        cons = [r[0] for r in cp.db().execute("SELECT id FROM connectors WHERE client_id=? AND revoked=0", (env["cid"],))]
        for n, con in enumerate(cons):          # every connector of the client is patching right now
            cp.db().execute("INSERT INTO jobs (id, client_id, environment, title, params, status, connector_id, "
                            "created_at, expires_at, kind) VALUES (?, ?, 'HRDEV', 'apply', '{\"steps\": []}', 'running', "
                            "?, ?, ?, 'apply')", (f"j_busy{n}", env["cid"], con, time.time(), time.time() + 60))
        try:
            assert cp.queue_metrics(env["cid"]) is None
        finally:
            cp.db().execute("DELETE FROM jobs WHERE id LIKE 'j_busy%'")
        cp.db().execute("UPDATE connectors SET last_seen=? WHERE client_id=?", (time.time() - 600, env["cid"]))
        assert cp.queue_metrics(env["cid"]) is None                          # offline
    env["agent"].heartbeat()


def test_stuck_round_is_given_up(env, clean):
    with ctx():
        jid = cp.queue_metrics(env["cid"])
        cp.db().execute("UPDATE jobs SET status='running', claimed_at=? WHERE id=?", (time.time() - 600, jid))
        again = cp.queue_metrics(env["cid"])
        assert again and cp.db().execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()[0] == "failed"


def test_version_gate(env, clean):
    with ctx():
        cp.db().execute("UPDATE connectors SET version='0.9.0' WHERE client_id=?", (env["cid"],))
        try:
            assert cp.queue_metrics(env["cid"]) is None
        finally:
            from pegasus_connector import __version__
            cp.db().execute("UPDATE connectors SET version=? WHERE client_id=?", (__version__, env["cid"]))
        assert cp.queue_metrics(env["cid"])


def test_job_goes_only_to_its_connector(env, clean):
    with ctx():
        jid = cp.queue_metrics(env["cid"])
        cp.db().execute("UPDATE jobs SET for_connector='k_someoneelse' WHERE id=?", (jid,))
    assert drain(env) == 0
    assert cp.connect().execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()[0] == "queued"


def test_second_process_skips_the_loop(env, clean):
    with ctx():
        c = cp.db()
        assert mon.take_lock(c, "monitoring", "p_other", 300)
        assert cp.monitor_tick() is False
        assert not c.execute("SELECT 1 FROM jobs WHERE kind='metrics' AND status='queued'").fetchone()
        c.execute("UPDATE locks SET until=? WHERE name='monitoring'", (time.time() - 1,))     # its lease ran out
        assert cp.monitor_tick(force=True) is True
        assert c.execute("SELECT owner FROM locks WHERE name='monitoring'").fetchone()[0] == cp.PROCESS_ID
        assert c.execute("SELECT 1 FROM jobs WHERE kind='metrics' AND status='queued' AND client_id=?",
                         (env["cid"],)).fetchone()
        assert not mon.take_lock(c, "monitoring", "p_other", 300)


def test_old_rounds_are_purged(env, clean):
    j = metrics_round(env)
    with ctx():
        cp.db().execute("UPDATE jobs SET created_at=? WHERE id=?", (time.time() - 7200, j["id"]))
        cp.purge_monitor_jobs()
        assert not cp.db().execute("SELECT 1 FROM jobs WHERE id=?", (j["id"],)).fetchone()
        assert not cp.db().execute("SELECT 1 FROM job_events WHERE job_id=?", (j["id"],)).fetchone()


# ---------------------------------------------------------------- the maths, on a bare database
@pytest.fixture
def bare():
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(mon.SCHEMA)
    return c


def test_rollup_maths(bare):
    day = 86400 * 20000                                           # a UTC midnight
    vals = {day + 0: 10, day + 60: 20, day + 120: 60,             # bucket 00:00-00:05: avg 30, max 60, n 3
            day + 300: 40}                                        # bucket 00:05-00:10: avg 40, max 40, n 1
    for t, v in vals.items():
        mon.store_samples(bare, "c1", {"h1": [("cpu", "", v, "ssh")]}, t)
    mon.rollup(bare, now=day + 400, since=day)
    five = {r["t"]: (r["avg"], r["max"], r["n"]) for r in bare.execute("SELECT * FROM metric_rollups WHERE step=300")}
    assert five == {day: (30.0, 60.0, 3), day + 300: (40.0, 40.0, 1)}
    hour = bare.execute("SELECT avg, max, n FROM metric_rollups WHERE step=3600").fetchone()
    assert tuple(hour) == (32.5, 60.0, 4)                         # (30*3 + 40*1) / 4: weighted, not (30+40)/2
    daily = bare.execute("SELECT t, avg, max, n FROM metric_rollups WHERE step=86400").fetchone()
    assert tuple(daily) == (day, 32.5, 60.0, 4)
    # a late sample in a bucket already rolled up is folded in on the next round
    mon.store_samples(bare, "c1", {"h1": [("cpu", "", 90, "ssh")]}, day + 310)
    mon.rollup(bare, now=day + 420)
    assert tuple(bare.execute("SELECT avg, max, n FROM metric_rollups WHERE step=300 AND t=?", (day + 300,)).fetchone()) \
        == (65.0, 90.0, 2)
    assert tuple(bare.execute("SELECT avg, max, n FROM metric_rollups WHERE step=86400").fetchone()) == (44.0, 90.0, 5)


def test_series_per_mount_and_gaps(bare):
    now = 86400 * 20000 + 3000
    mon.store_samples(bare, "c1", {"h1": [("disk", "/u01", 70, "ssh"), ("disk", "/", 30, "ssh")]}, now - 600)
    mon.store_samples(bare, "c1", {"h1": [("disk", "/u01", 72, "ssh")]}, now - 60)
    step, pts = mon.series(bare, "c1", "h1", "disk", "1h", "/u01", now=now)
    assert step == 60 and [p["avg"] for p in pts] == [70.0, 72.0]      # nothing in between: no zeros
    assert [p["avg"] for p in mon.series(bare, "c1", "h1", "disk", "1h", "/", now=now)[1]] == [30.0]


def test_retention(bare):
    now = 86400 * 20000
    mon.store_samples(bare, "c1", {"h1": [("cpu", "", 1, "ssh")]}, now - mon.RAW_KEEP - 10)
    mon.store_samples(bare, "c1", {"h1": [("cpu", "", 2, "ssh")]}, now - 10)
    for step, keep in mon.ROLLUP_KEEP.items():
        for t in (now - keep - step, now - step):
            bare.execute("INSERT INTO metric_rollups VALUES ('c1','h1','cpu','',?,?,1,1,1)", (step, t))
    mon.cleanup(bare, now)
    assert [r[0] for r in bare.execute("SELECT value FROM metric_samples")] == [2.0]
    assert bare.execute("SELECT COUNT(*) FROM metric_rollups").fetchone()[0] == 3


def test_oci_wins_for_cpu_and_mem_but_not_disk():
    m = mon.merge_sources({"h1": [("cpu", "", 10, ), ("mem", "", 20), ("disk", "/u01", 70)]},
                          {"h1": [("cpu", "", 11), ("disk", "/u01", 99)]})
    assert sorted(m["h1"]) == [("cpu", "", 11, "oci"), ("disk", "/u01", 70, "ssh"), ("mem", "", 20, "ssh")]


def test_fifty_hosts_poll_and_rollup(env, tmp_path):
    """Load: one client with 50 servers. A metrics round through a real connector loop, then six hours of samples
    rolled up, each well inside the minute the loop has."""
    admin = env["admin"]
    cid = admin.post(env["url"] + "/api/clients", json={"name": "Load Test University"}).json()["id"]
    rows = ["environment,tier,host,ip,role,os_user,domain,env_script"] + \
        [f"ENV{i // 10},DEV,load{i:02d},10.50.0.{i + 1},app,psadm1,DOM{i},/u01/pt/psconfig.sh" for i in range(50)]
    assert admin.put(env["url"] + f"/api/clients/{cid}/inventory", json={"csv": "\n".join(rows)}).json()["servers"] == 50
    from pegasus_connector import agent as ag
    tok = admin.post(env["url"] + f"/api/clients/{cid}/tokens").json()["token"]
    path = tmp_path / "config.json"
    ag.register(env["url"], tok, str(path), "opc", "/k", name="load")
    agent = ag.Agent(path, runner=FakeServers())
    agent.log = lambda *_: None
    started = time.time()
    with ctx():
        jid = cp.queue_metrics(cid)
    assert agent.poll_once(wait=1)
    j = wait_job(env, jid)
    poll_seconds = time.time() - started
    assert j["status"] == "succeeded" and len(j["steps"]) == 50
    hosts = admin.get(env["url"] + f"/api/clients/{cid}/usage").json()["hosts"]
    assert len(hosts) == 50 and all(h["cpu"] is not None for h in hosts)
    # six hours of one-minute rounds for 50 hosts (cpu, mem, load, 2 disks, 4 io values each)
    now = time.time()
    c = cp.connect()
    vals = [("cpu", "", 40.0, "ssh"), ("mem", "", 60.0, "ssh"), ("load", "", 1.0, "ssh"), ("disk", "/u01", 70.0, "ssh"),
            ("disk", "/", 40.0, "ssh"), ("io_read_bps", "", 1.0, "ssh"), ("io_write_bps", "", 1.0, "ssh"),
            ("io_read_iops", "", 1.0, "ssh"), ("io_write_iops", "", 1.0, "ssh")]
    c.execute("BEGIN")
    for k in range(360):
        mon.store_samples(c, cid, {f"load{i:02d}": vals for i in range(50)}, now - 6 * 3600 + k * 60)
    c.execute("COMMIT")
    t0 = time.time()
    mon.rollup(c, now, since=now - 6 * 3600)
    catch_up = time.time() - t0
    t0 = time.time()
    mon.rollup(c, now + 60)
    one_minute = time.time() - t0
    t0 = time.time()
    r = admin.get(env["url"] + f"/api/clients/{cid}/metrics?host=load07&metric=cpu&range=6h").json()
    query = time.time() - t0
    assert len(r["points"]) >= 70
    c.execute("DELETE FROM metric_samples WHERE client_id=?", (cid,))
    c.execute("DELETE FROM metric_rollups WHERE client_id=?", (cid,))
    c.execute("DELETE FROM metric_latest WHERE client_id=?", (cid,))
    c.close()
    print(f"50 hosts: poll {poll_seconds:.2f}s, 6h catch-up rollup {catch_up:.2f}s, "
          f"one-minute rollup {one_minute:.2f}s, 6h chart query {query:.3f}s")
    assert poll_seconds < 20 and catch_up < 20 and one_minute < 5 and query < 2
