"""OCI boot and block volume backups (optional; OCI servers only).

  volumes.backup  find each server's OCI instance in a compartment, take a FULL backup of its boot volume (and of its
                  attached block volumes), wait until OCI has taken the point-in-time copy (state CREATING or later),
                  and delete Pegasus's own backups of those volumes that are older than keep_days
  volumes.list    read the state of backups Pegasus made (read-only), so the control plane can follow them from
                  CREATING to AVAILABLE

Runs inside the client's tenancy and signs in as the connector's own instance (an instance principal), like the OCI
Monitoring operations. volumes.backup changes OCI (it creates and deletes backups), so it is not a read-only
operation: a connector whose local policy is read-only or paused refuses it, and it needs an IAM policy beyond the
read-only one (docs/monitoring/CUSTOMER_OCI_SETUP.md, "Volume backups (optional)"). Pegasus never restores, changes
or deletes volumes, and only ever deletes backups it tagged itself (freeform tag pegasus=true, on a volume it has
just backed up).
"""
import datetime as dt
import re
import time

import requests

from .monitoring import OCIError, ctx_config, is_local_http, oci_endpoint_override
from .operations import SAFE_HOST, OperationError

HANDLED = ("volumes.backup", "volumes.list")
CORE_API = "/20160918"
COMPARTMENT = re.compile(r"^ocid1\.(compartment|tenancy)\.oc\d+\.[A-Za-z0-9\-]*\.[A-Za-z0-9]{1,100}$")
BACKUP_OCID = re.compile(r"^ocid1\.(bootvolumebackup|volumebackup)\.oc\d+\.[A-Za-z0-9\-]*\.[A-Za-z0-9]{1,100}$")
JOB_TAG = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
MAX_HOSTS = 50
TAKEN = ("CREATING", "AVAILABLE")          # OCI has the point-in-time copy from CREATING on
FAILED = ("FAULTY", "TERMINATING", "TERMINATED")
WAIT_POLL = 5.0                            # seconds between state checks while waiting for CREATING
WAIT_MAX = 900.0                           # give up waiting for one backup after this long
OCI_PACE = 0.12
OCI_RETRIES = 4
POLICY_HINT = ("add the optional volume backup policy for the connector's dynamic group: use volumes, manage "
               "boot-volume-backups and manage volume-backups in the compartment (see CUSTOMER_OCI_SETUP.md, "
               "Volume backups)")
_signed = {}


