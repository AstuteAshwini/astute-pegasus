"""Monitoring, phase 2: alarm rules, open / escalate / clear with dedupe, acknowledging, and email on open."""
import sqlite3
import time

import pytest

from conftest import drain, person, wait_job
from pegasus_cloud import app as cp, mailer, monitoring as mon
from test_mail import FakeSMTP

DAY = 86400 * 20000
DISK = {"metric": "disk", "warn": 85, "crit": 95, "for_minutes": 0}
CPU = {"metric": "cpu", "warn": 85, "crit": None, "for_minutes": 10}


@pytest.fixture
def bare():
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(mon.SCHEMA)
    return c


def sample(c, t, metric, value, mount="", host="h1", rules=(DISK, CPU)):
    vals = {host: [(metric, mount, value, "ssh")]}
    mon.store_samples(c, "c1", vals, t)
    return mon.evaluate(c, "c1", vals, {host: "HRPRD"}, list(rules), t)


def alarms(c):
    return [dict(r) for r in c.execute("SELECT * FROM alarms ORDER BY id")]


def test_disk_opens_escalates_and_clears_with_one_alarm(bare):
    assert sample(bare, DAY, "disk", 80, "/u01") == []
    ev = sample(bare, DAY + 60, "disk", 86.4, "/u01")
    assert [e for e, _ in ev] == ["opened"]
    a = alarms(bare)[0]
    assert (a["severity"], a["threshold"], a["title"], a["state"], a["env"]) == ("warning", 85, "Disk /u01 at 86%",
                                                                                  "open", "HRPRD")
    assert sample(bare, DAY + 120, "disk", 87, "/u01") == []                 # still high: same alarm, no new email
    assert [e for e, _ in sample(bare, DAY + 180, "disk", 96.1, "/u01")] == ["escalated"]
    assert len(alarms(bare)) == 1 and alarms(bare)[0]["severity"] == "critical" and alarms(bare)[0]["threshold"] == 95
    sample(bare, DAY + 240, "disk", 90, "/u01")                               # back under critical: warning again
    assert alarms(bare)[0]["severity"] == "warning"
    sample(bare, DAY + 300, "disk", 84.5, "/u01")                             # within the clearing margin: stays open
    assert alarms(bare)[0]["state"] == "open"
    sample(bare, DAY + 360, "disk", 80, "/u01")
    a = alarms(bare)[0]
    assert a["state"] == "cleared" and a["cleared_at"] == DAY + 360 and a["first_seen"] == DAY + 60
    assert [e for e, _ in sample(bare, DAY + 420, "disk", 97, "/u01")] == ["opened"]    # a new episode, a new alarm
    assert len(alarms(bare)) == 2


def test_each_mount_and_host_has_its_own_alarm(bare):
    sample(bare, DAY, "disk", 90, "/u01")
    sample(bare, DAY, "disk", 90, "/")
    sample(bare, DAY, "disk", 90, "/u01", host="h2")
    assert len(alarms(bare)) == 3


def test_cpu_must_stay_high_for_the_whole_window(bare):
    for k in range(6):                                                         # five minutes high: not yet
        assert sample(bare, DAY + k * 60, "cpu", 95) == []
    sample(bare, DAY + 360, "cpu", 50)                                         # one dip starts the window again
    for k in range(7, 17):
        assert sample(bare, DAY + k * 60, "cpu", 92) == []
    ev = sample(bare, DAY + 17 * 60, "cpu", 92)                               # ten minutes since the dip
    assert [e for e, _ in ev] == ["opened"]
    assert alarms(bare)[0]["title"] == "CPU at 92%" and alarms(bare)[0]["severity"] == "warning"
    sample(bare, DAY + 18 * 60, "cpu", 40)
    assert alarms(bare)[0]["state"] == "cleared"


def test_a_host_that_just_started_reporting_isnt_alarmed_on_a_window(bare):
    assert sample(bare, DAY, "cpu", 99) == []


