"""Monitoring, phase 4: uptime against SLA from domain status history, and reading whitelisted PeopleSoft logs."""
import sqlite3
import time

import pytest

from conftest import drain, person, wait_job
from pegasus_cloud import app as cp, monitoring as mon
from pegasus_connector import __version__, monitoring as cmon, operations, patching, policy

DAY = 86400 * 20000            # a UTC midnight
APP = ("10.0.9.21", "app", "APPDOM")
WEB = ("10.0.9.22", "web", "peoplesoft")


@pytest.fixture
def bare():
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(mon.SCHEMA)
    return c


def rec(c, key, state, at, deliberate=False):
    return mon.record_history(c, "c1", "HRPRD", *key, state, at, deliberate=deliberate)


def test_unplanned_outage_counts_and_planned_does_not(bare):
    rec(bare, APP, "running", DAY)
    rec(bare, WEB, "running", DAY)
    assert not rec(bare, APP, "running", DAY + 600)                    # no change: nothing stored
    rec(bare, APP, "stopped", DAY + 3 * 3600)                           # found down by a status check
    rec(bare, APP, "running", DAY + 3 * 3600 + 1200)
    rec(bare, WEB, "stopped", DAY + 5 * 3600, deliberate=True)          # stopped by Pegasus (schedule, patching)
    rec(bare, WEB, "unreachable", DAY + 5 * 3600 + 300)                 # rebooting during the window: still planned
    rec(bare, WEB, "running", DAY + 6 * 3600)
    u = mon.uptime(bare, "c1", "HRPRD", [APP, WEB], DAY, DAY + 86400, {"10.0.9.21": "hrprdapp01"})
    assert u["incidents"] == [{"start": mon.isoz(DAY + 3 * 3600), "end": mon.isoz(DAY + 3 * 3600 + 1200),
                               "minutes": 20, "reason": "Domain down: APPDOM"}]
    assert u["days"] == [{"date": mon.day_of(DAY), "uptime_pct": round(100 * (1 - 1200 / 86400), 2),
                          "observed": 86400, "down": 1200}]
    assert u["uptime_pct"] == 98.61


def test_a_failed_start_after_a_planned_stop_is_unplanned(bare):
    rec(bare, APP, "stopped", DAY, deliberate=True)
    rec(bare, APP, "stopped", DAY + 3600)                               # e.g. the start failed (see history_from)
    u = mon.uptime(bare, "c1", "HRPRD", [APP], DAY, DAY + 7200)
    assert u["incidents"] == [] and u["uptime_pct"] == 100.0             # still the same planned row: no change
    mon.record_history(bare, "c1", "HRPRD", *APP, "running", DAY + 7200)
    mon.record_history(bare, "c1", "HRPRD", *APP, "stopped", DAY + 7300)
    u = mon.uptime(bare, "c1", "HRPRD", [APP], DAY, DAY + 7900)
    assert [i["minutes"] for i in u["incidents"]] == [10] and u["incidents"][0]["end"] is None   # ongoing


def test_unreachable_server_and_days_before_history(bare):
    rec(bare, APP, "running", DAY + 86400 + 43200)                      # first seen at noon on day 2
    rec(bare, APP, "unreachable", DAY + 2 * 86400)
    rec(bare, APP, "running", DAY + 2 * 86400 + 3600)
    u = mon.uptime(bare, "c1", "HRPRD", [APP], DAY, DAY + 3 * 86400, {"10.0.9.21": "hrprdapp01"})
    assert [d["date"] for d in u["days"]] == [mon.day_of(DAY + 86400), mon.day_of(DAY + 2 * 86400)]   # day 1 left out
    assert u["days"][0]["uptime_pct"] == 100.0 and u["days"][1]["uptime_pct"] == round(100 * (1 - 3600 / 86400), 2)
    assert u["incidents"][0]["reason"] == "Server unreachable: hrprdapp01"
    assert u["uptime_pct"] == round(100 * (1 - 3600 / (1.5 * 86400)), 2)
    assert mon.uptime(bare, "c1", "HRPRD", [WEB], DAY, DAY + 86400)["uptime_pct"] is None     # nothing observed
    rec(bare, WEB, "stopped", DAY + 1000)                               # a domain no longer in the inventory
    assert mon.uptime(bare, "c1", "HRPRD", [APP], DAY, DAY + 3 * 86400, {"10.0.9.21": "hrprdapp01"})["incidents"] \
        == u["incidents"]


