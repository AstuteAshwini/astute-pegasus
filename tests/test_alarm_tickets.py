"""Alarm levels per environment, and Jira / ServiceNow tickets for alarms (contract P2)."""
import pytest

from conftest import person
from pegasus_cloud import app as cp, jira as jiramod, monitoring as mon
from test_monitoring_alarms import metrics_round, u

RULES = [dict(r) for r in mon.DEFAULT_RULES]
SLA = dict(mon.DEFAULT_SLA)


class FakeTickets:
    """Stands in for jira.Jira: alarm tickets and comments in lists; `fail` makes the next calls raise."""
    created, comments, fail = [], [], None

    def __init__(self, cfg, token):
        assert token == "jira-secret-token"
        self.cfg = cfg

    def browse(self, key):
        return f"https://example.atlassian.net/browse/{key}"

    def create_alarm(self, summary, description, severity):
        if FakeTickets.fail:
            raise jiramod.JiraError(FakeTickets.fail)
        FakeTickets.created.append({"summary": summary, "description": description, "severity": severity})
        return f"OPS-{len(FakeTickets.created)}"

    def alarm_comment(self, key, text):
        if FakeTickets.fail:
            raise jiramod.JiraError(FakeTickets.fail)
        FakeTickets.comments.append((key, text))


@pytest.fixture
def tickets(env, monkeypatch):
    monkeypatch.setattr(jiramod, "Jira", FakeTickets)
    monkeypatch.setattr(cp, "ALARM_TICKETS_BACKGROUND", False)
    FakeTickets.created, FakeTickets.comments, FakeTickets.fail = [], [], None
    c = cp.connect()
    for t in ("metric_samples", "metric_rollups", "metric_latest", "alarms", "alarm_rules"):
        c.execute(f"DELETE FROM {t}")
    c.close()
    yield FakeTickets
    env["fake"].metrics.clear()
    c = cp.connect()
    c.execute("DELETE FROM alarms")
    c.execute("DELETE FROM alarm_rules")
    c.execute("DELETE FROM settings WHERE key IN ('jira', 'jira_token')")
    c.execute("DELETE FROM jobs WHERE kind='metrics' AND status IN ('queued','running')")
    c.close()


def connect_jira(env):
    r = env["admin"].put(u(env, "/api/clients/{cid}/jira"), json={
        "enabled": False, "url": "https://example.atlassian.net", "user": "bot@beastute.com", "project": "OPS",
        "token": "jira-secret-token"})
    assert r.ok, r.text


def put_rules(s, env, **extra):
    return s.put(u(env, "/api/clients/{cid}/alarm-rules"), json=dict({"rules": RULES, "sla": SLA}, **extra))


def disk(env, host, pct):
    env["fake"].metrics[host] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": pct, "/": 40}}


def open_alarms(env):
    return env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]


# ---------------------------------------------------------------- overrides
def test_override_beats_the_client_default(env, tickets):
    over = [{"env": "hrprd", "metric": "disk", "warn": 70, "crit": 80, "for_minutes": 0}]
    r = put_rules(env["admin"], env, overrides=over)
    assert r.ok, r.text
    assert r.json()["overrides"] == [{"env": "HRPRD", "metric": "disk", "warn": 70, "crit": 80, "for_minutes": 0}]
    disk(env, "hrprdapp01", 82)              # above HRPRD's critical 80
    disk(env, "hrdevapp01", 82)              # under the default warning 85: nothing in HRDEV
    metrics_round(env)
    a = open_alarms(env)
    assert [(x["host"], x["severity"], x["threshold"]) for x in a] == [("hrprdapp01", "critical", 80)]
    assert a[0]["ticket"] is None and a[0]["ticket_error"] is None
    # PUT without overrides keeps them (an older screen that only knows rules and sla)
    assert put_rules(env["admin"], env).json()["overrides"][0]["env"] == "HRPRD"
    # removing the override: HRPRD is back on the defaults and the alarm clears (82 < 85 - margin)
    assert put_rules(env["admin"], env, overrides=[]).json()["overrides"] == []
    metrics_round(env)
    assert open_alarms(env) == []


