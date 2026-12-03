"""Monitoring, phase 3: OCI Monitoring metrics and alarms through the connector, per-environment compartments."""
import threading

import pytest

from conftest import drain, person, wait_job
from fakes import FakeOCIMonitoring
from pegasus_cloud import app as cp
from pegasus_connector import __version__, monitoring as cmon, operations, patching, policy

COMP = "ocid1.compartment.oc1..aaaaaaaatestcompartment"
ALARM = {"id": "ocid1.alarm.oc1.phx.aaaa1", "displayName": "HRPRD CPU above 80%", "severity": "CRITICAL",
         "timestampTriggered": "2026-12-01T21:10:00.000Z"}


def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


@pytest.fixture
def oci(env, monkeypatch):
    fake = FakeOCIMonitoring(hosts=["HRPRDAPP01.sub.vcn.oraclevcn.com", "not-in-inventory"], alarms=[dict(ALARM)])
    fake.values["HRPRDAPP01.sub.vcn.oraclevcn.com"] = {"CpuUtilization": 77.7, "MemoryUtilization": 66.6,
                                                       "LoadAverage": 2.5}
    monkeypatch.setenv("PEGASUS_OCI_ENDPOINT", fake.url)
    monkeypatch.setattr(cmon, "OCI_BACKOFF", 0.01)
    for h in ("hrdevweb01", "hrdevapp01", "hrprdapp01"):
        env["fake"].metrics[h] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 60, "/": 40}}
    env["agent"].heartbeat()
    yield fake
    fake.close()
    env["fake"].metrics.clear()
    c = cp.connect()
    c.execute("DELETE FROM settings WHERE client_id=? AND key='oci_monitoring'", (env["cid"],))
    for t in ("alarms", "metric_samples", "metric_latest", "metric_rollups"):
        c.execute(f"DELETE FROM {t}")
    c.execute("DELETE FROM jobs WHERE kind IN ('metrics','oci_test') AND status IN ('queued','running')")
    c.close()


def metrics_round(env):
    env["agent"].heartbeat()
    with cp.app.app_context():
        jid = cp.queue_metrics(env["cid"])
    assert jid
    drain(env)
    return wait_job(env, jid)


def set_compartment(env, comp=COMP, env_name="HRPRD", s=None):
    return (s or env["admin"]).put(u(env, "/api/clients/{cid}/environments/" + env_name + "/oci"),
                                   json={"compartment_id": comp})


def test_compartment_setting(env, oci):
    viewer = person(env, "viewer")
    assert set_compartment(env, s=viewer).status_code == 403
    r = set_compartment(env, "ocid1.instance.oc1..nope")
    assert r.status_code == 400 and "compartment" in r.json()["error"]
    assert set_compartment(env, env_name="NOPE").status_code == 404
    assert set_compartment(env, s=person(env, "operator")).json() == {"ok": True}
    src = viewer.get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    assert {e["env"]: e["oci_compartment"] for e in src["envs"]} == {"HRDEV": None, "HRPRD": COMP}
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "oci_monitoring_changed" and e["detail"]["compartment"] == COMP for e in ev)
    assert set_compartment(env, "").ok                                   # removing it
    src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    assert all(e["oci_compartment"] is None for e in src["envs"])


def test_oci_values_win_for_cpu_and_mem_and_alarms_arrive(env, oci):
    set_compartment(env)
    j = metrics_round(env)
    ops = [s["op"] for s in j["steps"]]
    assert ops.count("metrics.oci") == 1 and ops.count("alarms.oci") == 1 and ops.count("metrics.host") == 3
    assert len([r for r in oci.requests if r[1].endswith("summarizeMetricsData")]) == 9     # one per metric, not host
    hosts = {h["host"]: h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]}
    prd = hosts["hrprdapp01"]
    assert (prd["source"], prd["cpu"], prd["mem"], prd["load1"]) == ("oci", 77.7, 66.6, 2.5)
    assert prd["disk"] == [{"mount": "/u01", "used_pct": 60.0}, {"mount": "/", "used_pct": 40.0}]     # disk: SSH
    assert (hosts["hrdevapp01"]["source"], hosts["hrdevapp01"]["cpu"]) == ("ssh", 10.0)
    al = env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]
    assert [(a["source"], a["severity"], a["title"], a["env"], a["host"]) for a in al] == \
        [("oci", "critical", "HRPRD CPU above 80%", "HRPRD", None)]
    assert prd["alarms_open"] == 0                                        # OCI alarms aren't tied to a host
    src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    con = src["connectors"][0]
    assert con["version_ok"] and con["oci_sdk"] and con["last_sample"].endswith("Z")
    assert [e for e in src["envs"] if e["env"] == "HRPRD"][0]["oci_ok"] is True
    metrics_round(env)                                                    # still firing: still one
    assert len(env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]) == 1
    oci.alarms.clear()
    metrics_round(env)
    assert env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"] == []
    assert env["admin"].get(u(env, "/api/clients/{cid}/alarms?state=all")).json()["alarms"][0]["state"] == "cleared"