def validate(op, step, ssh_user):
    if op == "volumes.list":
        ids = step.get("backup_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or not all(BACKUP_OCID.match(str(i)) for i in ids):
            raise OperationError("backup_ids must be 1 to 100 boot volume or volume backup OCIDs")
        return {"backup_ids": [str(i) for i in ids]}
    comp = str(step.get("compartment_id") or "")
    if not COMPARTMENT.match(comp):
        raise OperationError("compartment_id must be an OCI compartment OCID")
    hosts = step.get("hosts")
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= MAX_HOSTS or \
            not all(isinstance(h, str) and SAFE_HOST.match(h) for h in hosts):
        raise OperationError(f"hosts must be 1 to {MAX_HOSTS} server names")
    keep = step.get("keep_days", 14)
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 90:
        raise OperationError("keep_days must be a whole number from 1 to 90")
    tag = str(step.get("job_tag") or "")
    if tag and not JOB_TAG.match(tag):
        raise OperationError("job_tag has unexpected characters")
    return {"compartment_id": comp, "hosts": list(dict.fromkeys(hosts)), "include_block": step.get("include_block", True)
            is not False, "keep_days": keep, "job_tag": tag}


# ---------------------------------------------------------------- the OCI Core Services API (Compute, Block Volume)
def core_endpoint_override(config=None):
    """PEGASUS_OCI_CORE_ENDPOINT, or "oci": {"core_endpoint": ...} in config.json; a localhost Monitoring override
    (the dev stack's stand-in) serves the Core API too."""
    import os
    o = os.environ.get("PEGASUS_OCI_CORE_ENDPOINT") or ((config or {}).get("oci") or {}).get("core_endpoint") or ""
    if o:
        return o.rstrip("/")
    mon = oci_endpoint_override(config)
    return mon if is_local_http(mon) else ""


class OCICore:
    """The Compute and Block Volume calls Pegasus needs (the same REST calls the OCI SDK's ComputeClient and
    BlockstorageClient make), signed by the instance principal."""

    def __init__(self, endpoint, signer, session=None):
        self.endpoint, self.signer, self.s = endpoint, signer, session or requests.Session()
        self.calls, self.last = 0, 0.0

    @classmethod
    def connect(cls, config=None):
        override = core_endpoint_override(config)
        if override and is_local_http(override):
            return cls(override, None)
        try:
            import oci  # noqa: F401  (optional dependency)
            from oci.auth.signers import InstancePrincipalsSecurityTokenSigner
        except ImportError:
            raise OCIError("OCI SDK not installed on the connector: run install.sh --oci (or pip install oci)") from None
        hit = _signed.get(override)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        try:
            signer = InstancePrincipalsSecurityTokenSigner()
        except Exception as e:
            hint = "only works on an OCI compute instance" if "compute instance" in str(e) else str(e)[:150]
            raise OCIError(f"Couldn't sign in as this instance (instance principal): {hint}") from None
        api = cls(override or f"https://iaas.{signer.region}.oraclecloud.com", signer)
        _signed[override] = (time.time(), api)
        return api

    def call(self, method, path, params=None, body=None, need="read instances"):
        """One call. `need` names the IAM permission the call needs, for the not-authorised message."""
        url = self.endpoint + CORE_API + path
        for attempt in range(OCI_RETRIES + 1):
            wait = OCI_PACE - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                r = self.s.request(method, url, params=params, json=body, auth=self.signer, timeout=30)
            except requests.RequestException as e:
                raise OCIError(f"Couldn't reach the OCI API at {self.endpoint}: {e.__class__.__name__}") from None
            if r.status_code == 429 and attempt < OCI_RETRIES:
                time.sleep(min(1.0 * 2 ** attempt, 30))
                continue
            if r.status_code in (401, 403) or (r.status_code == 404 and _code(r) in ("NotAuthorizedOrNotFound", "")):
                raise NotAuthorised(need)
            if r.status_code >= 400:
                raise OCIError(f"OCI said {r.status_code} {_code(r)}: {_message(r)}")
            return r
        raise OCIError("OCI is rate-limiting this tenancy (429); try again in a minute")

    def pages(self, path, params, need="read instances"):
        out, page = [], None
        for _ in range(50):
            q = dict(params, limit=100, **({"page": page} if page else {}))
            r = self.call("GET", path, q, need=need)
            out += [x for x in (r.json() or []) if isinstance(x, dict)]
            page = r.headers.get("opc-next-page")
            if not page:
                break
        return out

    # the SDK's method names, so the calls are easy to check against its documentation
    def list_instances(self, compartment_id):
        return self.pages("/instances", {"compartmentId": compartment_id}, need="read instances")

    def list_boot_volume_attachments(self, availability_domain, compartment_id, instance_id):
        return self.pages("/bootVolumeAttachments", {"availabilityDomain": availability_domain,
                                                     "compartmentId": compartment_id, "instanceId": instance_id},
                          need="read instances")

    def list_volume_attachments(self, compartment_id, instance_id):
        return self.pages("/volumeAttachments", {"compartmentId": compartment_id, "instanceId": instance_id},
                          need="inspect volume-attachments")

    def get_boot_volume(self, boot_volume_id):
        return self.call("GET", f"/bootVolumes/{boot_volume_id}", need="use volumes").json()

    def get_volume(self, volume_id):
        return self.call("GET", f"/volumes/{volume_id}", need="use volumes").json()

    def create_boot_volume_backup(self, details):
        return self.call("POST", "/bootVolumeBackups", body=details, need="manage boot-volume-backups").json()

    def create_volume_backup(self, details):
        return self.call("POST", "/volumeBackups", body=details, need="manage volume-backups").json()

    def get_boot_volume_backup(self, backup_id):
        return self.call("GET", f"/bootVolumeBackups/{backup_id}", need="manage boot-volume-backups").json()

    def get_volume_backup(self, backup_id):
        return self.call("GET", f"/volumeBackups/{backup_id}", need="manage volume-backups").json()

    def list_boot_volume_backups(self, compartment_id, boot_volume_id):
        return self.pages("/bootVolumeBackups", {"compartmentId": compartment_id, "bootVolumeId": boot_volume_id},
                          need="manage boot-volume-backups")

    def list_volume_backups(self, compartment_id, volume_id):
        return self.pages("/volumeBackups", {"compartmentId": compartment_id, "volumeId": volume_id},
                          need="manage volume-backups")

    def delete_boot_volume_backup(self, backup_id):
        self.call("DELETE", f"/bootVolumeBackups/{backup_id}", need="manage boot-volume-backups")

    def delete_volume_backup(self, backup_id):
        self.call("DELETE", f"/volumeBackups/{backup_id}", need="manage volume-backups")


class NotAuthorised(OCIError):
    def __init__(self, need):
        self.need = need
        if need.startswith(("manage", "use volumes")):
            msg = f"Not authorised to back up volumes (OCI needs '{need}'): {POLICY_HINT}"
        else:
            msg = (f"Not authorised: the connector's dynamic group needs '{need} in compartment ...' (OCI answers "
                   "'not authorised' and 'not found' the same way, so also check the compartment OCID)")
        super().__init__(msg)


def _code(r):
    try:
        return str((r.json() or {}).get("code") or "")
    except ValueError:
        return ""


def _message(r):
    try:
        return str((r.json() or {}).get("message") or r.text[:200])
    except ValueError:
        return r.text[:200]


def same_host(display, host):
    """The control plane's rule: case-insensitive, any domain suffix ignored."""
    a, b = str(display or "").strip().lower(), str(host or "").strip().lower()
    return bool(a and b) and (a == b or a.split(".")[0] == b.split(".")[0])


def parse_time(v):
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def stamp(t):
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(t))