def test_unit_overrides_in_evaluation():
    import sqlite3
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(mon.SCHEMA)
    vals = {"a": [("cpu", "", 82.0, "ssh")], "b": [("cpu", "", 82.0, "ssh")]}
    rules = [{"metric": "cpu", "warn": 85, "crit": None, "for_minutes": 0}]
    over = [{"env": "PRD", "metric": "cpu", "warn": 80, "crit": 95, "for_minutes": 0}]
    mon.store_samples(c, "c1", vals, 1000)
    ev = mon.evaluate(c, "c1", vals, {"a": "PRD", "b": "DEV"}, rules, 1000, over)
    hosts = [c.execute("SELECT host FROM alarms WHERE id=?", (aid,)).fetchone()[0] for _, aid in ev]
    assert hosts == ["a"]


@pytest.mark.parametrize("bad,expect", [
    ({"env": "NOPE", "metric": "cpu", "warn": 80, "crit": None, "for_minutes": 5}, "no environment called NOPE"),
    ({"env": "HRPRD", "metric": "swap", "warn": 80, "crit": None, "for_minutes": 5}, "cpu, mem or disk"),
    ({"env": "HRPRD", "metric": "cpu", "warn": 0, "crit": None, "for_minutes": 5}, "between 1 and 100"),
    ({"env": "HRPRD", "metric": "cpu", "warn": 80, "crit": 101, "for_minutes": 5}, "between 1 and 100"),
    ({"env": "HRPRD", "metric": "cpu", "warn": 90, "crit": 90, "for_minutes": 5}, "must be above the warning"),
    ({"env": "HRPRD", "metric": "cpu", "warn": 80, "crit": None, "for_minutes": 121}, "from 0 to 120"),
    ({"env": "HRPRD", "metric": "cpu", "warn": "80", "crit": None, "for_minutes": 5}, "between 1 and 100"),
])
def test_override_validation(env, tickets, bad, expect):
    r = put_rules(env["admin"], env, overrides=[bad])
    assert r.status_code == 400 and expect in r.json()["error"], r.text
    twice = [dict(bad, env="HRPRD", metric="cpu", warn=80, crit=None, for_minutes=5)] * 2
    r = put_rules(env["admin"], env, overrides=twice)
    assert r.status_code == 400 and "overridden twice" in r.json()["error"]


# ---------------------------------------------------------------- ticket settings
def test_tickets_need_a_connected_system(env, tickets):
    r = put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["critical"], "system": "jira"})
    assert r.status_code == 400 and r.json()["error"] == "Connect Jira or ServiceNow first"
    for bad in ({"enabled": True, "severities": ["fatal"], "system": "jira"},
                {"enabled": True, "severities": ["critical"], "system": "bugzilla"},
                {"enabled": "yes", "severities": ["critical"], "system": "jira"}):
        assert put_rules(env["admin"], env, tickets=bad).status_code == 400
    connect_jira(env)
    g = env["admin"].get(u(env, "/api/clients/{cid}/alarm-rules")).json()
    assert g["ticketing"] == {"system": "jira", "connected": True, "project": "OPS"}
    r = put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["critical", "warning"], "system": "jira"})
    assert r.ok, r.text
    assert r.json()["tickets"] == {"enabled": True, "severities": ["warning", "critical"], "system": "jira"}
    assert put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["critical"],
                                                  "system": "servicenow"}).status_code == 400
    viewer = person(env, "viewer")
    assert viewer.get(u(env, "/api/clients/{cid}/alarm-rules")).json()["tickets"]["enabled"] is True
    assert put_rules(viewer, env, tickets={"enabled": False}).status_code == 403


