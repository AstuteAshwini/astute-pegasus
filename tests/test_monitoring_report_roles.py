"""Monitoring, phase 5: the monthly usage report, and who may do what across every monitoring endpoint."""
import csv
import datetime as dt
import io

import pytest

from conftest import person
from pegasus_cloud import app as cp, monitoring as mon


def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


def last_month():
    first = dt.date.today().replace(day=1)
    prev = first - dt.timedelta(days=1)
    return prev.strftime("%Y-%m")


def test_month_bounds():
    s, e = mon.month_bounds("2026-12")
    assert mon.isoz(s) == "2026-12-01T00:00:00Z" and mon.isoz(e) == "2027-01-01T00:00:00Z"
    for bad in ("2026-13", "26-11", "2026-1", "abc"):
        with pytest.raises(ValueError):
            mon.month_bounds(bad)


def test_usage_report_csv(env):
    month = last_month()
    start, end = mon.month_bounds(month)
    c = cp.connect()
    c.execute("DELETE FROM metric_rollups WHERE client_id=?", (env["cid"],))
    rows = [("hrdevapp01", "cpu", "", start, 40, 70, 10), ("hrdevapp01", "cpu", "", start + 86400, 60, 90, 30),
            ("hrdevapp01", "mem", "", start, 50, 55, 40), ("hrdevapp01", "disk", "/u01", start, 80, 88, 40),
            ("hrdevapp01", "disk", "/", start, 30, 31, 40),
            ("hrdevapp01", "io_read_bps", "", start, 1000, 5000, 10),
            ("hrdevapp01", "io_read_bps", "", start + 86400, 2000, 9000, 30),
            ("hrdevapp01", "io_write_bps", "", start, 300.25, 900, 40),
            ("hrdevapp01", "net_in_bps", "", start, 262144, 400000, 40),
            ("hrdevapp01", "net_out_bps", "", start, 1048576, 2000000, 40),
            ("hrdevapp01", "cpu", "", end, 99, 99, 10),                   # the next month: not counted
            ("hrdevapp01", "cpu", "", start - 86400, 1, 1, 10)]          # the month before: not counted
    c.executemany("INSERT INTO metric_rollups (client_id, host, metric, mount, step, t, avg, max, n) VALUES "
                  "(?,?,?,?,86400,?,?,?,?)", [(env["cid"], *r) for r in rows])
    hid = c.execute("INSERT INTO domain_history (client_id, env, host_key, role, domain, state, planned, at) VALUES "
                    "(?, 'HRPRD', '10.0.9.21', 'app', 'HRPRD', 'running', 0, ?)", (env["cid"], start - 10)).lastrowid
    r = env["admin"].get(u(env, "/api/clients/{cid}/usage-report?month=" + month))
    assert r.ok and r.headers["Content-Type"].startswith("text/csv")
    assert f"pegasus-usage-miracosta-college-{month}.csv" in r.headers["Content-Disposition"]
    table = list(csv.reader(io.StringIO(r.text)))
    assert table[0] == ["env", "host", "cpu_avg", "cpu_max", "mem_avg", "mem_max", "disk_max_pct", "uptime_pct",
                        "disk_read_bps_avg", "disk_write_bps_avg", "net_in_bps_avg", "net_out_bps_avg"]
    by = {(row[0], row[1]): row for row in table[1:]}
    assert by[("HRDEV", "hrdevapp01")][2:7] == ["55.0", "90.0", "50.0", "55.0", "88.0"]   # (40*10 + 60*30) / 40
    assert by[("HRDEV", "hrdevweb01")][2:7] == ["", "", "", "", ""]                       # nothing collected: blank
    # disk activity and network traffic: n-weighted monthly averages, at the end (1000*10 + 2000*30) / 40 = 1750
    assert by[("HRDEV", "hrdevapp01")][8:] == ["1750.0", "300.2", "262144.0", "1048576.0"]
    assert by[("HRDEV", "hrdevweb01")][8:] == ["", "", "", ""]
    prd = by[("HRPRD", "hrprdapp01")]
    assert prd[8:] == ["", "", "", ""]                                   # an older connector: no net, blank
    assert prd[7] != "" and float(prd[7]) <= 100
    c.execute("DELETE FROM metric_rollups WHERE client_id=?", (env["cid"],))
    c.execute("DELETE FROM domain_history WHERE rowid=?", (hid,))
    c.close()
    assert env["admin"].get(u(env, "/api/clients/{cid}/usage-report?month=2026-13")).status_code == 400
    assert env["admin"].get(u(env, "/api/clients/{cid}/usage-report?month=2099-01")).status_code == 400
    assert env["admin"].get(u(env, "/api/clients/{cid}/usage-report")).ok                # this month by default