# ---------------------------------------------------------------- volumes.backup
def find_volumes(api, inst, include_block):
    """[(kind, volume id, compartment, name, size GB)] attached to an instance: its boot volume, then block volumes."""
    out = []
    for a in api.list_boot_volume_attachments(inst["availabilityDomain"], inst["compartmentId"], inst["id"]):
        if a.get("lifecycleState") in ("ATTACHED", "ATTACHING") and a.get("bootVolumeId"):
            v = api.get_boot_volume(a["bootVolumeId"])
            out.append(("boot", a["bootVolumeId"], v.get("compartmentId") or inst["compartmentId"],
                        v.get("displayName") or f"{inst.get('displayName')} (Boot Volume)", v.get("sizeInGBs")))
    if include_block:
        for a in api.list_volume_attachments(inst["compartmentId"], inst["id"]):
            if a.get("lifecycleState") in ("ATTACHED", "ATTACHING") and a.get("volumeId"):
                v = api.get_volume(a["volumeId"])
                out.append(("block", a["volumeId"], v.get("compartmentId") or inst["compartmentId"],
                            v.get("displayName") or a["volumeId"][-12:], v.get("sizeInGBs")))
    return out


def wait_taken(api, kind, backup, out):
    """Poll until OCI has taken the point-in-time copy (CREATING or later). Returns the backup as OCI last showed it."""
    get = api.get_boot_volume_backup if kind == "boot" else api.get_volume_backup
    deadline = time.time() + WAIT_MAX
    while backup.get("lifecycleState") not in TAKEN + FAILED:
        if time.time() > deadline:
            raise OCIError(f"{backup.get('displayName')} was still {backup.get('lifecycleState')} after "
                           f"{WAIT_MAX / 60:.0f} minutes")
        time.sleep(WAIT_POLL)
        backup = get(backup["id"])
    return backup


def view(host, kind, vol_id, vol_name, b):
    return {"host": host, "volume_kind": kind, "volume_id": vol_id, "volume_name": str(vol_name)[:200],
            "backup_id": b.get("id"), "display_name": b.get("displayName"), "state": b.get("lifecycleState"),
            "size_gb": b.get("sizeInGBs") or b.get("uniqueSizeInGBs"), "created_at": b.get("timeCreated")}


def retention(api, volumes, keep_days, now, keep_ids, out):
    """Delete Pegasus's own backups (freeform tag pegasus=true) of these volumes that are older than keep_days.
    Returns the OCIDs deleted."""
    deleted, cut = [], now - keep_days * 86400
    for kind, vol_id, comp in volumes:
        listing = api.list_boot_volume_backups(comp, vol_id) if kind == "boot" else api.list_volume_backups(comp, vol_id)
        for b in listing:
            tags = b.get("freeformTags") or {}
            t = parse_time(b.get("timeCreated"))
            if str(tags.get("pegasus")).lower() != "true" or b.get("id") in keep_ids or t is None or t >= cut:
                continue
            if b.get("lifecycleState") != "AVAILABLE":
                continue
            (api.delete_boot_volume_backup if kind == "boot" else api.delete_volume_backup)(b["id"])
            deleted.append(b["id"])
            out(f"Deleted {b.get('displayName')} (older than {keep_days} days)\n")
    return deleted