def test_history_retention_keeps_each_domains_last_state(bare):
    now = DAY + 500 * 86400
    rec(bare, APP, "stopped", DAY)
    rec(bare, APP, "running", DAY + 10)
    rec(bare, WEB, "running", DAY)
    mon.cleanup(bare, now)
    assert sorted((r["domain"], r["state"]) for r in bare.execute("SELECT * FROM domain_history")) == \
        [("APPDOM", "running"), ("peoplesoft", "running")]


# ---------------------------------------------------------------- through the API
def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


def status_check(env):
    env["agent"].heartbeat()
    env["admin"].get(u(env, "/api/clients/{cid}/states?now=1"))
    drain(env)


def test_uptime_endpoint_from_real_status_checks(env):
    env["fake"].state["HRPRD"] = True                  # an earlier test may have left it stopped (planned)
    status_check(env)
    env["fake"].state["HRPRD"] = False
    try:
        status_check(env)
        r = env["admin"].get(u(env, "/api/clients/{cid}/uptime?days=30")).json()
        prd = [e for e in r["envs"] if e["env"] == "HRPRD"][0]
        assert prd["tier"] == "prod" and prd["sla"] == 99.9
        assert prd["incidents"][-1]["reason"] == "Domain down: HRPRD" and prd["incidents"][-1]["end"] is None
        assert prd["days"][-1]["date"] == mon.day_of(time.time()) and prd["uptime_pct"] <= 100
        dev = [e for e in r["envs"] if e["env"] == "HRDEV"][0]
        assert dev["tier"] == "nonprod" and dev["sla"] == 99.0
    finally:
        env["fake"].state["HRPRD"] = True
    status_check(env)
    prd = [e for e in env["admin"].get(u(env, "/api/clients/{cid}/uptime?days=7")).json()["envs"]
           if e["env"] == "HRPRD"][0]
    assert prd["incidents"][-1]["end"] is not None
    assert person(env, "viewer").get(u(env, "/api/clients/{cid}/uptime")).ok
    assert env["admin"].get(u(env, "/api/clients/{cid}/uptime?days=0")).status_code == 400
    assert env["admin"].get(u(env, "/api/clients/{cid}/uptime?days=500")).status_code == 400


def test_finished_days_are_kept_for_reports(env):
    c = cp.connect()
    then = mon.midnight(time.time()) - 3 * 86400
    c.execute("INSERT INTO domain_history (client_id, env, host_key, role, domain, state, planned, at) VALUES "
              "(?, 'HRDEV', '10.0.1.21', 'app', 'HRDEV', 'running', 0, ?)", (env["cid"], then - 1))
    env["admin"].get(u(env, "/api/clients/{cid}/uptime?days=5"))
    rows = c.execute("SELECT date FROM uptime_daily WHERE client_id=? AND env='HRDEV'", (env["cid"],)).fetchall()
    assert mon.day_of(then) in {r[0] for r in rows} and mon.day_of(time.time()) not in {r[0] for r in rows}
    c.close()


def test_backfill_replays_existing_jobs(env):
    c = cp.connect()
    n = c.execute("SELECT COUNT(*) FROM domain_history WHERE client_id=?", (env["cid"],)).fetchone()[0]
    c.execute("DELETE FROM domain_history WHERE client_id=?", (env["cid"],))
    c.execute("DELETE FROM settings WHERE client_id=? AND key='history_backfilled'", (env["cid"],))
    with cp.app.app_context():
        assert cp.backfill_history(env["cid"]) > 0
        assert cp.backfill_history(env["cid"]) == 0                     # once only
    assert c.execute("SELECT COUNT(*) FROM domain_history WHERE client_id=?", (env["cid"],)).fetchone()[0] >= 1
    assert n >= 1
    c.close()


