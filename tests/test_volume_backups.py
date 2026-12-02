"""OCI boot and block volume backups (contract P3): the connector operation, the control plane's settings, list and
button, the state refresher, and the backup step before patching."""
import json
import time

import pytest

from conftest import drain, person, wait_job
from fakes import FakeOCIMonitoring
from pegasus_cloud import app as cp
from pegasus_connector import backups, monitoring as cmon, operations, policy

COMP = "ocid1.compartment.oc1..aaaaaaaatestcompartment"


# ---------------------------------------------------------------- the connector operation
def step(**kw):
    s = {"op": "volumes.backup", "compartment_id": COMP, "hosts": ["hrprdapp01"], "include_block": True,
         "keep_days": 14}
    s.update(kw)
    return s


def test_op_validation():
    c = backups.validate("volumes.backup", step(), "opc")
    assert c == {"compartment_id": COMP, "hosts": ["hrprdapp01"], "include_block": True, "keep_days": 14,
                 "job_tag": ""}
    for bad in (step(compartment_id="ocid1.instance.oc1..x"), step(hosts=[]), step(hosts=["a;rm -rf /"]),
                step(hosts="hrprdapp01"), step(keep_days=0), step(keep_days=91), step(keep_days="14"),
                step(hosts=[f"h{i}" for i in range(51)]), step(job_tag="x y")):
        with pytest.raises(operations.OperationError):
            backups.validate("volumes.backup", bad, "opc")
    assert backups.validate("volumes.list", {"backup_ids": ["ocid1.bootvolumebackup.oc1.phx.aaaa1"]}, "opc")
    for bad in ([], ["ocid1.volume.oc1.phx.aaaa"], "x"):
        with pytest.raises(operations.OperationError):
            backups.validate("volumes.list", {"backup_ids": bad}, "opc")


def test_backups_change_oci_so_read_only_and_paused_connectors_refuse_them():
    assert "volumes.backup" in operations.OPERATIONS and "volumes.backup" not in operations.READ_ONLY_OPERATIONS
    assert "volumes.list" in operations.READ_ONLY_OPERATIONS
    job = {"params": {"steps": [step()]}}
    policy.check(dict(policy.DEFAULT), job)                                   # allowed by default
    for p in (dict(policy.DEFAULT, read_only=True), dict(policy.DEFAULT, paused=True),
              dict(policy.DEFAULT, allowed_operations=["metrics.oci"])):
        with pytest.raises(ValueError):
            policy.check(p, job)
    policy.check(dict(policy.DEFAULT, read_only=True), {"params": {"steps": [
        {"op": "volumes.list", "backup_ids": ["ocid1.bootvolumebackup.oc1.phx.aaaa1"]}]}})


class FakeCore:
    """Stands in for backups.OCICore with the SDK's method names. Backups are REQUEST_RECEIVED, then CREATING."""

    def __init__(self, deny=None, old=()):
        self.calls, self.deny, self.backups, self.deleted, self.n = [], deny, {}, [], 0
        for b in old:
            self.backups[b["id"]] = dict(b)

    def list_instances(self, comp):
        self.calls.append(("list_instances", comp))
        return [{"id": "ocid1.instance.1", "displayName": "HRPRDAPP01.sub.vcn.oraclevcn.com", "compartmentId": comp,
                 "availabilityDomain": "AD-1", "lifecycleState": "RUNNING"},
                {"id": "ocid1.instance.2", "displayName": "hrprdapp01", "compartmentId": comp,
                 "availabilityDomain": "AD-1", "lifecycleState": "TERMINATED"}]

    def list_boot_volume_attachments(self, ad, comp, iid):
        self.calls.append(("list_boot_volume_attachments", ad, comp, iid))
        return [{"bootVolumeId": "bv1", "lifecycleState": "ATTACHED"}]

    def list_volume_attachments(self, comp, iid):
        self.calls.append(("list_volume_attachments", comp, iid))
        return [{"volumeId": "v1", "lifecycleState": "ATTACHED"}, {"volumeId": "v2", "lifecycleState": "DETACHED"}]

    def get_boot_volume(self, i):
        return {"id": i, "displayName": "hrprdapp01 (Boot Volume)", "sizeInGBs": 50, "compartmentId": COMP}

    def get_volume(self, i):
        return {"id": i, "displayName": "hrprdapp01-u01", "sizeInGBs": 200, "compartmentId": COMP}

    def _create(self, kind, details):
        if self.deny:
            raise backups.NotAuthorised(self.deny)
        self.n += 1
        b = dict(details, id=f"ocid1.{kind}.oc1.phx.n{self.n}", lifecycleState="REQUEST_RECEIVED",
                 timeCreated="2026-12-02T23:00:00Z")
        self.backups[b["id"]] = b
        self.calls.append((f"create_{kind}", details))
        return dict(b)

    def create_boot_volume_backup(self, d):
        return self._create("bootvolumebackup", d)

    def create_volume_backup(self, d):
        return self._create("volumebackup", d)

    def _get(self, i):
        b = self.backups[i]
        b["lifecycleState"] = "CREATING" if b["lifecycleState"] == "REQUEST_RECEIVED" else b["lifecycleState"]
        return dict(b)

    get_boot_volume_backup = get_volume_backup = _get

    def list_boot_volume_backups(self, comp, vid):
        return [dict(b) for b in self.backups.values() if b.get("bootVolumeId") == vid]

    def list_volume_backups(self, comp, vid):
        return [dict(b) for b in self.backups.values() if b.get("volumeId") == vid]

    def delete_boot_volume_backup(self, i):
        self.deleted.append(i)

    delete_volume_backup = delete_boot_volume_backup


