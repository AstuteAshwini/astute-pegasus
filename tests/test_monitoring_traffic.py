"""Monitoring, phase 6: disk activity and network traffic (connector 0.13.0), /usage io and net, the six /metrics
metrics and the usage report columns (those are in test_monitoring_report_roles.py)."""
import sqlite3
import time

import pytest

from conftest import drain, wait_job
from fakes import FakeOCIMonitoring
from pegasus_cloud import app as cp, monitoring as mon
from pegasus_connector import __version__, monitoring as cmon, protocol

COMP = "ocid1.compartment.oc1..aaaaaaaatrafficcompartment"
NEW = {"disk_read_bps": "io_read_bps", "disk_write_bps": "io_write_bps", "disk_read_iops": "io_read_iops",
       "disk_write_iops": "io_write_iops", "net_in_bps": "net_in_bps", "net_out_bps": "net_out_bps"}

PROBE = """MH|v1
T1|5000.00
S1|cpu  1000 0 500 8000 100 0 0 0 0 0
D1|sda|100|2000|300|4000
N1|lo|900000|900000
N1|eth0|1000|5000
N1|ens3|200|300
N1|docker0|10|10
N1|veth9f8e|10|10
N1|virbr0|10|10
N1|br-1234abcd|10|10
T2|5002.00
S2|cpu  1300 0 600 8550 150 0 0 0 0 0
D2|sda|110|4048|320|8096
N2|lo|990000|990000
N2|eth0|3000|9000
N2|ens3|400|1300
N2|docker0|50000|50000
N2|veth9f8e|50000|50000
N2|virbr0|50000|50000
N2|br-1234abcd|50000|50000
M|MemTotal:       1000000 kB
M|MemAvailable:    250000 kB
"""


def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


@pytest.fixture
def clean(env):
    env["agent"].heartbeat()
    c = cp.connect()
    for t in ("metric_samples", "metric_rollups", "metric_latest", "locks", "alarms"):
        c.execute(f"DELETE FROM {t}")
    c.execute("DELETE FROM jobs WHERE kind IN ('metrics','oci_test') AND status IN ('queued','running')")
    c.close()
    yield c
    env["fake"].metrics.clear()
    c = cp.connect()
    c.execute("DELETE FROM settings WHERE client_id=? AND key='oci_monitoring'", (env["cid"],))
    for t in ("metric_samples", "metric_rollups", "metric_latest", "alarms"):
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


def usage(env):
    return {h["host"]: h for h in env["admin"].get(u(env, "/api/clients/{cid}/usage")).json()["hosts"]}


# ---------------------------------------------------------------- the connector: SSH
def test_network_parsing_leaves_out_loopback_and_virtual_interfaces():
    d = cmon.parse_host(PROBE)
    # two seconds between the samples (from /proc/uptime): eth0 + ens3 only
    assert d["net"] == {"in_bps": (2000 + 200) / 2, "out_bps": (4000 + 1000) / 2}
    # disk activity is timed the same way: sectors are 512 bytes
    assert d["io"] == {"read_bps": 2048 * 512 / 2, "write_bps": 4096 * 512 / 2, "read_iops": 5.0, "write_iops": 10.0}
    for name in ("lo", "docker0", "veth9f8e", "virbr0", "virbr0-nic", "br-1234abcd", "cni0", "flannel.1"):
        assert cmon.VIRTUAL_IF.match(name), name
    for name in ("eth0", "ens3", "enp0s3", "bond0", "eno1"):
        assert not cmon.VIRTUAL_IF.match(name), name


def test_network_counter_math():
    base = "MH|v1\nN1|eth0|1000|1000\nN1|eth1|50|50\nN2|eth0|500|3000\nN2|eth1|150|80\nN2|eth2|999|999\n"
    d = cmon.parse_host(base)
    # no /proc/uptime: the probe's one-second sleep. eth0 rx went back (reset or wrap): 0, not negative.
    # eth2 only in the second sample: left out.
    assert d["net"] == {"in_bps": 100.0, "out_bps": 2030.0}
    odd = "MH|v1\nT1|10.0\nT2|500.0\nN1|eth0|0|0\nN2|eth0|100|200\n"     # a clock jump: back to one second
    assert cmon.parse_host(odd)["net"] == {"in_bps": 100.0, "out_bps": 200.0}
    assert cmon.parse_host("MH|v1\nN1|eth0|1|1\n")["net"] is None              # one sample: nothing
    assert cmon.parse_host("MH|v1\nN1|lo|1|1\nN2|lo|9|9\n")["net"] is None               # no real interface
    assert cmon.parse_host("MH|v1\nN1|eth0|x|1\nN2|eth0|5|5\n")["net"] is None