# ---------------------------------------------------------------- logs
def test_logs_listed_and_read_by_everyone_signed_in(env):
    op, viewer = person(env, "operator"), person(env, "viewer")
    base = u(env, "/api/clients/{cid}/environments/HRDEV/logs")
    logs = op.get(base).json()["logs"]
    assert [x["id"] for x in logs] == ["appsrv", "tuxlog", "prcs", "web", "webout"]
    assert logs[0]["label"] == "Application server log" and logs[0]["host"] == "hrdevapp01"
    assert viewer.get(base).json()["logs"] == logs
    env["fake"].calls.clear()
    r = op.post(base, json={"log": "appsrv", "lines": 5000})
    assert r.ok and set(r.json()) == {"job_id"}
    jid = r.json()["job_id"]
    drain(env)
    j = wait_job(env, jid, op)
    assert j["status"] == "succeeded"
    assert "== /u01/cfg/appserv/HRDEV/LOGS/APPSRV_1201.LOG on hrdevapp01 (last 1000 lines" in j["text"]
    assert "line 1500" in j["text"] and "line 500\n" not in j["text"]      # capped at 1000 lines
    assert any("sudo -n -iu psadm2" in cmd for _, cmd in env["fake"].calls)
    assert "line 1500" in viewer.get(env["url"] + f"/api/jobs/{jid}").json()["text"]
    rv = viewer.post(base, json={"log": "prcs", "lines": 10})
    assert rv.ok
    drain(env)
    assert wait_job(env, rv.json()["job_id"], viewer)["status"] == "succeeded"
    assert all(x["kind"] != "logs" for x in env["admin"].get(u(env, "/api/clients/{cid}")).json()["jobs"])
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "log_read" and e["detail"]["job"] == jid and e["detail"]["lines"] == 1000 for e in ev)
    for bad in ("/etc/passwd", "../../appsrv", "appsrv;id", ""):
        assert op.post(base, json={"log": bad}).status_code == 400
    assert op.post(u(env, "/api/clients/{cid}/environments/HRPRD/logs"), json={"log": "web"}).status_code == 400
    assert op.post(u(env, "/api/clients/{cid}/environments/NOPE/logs"), json={"log": "appsrv"}).status_code == 404


def test_logs_need_a_new_enough_connector(env):
    c = cp.connect()
    c.execute("UPDATE connectors SET version='0.11.0' WHERE client_id=?", (env["cid"],))
    try:
        r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRDEV/logs"), json={"log": "prcs"})
        assert r.status_code == 409 and "0.12.0" in r.json()["error"]
    finally:
        c.execute("UPDATE connectors SET version=? WHERE client_id=?", (__version__, env["cid"]))
        c.close()


def test_connector_reads_only_whitelisted_logs():
    t = {"host": "h", "ip": "10.0.0.1", "role": "app", "domain": "HRDEV", "os_user": "psadm2"}
    c = patching.validate("logs.read", {"target": t, "log": "appsrv", "lines": 99999}, "opc")
    assert c["lines"] == cmon.MAX_LINES and c["sub"] == "appserv/HRDEV/LOGS" and c["pat"] == "APPSRV_*.LOG"
    script = cmon.log_script(c)
    assert "SUB=appserv/HRDEV/LOGS" in script and 'case "$R" in "$CFG"/*)' in script
    for step in ({"target": t, "log": "/etc/shadow"}, {"target": dict(t, role="web"), "log": "appsrv"},
                 {"target": dict(t, domain=".."), "log": "appsrv"}, {"target": dict(t, domain="a/../../b"), "log": "appsrv"},
                 {"target": dict(t, domain=""), "log": "appsrv"}, {"target": t, "log": "appsrv", "lines": "all"}):
        with pytest.raises(operations.OperationError):
            patching.validate("logs.read", step, "opc")
    assert "logs.read" in operations.READ_ONLY_OPERATIONS
    policy.check(dict(policy.DEFAULT, read_only=True), {"params": {"steps": [{"op": "logs.read", "target": t}]}})