def run_backup(c, ctx, out):
    comp, now = c["compartment_id"], time.time()
    tag = c["job_tag"] or getattr(ctx, "job_id", "") or ""
    backups, errors, deleted, retention_error = [], [], [], None
    try:
        api = OCICore.connect(ctx_config(ctx))
        instances = [i for i in api.list_instances(comp)
                     if i.get("lifecycleState") not in ("TERMINATED", "TERMINATING")]
    except OCIError as e:
        out(f"Volume backups for {comp}: {e}\n")
        return 1, {"compartment_id": comp, "error": str(e), "backups": [], "errors": [], "deleted": []}
    done_volumes, denied = [], False
    for host in c["hosts"]:
        if denied:
            break
        matches = [i for i in instances if same_host(i.get("displayName"), host)]
        if not matches:
            errors.append({"host": host, "error": f"No instance called {host} in the compartment."})
            out(f"{host}: no instance with that name in the compartment\n")
            continue
        inst = sorted(matches, key=lambda i: i.get("lifecycleState") != "RUNNING")[0]
        try:
            vols = find_volumes(api, inst, c["include_block"])
        except OCIError as e:
            errors.append({"host": host, "error": str(e)})
            out(f"{host}: {e}\n")
            denied = isinstance(e, NotAuthorised)
            continue
        if not vols:
            errors.append({"host": host, "error": f"{host} has no attached volumes to back up."})
            continue
        n_block = 0
        for kind, vol_id, vcomp, vname, size in vols:
            if kind == "block":
                n_block += 1
            label = "boot" if kind == "boot" else ("vol" if n_block == 1 else f"vol{n_block}")
            details = {"displayName": f"pegasus-{host}-{label}-{stamp(now)}", "type": "FULL",
                       "freeformTags": {"pegasus": "true", **({"pegasus-job": tag} if tag else {})}}
            try:
                if kind == "boot":
                    b = api.create_boot_volume_backup(dict(details, bootVolumeId=vol_id))
                else:
                    b = api.create_volume_backup(dict(details, volumeId=vol_id))
                out(f"{host}: backing up {vname} ({kind}) as {details['displayName']}\n")
                b = wait_taken(api, kind, b, out)
            except OCIError as e:
                errors.append({"host": host, "volume_kind": kind, "volume_name": vname, "error": str(e)})
                out(f"{host}: {vname}: {e}\n")
                if isinstance(e, NotAuthorised):
                    denied = True                           # the same answer for every other volume
                    break
                continue
            v = view(host, kind, vol_id, vname, b)
            v["size_gb"] = v["size_gb"] or size
            backups.append(v)
            if b.get("lifecycleState") in FAILED:
                errors.append({"host": host, "volume_kind": kind, "volume_name": vname,
                               "error": f"OCI marked the backup of {vname} {b.get('lifecycleState')}."})
                out(f"{host}: {vname}: backup is {b.get('lifecycleState')}\n")
            else:
                out(f"{host}: {vname}: {b.get('lifecycleState')} (OCI has the point-in-time copy)\n")
                done_volumes.append((kind, vol_id, vcomp))
    if done_volumes:
        try:
            deleted = retention(api, done_volumes, c["keep_days"], now, {b["backup_id"] for b in backups}, out)
        except OCIError as e:                               # old backups stay; the new ones are what matters
            retention_error = f"Couldn't delete old backups: {e}"
            out(retention_error + "\n")
    ok = not errors and bool(backups)
    out(f"Volume backups: {len(backups)} taken, {len(errors)} problem(s), {len(deleted)} old backup(s) deleted "
        f"({api.calls} OCI calls)\n")
    data = {"compartment_id": comp, "backups": backups, "errors": errors, "deleted": deleted,
            "retention_error": retention_error}
    if errors:
        data["error"] = errors[0]["error"]
    return (0 if ok else 1), data


# ---------------------------------------------------------------- volumes.list
def run_list(c, ctx, out):
    try:
        api = OCICore.connect(ctx_config(ctx))
    except OCIError as e:
        out(f"Volume backups: {e}\n")
        return 1, {"error": str(e), "backups": []}
    seen, problems = [], []
    for bid in c["backup_ids"]:
        boot = bid.startswith("ocid1.bootvolumebackup.")
        try:
            b = api.get_boot_volume_backup(bid) if boot else api.get_volume_backup(bid)
        except NotAuthorised:
            seen.append({"backup_id": bid, "state": None, "missing": True})
            continue
        except OCIError as e:
            problems.append(str(e))
            continue
        seen.append({"backup_id": bid, "state": b.get("lifecycleState"),
                     "size_gb": b.get("sizeInGBs") or b.get("uniqueSizeInGBs")})
    out(f"Volume backups: read {len(seen)} state(s)\n")
    return (0 if not problems else 1), {"backups": seen, **({"error": problems[0]} if problems else {})}


def run(op, c, ctx, out):
    if op == "volumes.backup":
        return run_backup(c, ctx, out)
    if op == "volumes.list":
        return run_list(c, ctx, out)
    raise OperationError("unhandled operation")