class Ctx:
    config_path = "/nonexistent/config.json"
    job_id = "j_test123"


def run(monkeypatch, core, **kw):
    monkeypatch.setattr(backups.OCICore, "connect", classmethod(lambda cls, config=None: core))
    monkeypatch.setattr(backups, "WAIT_POLL", 0.01)
    out = []
    code, data = backups.run("volumes.backup", backups.validate("volumes.backup", step(**kw), "opc"), Ctx(),
                             out.append)
    return code, data, "".join(out)


def test_full_backups_of_boot_and_block_volumes(monkeypatch):
    core = FakeCore()
    code, data, text = run(monkeypatch, core)
    assert code == 0, text
    creates = [c for c in core.calls if c[0].startswith("create_")]
    assert [c[0] for c in creates] == ["create_bootvolumebackup", "create_volumebackup"]
    boot, vol = creates[0][1], creates[1][1]
    assert boot["bootVolumeId"] == "bv1" and boot["type"] == "FULL" and vol["volumeId"] == "v1"
    assert boot["freeformTags"] == {"pegasus": "true", "pegasus-job": "j_test123"}
    assert boot["displayName"].startswith("pegasus-hrprdapp01-boot-") and vol["displayName"].startswith(
        "pegasus-hrprdapp01-vol-")
    assert ("list_boot_volume_attachments", "AD-1", COMP, "ocid1.instance.1") in core.calls   # the RUNNING one
    assert [(b["volume_kind"], b["state"], b["size_gb"]) for b in data["backups"]] == [("boot", "CREATING", 50),
                                                                                       ("block", "CREATING", 200)]
    assert data["backups"][0]["backup_id"].startswith("ocid1.bootvolumebackup.") and data["errors"] == []
    code, data, _ = run(monkeypatch, FakeCore(), include_block=False)
    assert code == 0 and [b["volume_kind"] for b in data["backups"]] == ["boot"]


def test_missing_instance_and_permission_errors(monkeypatch):
    code, data, _ = run(monkeypatch, FakeCore(), hosts=["hrprdapp01", "ghost01"])
    assert code == 1 and data["errors"] == [{"host": "ghost01", "error": "No instance called ghost01 in the "
                                                                          "compartment."}]
    assert len(data["backups"]) == 2                                   # the other server was still backed up
    code, data, text = run(monkeypatch, FakeCore(deny="manage boot-volume-backups"))
    assert code == 1 and data["backups"] == []
    assert "Not authorised to back up volumes" in data["error"] and "manage boot-volume-backups" in data["error"]
    assert "CUSTOMER_OCI_SETUP.md" in data["error"]
    assert len(data["errors"]) == 1                                    # stops asking after the first refusal