READS = ["/api/clients/{cid}/usage", "/api/clients/{cid}/metrics?host=hrdevapp01&metric=cpu&range=1h",
         "/api/clients/{cid}/alarms", "/api/clients/{cid}/alarms?state=all", "/api/clients/{cid}/alarm-rules",
         "/api/clients/{cid}/uptime?days=7", "/api/clients/{cid}/monitoring/source",
         "/api/clients/{cid}/usage-report"]
COMP = "ocid1.compartment.oc1..aaaaaaaaroles"


def changes(env):
    rules = {"rules": [dict(r) for r in mon.DEFAULT_RULES], "sla": dict(mon.DEFAULT_SLA)}
    return [("post", "/api/clients/{cid}/alarms/{aid}/ack", None),
            ("put", "/api/clients/{cid}/alarm-rules", rules),
            ("put", "/api/clients/{cid}/environments/HRDEV/oci", {"compartment_id": COMP}),
            ("post", "/api/clients/{cid}/environments/HRDEV/oci/test", None)]


# Logs are open to every signed-in person of the client, viewers included (Astute's staff all read logs).
LOG_CALLS = [("get", "/api/clients/{cid}/environments/HRDEV/logs", None),
             ("post", "/api/clients/{cid}/environments/HRDEV/logs", {"log": "nonexistent"})]


@pytest.fixture
def alarm(env):
    c = cp.connect()
    aid = c.execute("INSERT INTO alarms (client_id, env, host, metric, severity, title, value, threshold, source, dedupe, "
                    "state, first_seen, last_seen) VALUES (?, 'HRDEV', 'hrdevapp01', 'disk', 'warning', 'Disk / at 90%', "
                    "90, 85, 'pegasus', 'roles-test', 'open', 1, 1)", (env["cid"],)).lastrowid
    yield aid
    c.execute("DELETE FROM alarms WHERE id=?", (aid,))
    c.execute("DELETE FROM settings WHERE client_id=? AND key='oci_monitoring'", (env["cid"],))
    c.close()


def test_viewer_reads_everything_but_changes_nothing(env, alarm):
    viewer = person(env, "viewer")
    for path in READS:
        r = viewer.get(u(env, path))
        assert r.status_code == 200, (path, r.status_code, r.text[:200])
    for method, path, body in changes(env):
        r = getattr(viewer, method)(u(env, path.replace("{aid}", str(alarm))), json=body)
        assert r.status_code == 403, (method, path, r.status_code)
    a = env["admin"].get(u(env, "/api/clients/{cid}/alarms")).json()["alarms"]
    assert all(x["acked_by"] is None for x in a if x["id"] == alarm)
    for method, path, body in LOG_CALLS:
        r = getattr(viewer, method)(u(env, path), json=body)
        assert r.status_code in (200, 400), (method, path, r.status_code, r.text[:200])   # 400: no such log


def test_operator_may_ack_edit_and_read_logs(env, alarm, monkeypatch):
    monkeypatch.setattr(cp, "OCI_TEST_WAIT", 1)          # nobody answers the OCI test here; don't wait long
    op = person(env, "operator")
    for method, path, body in changes(env) + LOG_CALLS:
        r = getattr(op, method)(u(env, path.replace("{aid}", str(alarm))), json=body)
        assert r.status_code != 403, (method, path, r.status_code, r.text[:200])
        assert r.status_code in (200, 400), (method, path, r.status_code, r.text[:200])   # 400: no such log


def test_another_clients_people_see_nothing(env, alarm):
    other = env["admin"].post(env["url"] + "/api/clients", json={"name": "Elsewhere College"}).json()["id"]
    outsider = person(env, "operator", client_id=other)
    for path in READS:
        assert outsider.get(u(env, path)).status_code == 404, path
    for method, path, body in changes(env) + LOG_CALLS:
        r = getattr(outsider, method)(u(env, path.replace("{aid}", str(alarm))), json=body)
        assert r.status_code == 404, (method, path, r.status_code)