# ---------------------------------------------------------------- the tickets themselves
def test_ticket_raised_once_then_commented_on_escalation_and_clearing(env, tickets):
    connect_jira(env)
    assert put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["warning", "critical"],
                                                  "system": "jira"}).ok
    disk(env, "hrprdapp01", 88)
    metrics_round(env)
    a = open_alarms(env)[0]
    assert a["ticket"] == {"key": "OPS-1", "url": "https://example.atlassian.net/browse/OPS-1"}
    t = tickets.created[0]
    assert t["summary"] == "[Pegasus] Disk /u01 at 88% on hrprdapp01 (HRPRD)" and t["severity"] == "warning"
    for line in ("Metric: Disk /u01", "Value: 88", "Threshold: 85% (warning)", "First seen: ",
                 "/next/#/monitoring?host=hrprdapp01", "MiraCosta College"):
        assert line in t["description"], line
    metrics_round(env)                                                       # still high: nothing new
    assert len(tickets.created) == 1 and tickets.comments == []
    disk(env, "hrprdapp01", 96)
    metrics_round(env)                                                       # warning -> critical: a comment
    assert len(tickets.created) == 1
    assert tickets.comments[-1][0] == "OPS-1" and tickets.comments[-1][1].startswith("Escalated to critical.")
    disk(env, "hrprdapp01", 90)
    metrics_round(env)                                                       # back to warning: no noise
    disk(env, "hrprdapp01", 96)
    metrics_round(env)                                                       # critical again: told once already
    assert len(tickets.comments) == 1
    disk(env, "hrprdapp01", 50)
    metrics_round(env)                                                       # cleared: a closing comment
    assert len(tickets.created) == 1 and tickets.comments[-1][1].startswith("Cleared.")
    metrics_round(env)
    assert len(tickets.comments) == 2
    every = env["admin"].get(u(env, "/api/clients/{cid}/alarms?state=all")).json()["alarms"]
    assert every[0]["ticket"]["key"] == "OPS-1" and every[0]["state"] == "cleared"
    ev = [e["event"] for e in env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]]
    assert "alarm_ticket_created" in ev and "alarm_ticket_updated" in ev


def test_only_configured_severities_raise_tickets(env, tickets):
    connect_jira(env)
    assert put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["critical"], "system": "jira"}).ok
    disk(env, "hrprdapp01", 88)
    metrics_round(env)
    assert tickets.created == [] and open_alarms(env)[0]["ticket"] is None
    disk(env, "hrprdapp01", 97)                                             # reaches critical: now a ticket
    metrics_round(env)
    assert len(tickets.created) == 1 and tickets.created[0]["severity"] == "critical"
    assert tickets.comments == []                                           # raised at critical: no escalation note


def test_failures_are_kept_and_retried_without_blocking_alarms(env, tickets):
    connect_jira(env)
    assert put_rules(env["admin"], env, tickets={"enabled": True, "severities": ["critical"], "system": "jira"}).ok
    tickets.fail = "Jira returned 400: issuetype is required"
    disk(env, "hrprdapp01", 97)
    metrics_round(env)
    a = open_alarms(env)[0]                                                  # the alarm is there all the same
    assert a["severity"] == "critical" and a["ticket"] is None
    assert a["ticket_error"] == "Couldn't raise the Jira ticket: Jira returned 400: issuetype is required"
    row = cp.connect().execute("SELECT ticket_tries, ticket_next FROM alarms WHERE id=?", (a["id"],)).fetchone()
    assert row["ticket_tries"] == 1 and row["ticket_next"] > 0
    metrics_round(env)                                                       # within the backoff: not tried again
    assert cp.connect().execute("SELECT ticket_tries FROM alarms").fetchone()[0] == 1
    tickets.fail = None
    cp.connect().execute("UPDATE alarms SET ticket_next=0")                  # the wait is over
    with cp.app.app_context():
        cp.monitor_tick(force=True)                                          # the next loop retries
    a = open_alarms(env)[0]
    assert a["ticket"]["key"] == "OPS-1" and a["ticket_error"] is None and len(tickets.created) == 1
    assert mon.ticket_backoff(1) < mon.ticket_backoff(2) < mon.ticket_backoff(3) <= 3600
    assert mon.ticket_backoff(20) <= 3600
    ev = [e["event"] for e in env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]]
    assert ev.count("alarm_ticket_failed") == 1