def test_removed_rule_clears_its_alarms(bare):
    sample(bare, DAY, "disk", 99, "/u01")
    sample(bare, DAY + 60, "disk", 99, "/u01", rules=[dict(DISK, warn=None, crit=None), CPU])
    assert alarms(bare)[0]["state"] == "cleared"


def test_rules_validation():
    good = {"rules": [dict(r) for r in mon.DEFAULT_RULES], "sla": dict(mon.DEFAULT_SLA)}
    assert mon.clean_rules(good) == good
    bad = [
        {"rules": good["rules"][:2], "sla": good["sla"]},                                    # disk missing
        {"rules": good["rules"] + [good["rules"][0]], "sla": good["sla"]},                    # cpu twice
        {"rules": [dict(good["rules"][0], warn=120)] + good["rules"][1:], "sla": good["sla"]},
        {"rules": [dict(good["rules"][0], crit=80)] + good["rules"][1:], "sla": good["sla"]},  # crit below warn
        {"rules": [dict(good["rules"][0], for_minutes=-1)] + good["rules"][1:], "sla": good["sla"]},
        {"rules": [dict(good["rules"][0], metric="swap")] + good["rules"][1:], "sla": good["sla"]},
        {"rules": good["rules"], "sla": {"prod": 101, "nonprod": 99}},
        {"rules": good["rules"]},
        None,
    ]
    for b in bad:
        with pytest.raises(ValueError):
            mon.clean_rules(b)


# ---------------------------------------------------------------- through the API
def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


@pytest.fixture
def clean(env):
    env["agent"].heartbeat()
    c = cp.connect()
    for t in ("metric_samples", "metric_rollups", "metric_latest", "alarms", "alarm_rules"):
        c.execute(f"DELETE FROM {t}")
    c.close()
    yield
    env["fake"].metrics.clear()
    c = cp.connect()
    c.execute("DELETE FROM alarms")
    c.execute("DELETE FROM alarm_rules")
    c.execute("DELETE FROM jobs WHERE kind='metrics' AND status IN ('queued','running')")
    c.close()


def metrics_round(env):
    for h in ("hrdevweb01", "hrdevapp01", "hrprdapp01"):          # quiet unless a test says otherwise
        env["fake"].metrics.setdefault(h, {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 60, "/": 40}})
    env["agent"].heartbeat()
    with cp.app.app_context():
        jid = cp.queue_metrics(env["cid"])
    assert jid
    drain(env)
    return wait_job(env, jid)


def test_full_disk_raises_an_alarm_that_operators_acknowledge(env, clean):
    env["fake"].metrics["hrprdapp01"] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 96.1, "/": 40}}
    metrics_round(env)
    open_ = env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]
    assert len(open_) == 1
    a = open_[0]
    assert {k: a[k] for k in ("severity", "title", "env", "host", "metric", "value", "threshold", "source", "state",
                              "cleared_at", "acked_by", "acked_at")} == {
        "severity": "critical", "title": "Disk /u01 at 96%", "env": "HRPRD", "host": "hrprdapp01", "metric": "disk",
        "value": 96.1, "threshold": 95, "source": "pegasus", "state": "open", "cleared_at": None, "acked_by": None,
        "acked_at": None}
    assert a["first_seen"].endswith("Z")
    hosts = {h["host"]: h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]}
    assert hosts["hrprdapp01"]["alarms_open"] == 1 and hosts["hrdevapp01"]["alarms_open"] == 0
    metrics_round(env)                                                     # still full: still one alarm
    assert len(env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]) == 1

    viewer = person(env, "viewer")
    assert viewer.get(u(env, "/api/clients/{cid}/alarms")).ok
    assert viewer.post(u(env, "/api/clients/{cid}/alarms/" + str(a["id"]) + "/ack")).status_code == 403
    op = person(env, "operator")
    assert op.post(u(env, "/api/clients/{cid}/alarms/" + str(a["id"]) + "/ack")).json() == {"ok": True}
    a = env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"][0]
    assert a["acked_by"] == "Test operator" and a["acked_at"]
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "alarm_acknowledged" and e["detail"]["alarm"] == a["id"] for e in ev)
    assert env["admin"].post(u(env, "/api/clients/{cid}/alarms/999999/ack")).status_code == 404

    env["fake"].metrics["hrprdapp01"]["disk"] = {"/u01": 60, "/": 40}
    metrics_round(env)
    assert env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"] == []
    every = env["admin"].get(u(env, "/api/clients/{cid}/alarms?state=all")).json()["alarms"]
    assert every[0]["state"] == "cleared" and every[0]["cleared_at"]
    assert env["admin"].get(u(env, "/api/clients/{cid}/alarms?state=bogus")).status_code == 400