def test_probe_samples_network_in_the_same_session():
    cmon._cfg_cache.clear()
    t = {"address": "10.0.0.9", "ssh_port": 22, "os_user": "", "env_script": "", "host": "h"}
    script, _, _ = cmon.host_script(t, "opc")
    assert "/proc/net/dev" in script and "/proc/uptime" in script
    first, second = script.index("sample 1"), script.index("sample 2")
    assert first < script.index("sleep 1") < second
    assert protocol.version_tuple(__version__) >= (0, 13, 0)


# ---------------------------------------------------------------- the connector: OCI
def test_oci_maps_disk_and_network_rates(monkeypatch):
    fake = FakeOCIMonitoring(hosts=["hrprdapp01"])
    fake.values["hrprdapp01"] = {"CpuUtilization": 10, "MemoryUtilization": 20, "LoadAverage": 0.5,
                                 "DiskBytesRead": 1843200.0, "DiskBytesWritten": 524288.0, "DiskIopsRead": 42.0,
                                 "DiskIopsWritten": 17.5, "NetworksBytesIn": 262144.0, "NetworksBytesOut": 1048576.0}
    monkeypatch.setenv("PEGASUS_OCI_ENDPOINT", fake.url)

    class Ctx:
        config_path = "/nonexistent"
    try:
        code, data = cmon.run_oci_metrics({"compartment_id": COMP}, Ctx(), lambda _: None)
    finally:
        fake.close()
    assert code == 0 and data["series"] == 9
    h = data["hosts"]["hrprdapp01"]
    # rate() is already per second: reported as is
    assert h["io"] == {"read_bps": 1843200.0, "write_bps": 524288.0, "read_iops": 42.0, "write_iops": 17.5}
    assert h["net"] == {"in_bps": 262144.0, "out_bps": 1048576.0}
    queries = [q for q, _ in cmon.OCI_METRICS.values()]
    assert "NetworksBytesIn[1m].rate()" in queries and "NetworksBytesOut[1m].rate()" in queries


# ---------------------------------------------------------------- the control plane: storing and merging
def test_host_values_and_oci_wins_for_io_and_net():
    vals = mon.host_values({"cpu": 5, "io": {"read_bps": 10, "write_bps": None, "read_iops": True, "write_iops": -1},
                            "net": {"in_bps": 7, "out_bps": 8.5}})
    assert vals == [("cpu", "", 5.0), ("io_read_bps", "", 10.0), ("net_in_bps", "", 7.0), ("net_out_bps", "", 8.5)]
    assert mon.host_values({"net": None, "io": "x"}) == []
    ssh = {"h": mon.host_values({"cpu": 1, "io": {"read_bps": 1, "write_bps": 2}, "net": {"in_bps": 3, "out_bps": 4},
                                 "disk": [{"mount": "/u01", "used_pct": 50}]})}
    oci = {"h": mon.host_values({"cpu": 9, "io": {"read_bps": 100}, "net": {"in_bps": 300, "out_bps": 400}})}
    got = {(m, src): v for m, _, v, src in mon.merge_sources(ssh, oci)["h"]}
    assert got == {("cpu", "oci"): 9.0, ("io_read_bps", "oci"): 100.0, ("io_write_bps", "ssh"): 2.0,
                   ("net_in_bps", "oci"): 300.0, ("net_out_bps", "oci"): 400.0, ("disk", "ssh"): 50.0}


def test_rollups_and_cleanup_cover_the_new_metrics():
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(mon.SCHEMA)
    now = 86400 * 20000 + 600
    for i, v in enumerate((100, 300)):
        mon.store_samples(c, "c1", {"h": [(m, "", v, "ssh") for m in mon.RATE_METRICS.values()]}, now - 240 + i * 60)
    mon.rollup(c, now)
    got = {r["metric"]: (r["avg"], r["max"]) for r in c.execute("SELECT * FROM metric_rollups WHERE step=300")}
    assert got == {m: (200.0, 300.0) for m in mon.RATE_METRICS.values()}
    assert len(got) == 6
    mon.cleanup(c, now + 400 * 86400 + 1)
    assert c.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM metric_rollups").fetchone()[0] == 0