def test_retention_deletes_only_old_pegasus_backups_of_these_volumes(monkeypatch):
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 20 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
    pegasus = {"pegasus": "true"}
    core = FakeCore(old=[
        {"id": "old-pegasus", "bootVolumeId": "bv1", "timeCreated": old, "freeformTags": pegasus,
         "lifecycleState": "AVAILABLE"},
        {"id": "old-someone-elses", "bootVolumeId": "bv1", "timeCreated": old, "freeformTags": {},
         "lifecycleState": "AVAILABLE"},
        {"id": "recent-pegasus", "bootVolumeId": "bv1", "timeCreated": new, "freeformTags": pegasus,
         "lifecycleState": "AVAILABLE"},
        {"id": "old-pegasus-block", "volumeId": "v1", "timeCreated": old, "freeformTags": pegasus,
         "lifecycleState": "AVAILABLE"},
        {"id": "old-pegasus-other-volume", "volumeId": "v9", "timeCreated": old, "freeformTags": pegasus,
         "lifecycleState": "AVAILABLE"},
    ])
    code, data, _ = run(monkeypatch, core)
    assert code == 0 and sorted(core.deleted) == ["old-pegasus", "old-pegasus-block"]
    assert sorted(data["deleted"]) == ["old-pegasus", "old-pegasus-block"]
    core = FakeCore(old=[{"id": "old-pegasus", "bootVolumeId": "bv1", "timeCreated": old, "freeformTags": pegasus,
                          "lifecycleState": "AVAILABLE"}])
    code, data, _ = run(monkeypatch, core, keep_days=30)
    assert core.deleted == []


def test_against_the_stand_in_oci_api(monkeypatch):
    fake = FakeOCIMonitoring(hosts=["hrprdapp01"], block_volumes=2)
    monkeypatch.setenv("PEGASUS_OCI_ENDPOINT", fake.url)
    monkeypatch.setattr(backups, "WAIT_POLL", 0.01)
    try:
        out = []
        code, data = backups.run("volumes.backup", backups.validate("volumes.backup", step(), "opc"), Ctx(),
                                 out.append)
        assert code == 0, "".join(out)
        assert [(b["volume_kind"], b["state"]) for b in data["backups"]] == [("boot", "CREATING"),
                                                                            ("block", "CREATING"), ("block", "CREATING")]
        names = [b["display_name"] for b in data["backups"]]
        assert "-vol-" in names[1] and "-vol2-" in names[2]
        fake.available_after = 0
        ids = [b["backup_id"] for b in data["backups"]]
        code, data = backups.run("volumes.list", {"backup_ids": ids}, Ctx(), out.append)
        assert code == 0 and {b["state"] for b in data["backups"]} == {"AVAILABLE"}
        fake.deny_backups = True
        code, data = backups.run("volumes.backup", backups.validate("volumes.backup", step(), "opc"), Ctx(),
                                 out.append)
        assert code == 1 and "manage boot-volume-backups" in data["error"]
    finally:
        fake.close()


# ---------------------------------------------------------------- the control plane
def u(env, path):
    return env["url"] + path.format(cid=env["cid"])


@pytest.fixture
def oci(env, monkeypatch):
    fake = FakeOCIMonitoring(hosts=["hrprdapp01"], available_after=3600)
    monkeypatch.setenv("PEGASUS_OCI_ENDPOINT", fake.url)
    monkeypatch.setattr(backups, "WAIT_POLL", 0.01)
    monkeypatch.setattr(cmon, "OCI_BACKOFF", 0.01)
    for h in ("hrdevweb01", "hrdevapp01", "hrprdapp01"):
        env["fake"].metrics[h] = {"cpu": 10, "mem": 20, "load1": 0.1, "disk": {"/u01": 60, "/": 40}}
    env["agent"].heartbeat()
    assert env["admin"].put(u(env, "/api/clients/{cid}/environments/HRPRD/oci"), json={"compartment_id": COMP}).ok
    metrics_round(env)                                     # OCI Monitoring finds hrprdapp01: an OCI server
    yield fake
    fake.close()
    env["fake"].metrics.clear()
    c = cp.connect()
    c.execute("DELETE FROM settings WHERE client_id=? AND key IN ('oci_monitoring', 'volume_backups', "
              "'volume_backups_status')", (env["cid"],))
    for t in ("alarms", "metric_samples", "metric_latest", "metric_rollups", "volume_backups"):
        c.execute(f"DELETE FROM {t}")
    c.execute("DELETE FROM jobs WHERE status IN ('queued','running')")
    c.close()


def metrics_round(env):
    env["agent"].heartbeat()
    with cp.app.app_context():
        jid = cp.queue_metrics(env["cid"])
    assert jid
    drain(env)
    return wait_job(env, jid)