def test_rules_and_sla_settings(env, clean):
    r = env["admin"].get(u(env, "/api/clients/{cid}/alarm-rules")).json()
    assert {k: r[k] for k in ("rules", "sla", "overrides")} == {"rules": mon.DEFAULT_RULES, "sla": mon.DEFAULT_SLA,
                                                               "overrides": []}
    assert r["tickets"] == {"enabled": False, "severities": ["critical"], "system": "jira"}
    assert r["ticketing"] == {"system": "jira", "connected": False, "project": None}
    new = {"rules": [dict(x) for x in mon.DEFAULT_RULES], "sla": {"prod": 99.95, "nonprod": 98.5}}
    new["rules"][2]["warn"] = 80
    viewer = person(env, "viewer")
    assert viewer.get(u(env, "/api/clients/{cid}/alarm-rules")).ok
    assert viewer.put(u(env, "/api/clients/{cid}/alarm-rules"), json=new).status_code == 403
    op = person(env, "operator")
    pick = lambda j: {k: j[k] for k in ("rules", "sla")}                  # noqa: E731
    assert pick(op.put(u(env, "/api/clients/{cid}/alarm-rules"), json=new).json()) == new
    assert pick(env["admin"].get(u(env, "/api/clients/{cid}/alarm-rules")).json()) == new
    bad = dict(new, rules=new["rules"][:1])
    r = op.put(u(env, "/api/clients/{cid}/alarm-rules"), json=bad)
    assert r.status_code == 400 and "Missing a rule" in r.json()["error"]
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "alarm_rules_changed" and e["detail"]["after"]["sla"]["prod"] == 99.95 for e in ev)
    # the new threshold applies to the next round
    for h in ("hrdevweb01", "hrprdapp01"):
        env["fake"].metrics[h] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 75, "/": 40}}
    env["fake"].metrics["hrdevapp01"] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 82, "/": 40}}
    metrics_round(env)
    a = env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]
    assert [(x["host"], x["threshold"]) for x in a] == [("hrdevapp01", 80)]


def test_email_when_an_alarm_opens(env, clean, monkeypatch):
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent.clear()
    FakeSMTP.fail = None
    env["admin"].put(env["url"] + "/api/mail", json={"enabled": True, "host": "smtp.example.com", "port": 587,
                                                    "user": "", "from_email": "pegasus@beastute.com"})
    try:
        env["fake"].metrics["hrprdapp01"] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 88, "/": 40}}
        metrics_round(env)
        for _ in range(40):
            if FakeSMTP.sent:
                break
            time.sleep(0.05)
        assert FakeSMTP.sent, "no alarm email"
        n = len(FakeSMTP.sent)
        msg = FakeSMTP.sent[-1]
        assert msg["Subject"].startswith("[Pegasus] Warning: 1 alarm for MiraCosta College")
        assert "Disk /u01 at 88% on hrprdapp01 (HRPRD)" in msg.get_body(("plain",)).get_content()
        metrics_round(env)                                                    # same alarm: no second email
        time.sleep(0.3)
        assert len(FakeSMTP.sent) == n
    finally:
        env["admin"].put(env["url"] + "/api/mail", json={"enabled": False})