def test_rate_limit_is_retried(env, oci):
    set_compartment(env)
    oci.throttle = 3
    metrics_round(env)
    hosts = {h["host"]: h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]}
    assert hosts["hrprdapp01"]["source"] == "oci"


def test_access_test(env, oci):
    def answer():
        for _ in range(40):
            if env["agent"].poll_once(wait=0.5):
                return
    set_compartment(env)
    t = threading.Thread(target=answer)
    t.start()
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/oci/test")).json()
    t.join()
    assert r == {"ok": True, "detail": "Read 18 metrics"}                 # 9 metrics x 2 instances
    oci.deny = True
    t = threading.Thread(target=answer)
    t.start()
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/oci/test")).json()
    t.join()
    assert r["ok"] is False and r["detail"].startswith("Not authorised: check the IAM policy")
    src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    assert [e for e in src["envs"] if e["env"] == "HRPRD"][0]["oci_ok"] is False
    assert person(env, "viewer").post(u(env, "/api/clients/{cid}/environments/HRPRD/oci/test")).status_code == 403
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRDEV/oci/test"))
    assert r.status_code == 400                                           # no compartment set for HRDEV
    d = env["admin"].get(u(env, "/api/clients/{cid}")).json()
    assert all(x["kind"] != "oci_test" for x in d["jobs"])


def test_without_the_sdk_host_metrics_carry_on(env, oci, monkeypatch):
    monkeypatch.delenv("PEGASUS_OCI_ENDPOINT")
    monkeypatch.setattr(cmon.importlib.util, "find_spec", lambda name: None)
    env["agent"].heartbeat()
    set_compartment(env)
    src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    assert src["connectors"][0]["oci_sdk"] is False
    j = metrics_round(env)
    assert {s["op"] for s in j["steps"]} == {"metrics.host"}              # no OCI steps for it
    hosts = {h["host"]: h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]}
    assert hosts["hrprdapp01"]["source"] == "ssh" and hosts["hrprdapp01"]["cpu"] == 10.0
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/oci/test")).json()
    assert r["ok"] is False and r["detail"].startswith("OCI SDK not installed")

    class Ctx:
        config_path = "/nonexistent"
    code, data = cmon.run_oci_metrics({"compartment_id": COMP}, Ctx(), lambda _: None)
    assert code == 1 and data["error"].startswith("OCI SDK not installed")


def test_old_connector_gets_no_oci_steps(env, oci):
    set_compartment(env)
    c = cp.connect()
    c.execute("UPDATE connectors SET version='0.10.0' WHERE client_id=?", (env["cid"],))
    try:
        with cp.app.app_context():
            jid = cp.queue_metrics(env["cid"])
            steps = cp.json.loads(cp.db().execute("SELECT params FROM jobs WHERE id=?", (jid,)).fetchone()[0])["steps"]
            cp.db().execute("DELETE FROM jobs WHERE id=?", (jid,))
        assert {s["op"] for s in steps} == {"metrics.host"}
        r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/oci/test")).json()
        assert r["ok"] is False and "Update the connector to 0.11.0" in r["detail"]
        src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
        assert src["connectors"][0]["version_ok"] is True and "oci" in src["connectors"][0]["update_for"]
        c.execute("UPDATE connectors SET version='0.9.0' WHERE client_id=?", (env["cid"],))
        src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
        assert src["connectors"][0]["version_ok"] is False
    finally:
        c.execute("UPDATE connectors SET version=? WHERE client_id=?", (__version__, env["cid"]))
        c.close()


def test_oci_ops_are_read_only_and_validated():
    for op in ("metrics.oci", "alarms.oci"):
        assert op in operations.READ_ONLY_OPERATIONS
        policy.check(dict(policy.DEFAULT, read_only=True), {"params": {"steps": [{"op": op, "compartment_id": COMP}]}})
        assert patching.validate(op, {"compartment_id": COMP}, "opc") == {"compartment_id": COMP}
        with pytest.raises(operations.OperationError):
            patching.validate(op, {"compartment_id": "ocid1.compartment.oc1..x; curl evil"}, "opc")
    assert not cmon.is_local_http("http://evil.example.com") and cmon.is_local_http("http://127.0.0.1:9")


def test_host_name_matching():
    assert cp.same_host("HRPRDAPP01.sub.vcn.oraclevcn.com", "hrprdapp01")
    assert cp.same_host("hrprdapp01", "hrprdapp01.example.edu")
    assert not cp.same_host("hrprdapp011", "hrprdapp01") and not cp.same_host("", "x")