def test_settings_list_and_roles(env, oci):
    viewer, op = person(env, "viewer"), person(env, "operator")
    g = viewer.get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()
    assert g == {"settings": {"before_patch": False, "include_block": True, "keep_days": 14},
                 "oci_hosts": ["hrprdapp01"], "last_error": None, "backups": []}
    assert env["admin"].get(u(env, "/api/clients/{cid}/environments/HRDEV/backups")).json()["oci_hosts"] == []
    assert env["admin"].get(u(env, "/api/clients/{cid}/environments/NOPE/backups")).status_code == 404
    path = u(env, "/api/clients/{cid}/environments/HRPRD/backups/settings")
    new = {"before_patch": True, "include_block": False, "keep_days": 30}
    assert viewer.put(path, json=new).status_code == 403
    assert op.put(path, json=new).json() == {"ok": True}
    assert env["admin"].get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()["settings"] == new
    for bad in ({"keep_days": 0}, {"keep_days": 91}, {"keep_days": "7"}, {"before_patch": "yes"}, []):
        assert op.put(path, json=bad).status_code == 400
    ev = env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]
    assert any(e["event"] == "volume_backup_settings_changed" and e["detail"]["after"] == new for e in ev)
    assert viewer.post(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).status_code == 403
    r = op.post(u(env, "/api/clients/{cid}/environments/HRDEV/backups"))
    assert r.status_code == 400 and "no OCI servers" in r.json()["error"]
    r = op.post(u(env, "/api/clients/{cid}/environments/HRPRD/backups"), json={"hosts": ["hrdevapp01"]})
    assert r.status_code == 400


def test_backup_now_then_states_refresh(env, oci):
    op = person(env, "operator")
    r = op.post(u(env, "/api/clients/{cid}/environments/HRPRD/backups"), json={})
    assert r.ok, r.text
    jid = r.json()["job_id"]
    drain(env)
    j = wait_job(env, jid)
    assert j["status"] == "succeeded", j["text"]
    assert "OCI has the point-in-time copy" in j["text"]
    g = op.get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()
    assert sorted((b["host"], b["volume_kind"], b["state"], b["reason"], b["job_id"]) for b in g["backups"]) == [
        ("hrprdapp01", "block", "CREATING", "manual", jid), ("hrprdapp01", "boot", "CREATING", "manual", jid)]
    b = g["backups"][0]
    assert b["backup_id"].startswith("ocid1.") and b["created_at"].endswith("Z") and b["expires_at"].endswith("Z")
    assert b["patch_job_id"] is None and b["size_gb"] in (50, 200) and g["last_error"] is None
    tags = [x["freeformTags"] for x in oci.backups.values()]
    assert all(t == {"pegasus": "true", "pegasus-job": jid} for t in tags)
    # the next metrics round reads their state (light, read-only) and OCI has finished them
    oci.available_after = 0
    m = metrics_round(env)
    assert [s["op"] for s in m["steps"]].count("volumes.list") == 1
    g = op.get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()
    assert {b["state"] for b in g["backups"]} == {"AVAILABLE"}
    m = metrics_round(env)                                               # nothing left to follow
    assert "volumes.list" not in [s["op"] for s in m["steps"]]
    ev = [e["event"] for e in env["admin"].get(env["url"] + "/api/audit?client=" + env["cid"]).json()["events"]]
    assert "volume_backups_queued" in ev and "volume_backups_taken" in ev


def test_without_the_policy_backups_fail_clearly(env, oci):
    oci.deny_backups = True
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/backups"))
    drain(env)
    j = wait_job(env, r.json()["job_id"])
    assert j["status"] == "failed"
    g = env["admin"].get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()
    assert g["backups"] == [] and "Not authorised to back up volumes" in g["last_error"]
    assert "manage boot-volume-backups" in g["last_error"]


def test_old_connectors_cannot_back_up(env, oci, monkeypatch):
    c = cp.connect()
    c.execute("UPDATE connectors SET version='0.13.0' WHERE client_id=?", (env["cid"],))
    c.close()
    r = env["admin"].post(u(env, "/api/clients/{cid}/environments/HRPRD/backups"))
    assert r.status_code == 409 and "0.14.0" in r.json()["error"]
    env["agent"].heartbeat()                                             # reports its real version again