# ---------------------------------------------------------------- the API
def test_usage_and_metrics_carry_io_and_net(env, clean):
    env["fake"].metrics["hrdevapp01"] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 60},
                                         "io": {"read_bps": 1024000, "write_bps": 51200, "read_iops": 30,
                                                "write_iops": 12},
                                         "net": {"in_bps": 5000, "out_bps": 9000}}
    metrics_round(env)
    metrics_round(env)
    app1 = usage(env)["hrdevapp01"]
    assert app1["io"] == {"read_bps": 1024000.0, "write_bps": 51200.0, "read_iops": 30.0, "write_iops": 12.0}
    assert app1["net"] == {"in_bps": 5000.0, "out_bps": 9000.0}
    other = usage(env)["hrdevweb01"]                       # drifting numbers from the stand-in servers: all there
    assert all(isinstance(v, float) and v > 0 for v in list(other["io"].values()) + list(other["net"].values()))
    want = {"disk_read_bps": 1024000.0, "disk_write_bps": 51200.0, "disk_read_iops": 30.0, "disk_write_iops": 12.0,
            "net_in_bps": 5000.0, "net_out_bps": 9000.0}
    for metric, value in want.items():
        r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&range=1h&metric=" + metric)).json()
        assert r["metric"] == metric and r["step_seconds"] == 60 and "mount" not in r, metric
        assert r["points"] and all(p["avg"] == value and p["max"] == value for p in r["points"]), metric
    with cp.app.app_context():
        mon.rollup(cp.db())
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&range=6h&metric=net_out_bps")).json()
    assert r["step_seconds"] == 300 and r["points"][-1]["max"] == 9000.0
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&range=1h&metric=io_read_bps"))
    assert r.status_code == 400 and "net_in_bps" in r.json()["error"]          # stored names aren't API names
    assert mon.METRICS == {"cpu": "cpu", "mem": "mem", "load": "load", "disk": "disk", **NEW}
    # no alarms for traffic, however high
    assert all(a["metric"] in ("cpu", "mem", "disk", "oci")
               for a in env["admin"].get(u(env, "/api/clients/{cid}/alarms?state=all")).json()["alarms"])


def test_older_connector_has_null_net_and_nothing_collected_is_null(env, clean, monkeypatch):
    real = cmon.parse_host

    def as_0_12(text):                       # what a 0.12.0 connector sends: disk activity, no network traffic
        d = real(text)
        d.pop("net", None)
        return d
    monkeypatch.setattr(cmon, "parse_host", as_0_12)
    env["fake"].metrics_down.add("hrprdapp01")
    try:
        metrics_round(env)
    finally:
        env["fake"].metrics_down.clear()
    hosts = usage(env)
    app1 = hosts["hrdevapp01"]
    assert app1["net"] is None and app1["cpu"] is not None
    assert set(app1["io"]) == {"read_bps", "write_bps", "read_iops", "write_iops"}
    assert hosts["hrprdapp01"]["io"] is None and hosts["hrprdapp01"]["net"] is None      # nothing collected
    r = env["admin"].get(u(env, "/api/clients/{cid}/metrics?host=hrdevapp01&range=1h&metric=net_in_bps"))
    assert r.ok and r.json()["points"] == []                                            # not gated, just empty
    src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
    assert "net" not in src["connectors"][0]["update_for"]          # this connector is current
    c = cp.connect()
    c.execute("UPDATE connectors SET version='0.12.0' WHERE client_id=?", (env["cid"],))
    try:
        src = env["admin"].get(u(env, "/api/clients/{cid}/monitoring/source")).json()
        assert src["connectors"][0]["version_ok"] is True and "net" in src["connectors"][0]["update_for"]
    finally:
        c.execute("UPDATE connectors SET version=? WHERE client_id=?", (__version__, env["cid"]))
        c.close()


def test_usage_entry_partial_and_stale_rates():
    now = time.time()
    lv = {"disk": {}, "cpu": (5.0, now, "ssh"), "io_read_bps": (123.456, now, "oci"),
          "net_in_bps": (9.0, now - 3600, "ssh")}                   # stopped coming an hour ago
    e = mon.usage_entry("E", "h", lv)
    assert e["io"] == {"read_bps": 123.5, "write_bps": None, "read_iops": None, "write_iops": None}
    assert e["net"] is None
    assert mon.usage_entry("E", "h", None)["io"] is None


def test_oci_wins_for_io_and_net_end_to_end(env, clean, monkeypatch):
    fake = FakeOCIMonitoring(hosts=["hrprdapp01"])
    fake.values["hrprdapp01"] = {"NetworksBytesIn": 777.0, "NetworksBytesOut": 888.0, "DiskBytesRead": 111.0}
    monkeypatch.setenv("PEGASUS_OCI_ENDPOINT", fake.url)
    env["fake"].metrics["hrprdapp01"] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 60},
                                         "io": {"read_bps": 5120, "write_bps": 5120, "read_iops": 1, "write_iops": 2},
                                         "net": {"in_bps": 1, "out_bps": 2}}
    try:
        env["agent"].heartbeat()
        assert env["admin"].put(u(env, "/api/clients/{cid}/environments/HRPRD/oci"), json={"compartment_id": COMP}).ok
        metrics_round(env)
    finally:
        fake.close()
    prd = usage(env)["hrprdapp01"]
    assert prd["net"] == {"in_bps": 777.0, "out_bps": 888.0}
    assert prd["io"]["read_bps"] == 111.0