def test_manual_ticket_and_roles(env, tickets):
    disk(env, "hrprdapp01", 88)                                              # tickets are off: no automatic ticket
    metrics_round(env)
    a = open_alarms(env)[0]
    path = u(env, "/api/clients/{cid}/alarms/" + str(a["id"]) + "/ticket")
    r = env["admin"].post(path)
    assert r.status_code == 400 and r.json()["error"] == "Connect Jira or ServiceNow first"
    connect_jira(env)
    viewer = person(env, "viewer")
    assert viewer.post(path).status_code == 403
    op = person(env, "operator")
    tickets.fail = "Couldn't reach Jira"
    r = op.post(path)
    assert r.status_code == 502 and "Couldn't reach Jira" in r.json()["error"]
    tickets.fail = None
    r = op.post(path)
    assert r.ok and r.json() == {"ticket": {"key": "OPS-1", "url": "https://example.atlassian.net/browse/OPS-1"}}
    assert open_alarms(env)[0]["ticket"]["key"] == "OPS-1" and open_alarms(env)[0]["ticket_error"] is None
    r = op.post(path)
    assert r.status_code == 409 and r.json()["ticket"]["key"] == "OPS-1"
    assert env["admin"].post(u(env, "/api/clients/{cid}/alarms/999999/ticket")).status_code == 404
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "alarm_ticket_created" and e["actor"] == "Test operator" for e in ev)
    # clearing comments on a manual ticket too
    disk(env, "hrprdapp01", 50)
    metrics_round(env)
    assert tickets.comments and tickets.comments[-1][1].startswith("Cleared.")


# ---------------------------------------------------------------- the real clients' alarm calls (HTTP faked)
class Recorder:
    def __init__(self, answers):
        self.calls, self.answers, self.headers, self.auth = [], list(answers), {}, None

    def request(self, method, url, json=None, params=None, timeout=None):
        import json as j
        self.calls.append((method, url, json, params))
        code, body = self.answers.pop(0)

        class R:
            status_code, content, text, reason = code, b"x", j.dumps(body), "x"

            def json(self):
                return body
        return R()


def test_jira_alarm_issue_and_comment():
    cfg = jiramod.config({"url": "https://x.atlassian.net", "project": "OPS", "user": "bot@x.com"})
    j = jiramod.Jira(cfg, "tok")
    j.s = Recorder([(201, {"key": "OPS-7"}), (201, {})])
    assert j.create_alarm("[Pegasus] CPU at 97% on h (PRD)", "text", "critical") == "OPS-7"
    method, url, body, _ = j.s.calls[0]
    assert (method, url) == ("POST", "https://x.atlassian.net/rest/api/2/issue")
    assert body["fields"]["issuetype"] == {"name": "Task"} and body["fields"]["project"] == {"key": "OPS"}
    assert "pegasus-alarm" in body["fields"]["labels"]
    j.alarm_comment("OPS-7", "Cleared.")
    assert j.s.calls[1][1].endswith("/issue/OPS-7/comment")


def test_servicenow_alarm_incident_and_work_note():
    from pegasus_cloud import servicenow as snmod
    s = snmod.ServiceNow(snmod.config({"url": "https://x.service-now.com", "user": "svc"}), "pw")
    s.s = Recorder([(201, {"result": {"number": "INC0010001", "sys_id": "abc"}}), (200, {"result": {}})])
    assert s.create_alarm("[Pegasus] Disk / at 99%", "text", "critical") == "INC0010001"
    method, url, body, _ = s.s.calls[0]
    assert url.endswith("/api/now/table/incident") and body["impact"] == "2" and body["urgency"] == "2"
    s.alarm_comment("INC0010001", "Escalated to critical.")
    assert s.s.calls[1][0] == "PATCH" and s.s.calls[1][1].endswith("/table/incident/abc")
    assert s.s.calls[1][2] == {"work_notes": "Escalated to critical."}
    assert "incident.do" in s.incident_url("INC0010001")