def apply_steps_for(env, env_name):
    with cp.app.app_context():
        servers = cp.env_servers(env["cid"], env_name)
        hk = cp.host_key(servers[0])
        plan = [{"component": "os", "key": "os|yum|3", "label": "3 updates", "host": servers[0]["host"],
                 "host_key": hk, "owner": "", "home": "", "kernel_update": False}]
        return cp.apply_steps(env["cid"], servers, plan)


def test_patch_plans_back_up_first_only_when_on_and_only_for_oci_servers(env, oci):
    assert "volumes.backup" not in [s["op"] for s in apply_steps_for(env, "HRPRD")]          # off by default
    env["admin"].put(u(env, "/api/clients/{cid}/environments/HRPRD/backups/settings"), json={"before_patch": True})
    env["admin"].put(u(env, "/api/clients/{cid}/environments/HRDEV/backups/settings"), json={"before_patch": True})
    steps = apply_steps_for(env, "HRPRD")
    first = steps[0]
    assert first["op"] == "volumes.backup" and first["title"] == "Back up boot and block volumes"
    assert first["hosts"] == ["hrprdapp01"] and first["compartment_id"] == COMP and first["gate"]
    assert [s["op"] for s in steps].count("volumes.backup") == 1
    assert "volumes.backup" not in [s["op"] for s in apply_steps_for(env, "HRDEV")]          # no OCI servers there


def test_a_patch_run_backs_up_first_and_stops_if_it_cannot(env, oci):
    fake = env["fake"]
    env["admin"].put(env["url"] + f"/api/clients/{env['cid']}/jira", json={"enabled": False})
    env["admin"].put(u(env, "/api/clients/{cid}/environments/HRPRD/backups/settings"), json={"before_patch": True})
    fake.os_updates, fake.os_kernel = True, False
    fake.applied = {x for x in fake.applied if x[1] != "os"}
    c = cp.connect()                     # other tests left older connectors registered: any of them could pick it up
    versions = [tuple(r) for r in c.execute("SELECT id, version FROM connectors WHERE client_id=?", (env["cid"],))]
    c.execute("UPDATE connectors SET version='0.14.0' WHERE client_id=? AND id<>?",
              (env["cid"], env["cfg"]["connector_id"]))
    try:
        r = env["admin"].post(u(env, "/api/clients/{cid}/patching/check"), json={"environment": "HRPRD"})
        drain(env)
        wait_job(env, r.json()["job"])
        prev = env["admin"].get(u(env, "/api/clients/{cid}/patching/preview"),
                                params={"environment": "HRPRD", "scope": "all"}).json()
        assert prev["steps"][0] == {"op": "volumes.backup", "title": "Back up boot and block volumes", "host": None}
        # without the policy: the run stops at the backup, before anything is stopped or changed
        oci.deny_backups = True
        fake.calls.clear()
        r = env["admin"].post(u(env, "/api/clients/{cid}/patching/apply"),
                              json={"environment": "HRPRD", "scope": "all", "confirm": "HRPRD", "reboot": False})
        assert r.ok, r.text
        drain(env)
        j = wait_job(env, r.json()["job"])
        assert j["status"] == "failed" and "Not authorised to back up volumes" in j["text"]
        assert not any("psadmin" in str(c) or "yum" in str(c) for c in fake.calls), fake.calls
        # with it: backups first (tagged pre-patch, with the patch job), then the window
        oci.deny_backups = False
        r = env["admin"].post(u(env, "/api/clients/{cid}/patching/apply"),
                              json={"environment": "HRPRD", "scope": "all", "confirm": "HRPRD", "reboot": False})
        drain(env)
        jid = r.json()["job"]
        j = wait_job(env, jid)
        assert j["status"] == "succeeded", j["text"][-1500:]
        assert j["text"].index("Back up boot and block volumes") < j["text"].index("Install OS updates")
        g = env["admin"].get(u(env, "/api/clients/{cid}/environments/HRPRD/backups")).json()
        assert {(b["reason"], b["patch_job_id"]) for b in g["backups"]} == {("pre-patch", jid)}
        assert g["last_error"] is None
    finally:
        fake.os_updates = False
        fake.reboot_needed.clear()
        c.executemany("UPDATE connectors SET version=? WHERE id=? AND id<>?",
                      [(v, i, env["cfg"]["connector_id"]) for i, v in versions])
        c.close()
