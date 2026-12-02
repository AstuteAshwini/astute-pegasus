# OCI Monitoring for Pegasus: customer setup

Pegasus shows CPU, memory, load and disk for every PeopleSoft server without any OCI setup: the Pegasus connector
reads them over SSH. If your servers run on Oracle Cloud Infrastructure (OCI), you can also let the connector read
**OCI Monitoring**, so Pegasus uses OCI's own CPU and memory figures and shows your **OCI alarms** that are firing.

This guide is for the client's OCI administrator. It takes about 15 minutes.

## What Pegasus will and won't do

* The connector, which runs in your tenancy, reads metrics and alarm states from the OCI Monitoring API. Nothing in
  OCI is changed, and Pegasus (the hosted service) never gets OCI credentials: the connector signs in as its own
  compute instance (an *instance principal*), so there are no API keys to create, store or rotate.
* It makes one query per metric per compartment each minute (7 metrics, plus one call for alarms), well below OCI's
  limit of 10 requests a second per tenancy, and backs off if OCI asks it to.
* Metrics read (namespace `oci_computeagent`): `CpuUtilization`, `MemoryUtilization`, `LoadAverage`,
  `DiskBytesRead`, `DiskBytesWritten`, `DiskIopsRead`, `DiskIopsWritten`. Alarms: those in state FIRING.
* Disk *use* (how full `/u01` is) always comes from the connector over SSH; OCI doesn't report it.

## 1. Install the OCI SDK on the connector

On the connector's machine, from the connector folder:

```bash
./install.sh --oci --compartment <your compartment name>
```

This installs the OCI Python SDK into the connector's virtual environment and prints the two things below with your
connector instance's OCID filled in. Restart the connector afterwards (stop it and start
`./venv/bin/python -m pegasus_connector run` again, or restart its service if you run it as one). Pegasus then shows the OCI SDK as installed for the connector under
Monitoring, Data source.

The connector must be version 0.11.0 or newer. Pegasus shows **Update connector** if it isn't.

## 2. Create a dynamic group for the connector

OCI Console, **Identity & Security, Domains, (your domain), Dynamic groups, Create dynamic group**:

* Name: `pegasus-connector`
* Matching rule (the connector instance only):

```
ALL {instance.id = 'ocid1.instance.oc1.<region>.<connector instance>'}
```

Find the OCID on the instance's page in the Console, or on the connector machine with
`curl -s -H 'Authorization: Bearer Oracle' http://169.254.169.254/opc/v2/instance/id`.

## 3. Create a read-only policy

**Identity & Security, Policies, Create policy**, in the compartment that contains the PeopleSoft instances' compartment
(or the root compartment):

```
Allow dynamic-group pegasus-connector to read metrics in compartment <compartment name>
Allow dynamic-group pegasus-connector to read alarms in compartment <compartment name>
Allow dynamic-group pegasus-connector to read instances in compartment <compartment name>
```

If your identity domain isn't the default one, write the group as `'<domain name>'/'pegasus-connector'`. Repeat the
three lines for each compartment that holds PeopleSoft servers. `read` is OCI's lowest level that can see these;
nothing here can create, change or delete anything.

New policies can take a minute or two to apply.

## 4. Tell Pegasus which compartment each environment is in

In Pegasus, **Settings, OCI Monitoring**: for each environment, paste the compartment's OCID
(`ocid1.compartment.oc1..…`, from **Identity, Compartments**) and press **Test OCI access**.

* **Read 14 metrics** (or similar): working. Data from OCI appears within a minute, and hosts show OCI as their source.
* **Not authorised: check the IAM policy**: the dynamic group's matching rule or the policy isn't right yet (or hasn't
  applied yet). OCI answers "not authorised" and "not found" the same way, so also check the compartment OCID.
* **OCI SDK not installed on the connector**: run step 1 on the connector that's online for this client.
* **Couldn't sign in as this instance**: the connector isn't running on an OCI compute instance; OCI metrics need
  the connector inside OCI. SSH metrics still work.

Only operators and admins can change these settings; every change and test is in the activity log.

## How OCI data is matched to your servers

OCI names metrics by the instance's display name. Pegasus matches it to the server names in its inventory, ignoring
case and any domain suffix (`HRPRDAPP01.sub.vcn.oraclevcn.com` matches `hrprdapp01`). If an instance's display name
is different from its host name, rename the instance in OCI or the server in Pegasus so they match; until then that
server simply keeps its SSH figures.

## Alarms

Pegasus raises its own alarms from the thresholds in **Settings, Alarm rules** (CPU, memory, disk), whatever the
source. OCI alarms that are FIRING in a configured compartment also appear in Pegasus's alarm list, marked OCI, and
clear when OCI stops firing them. Acknowledging one in Pegasus doesn't change it in OCI.

## Volume backups (optional)

Pegasus can also take **full backups of the boot volume and attached block volumes** of your OCI PeopleSoft servers,
on a button (Pegasus, the environment's Backups panel) and, if you switch it on, automatically as the first step of
every OS or middleware patch window. This is off by default and is the only Pegasus feature that changes anything in
OCI, so it needs its own policy on top of the read-only one above. Without it, backups fail with
"Not authorised to back up volumes" and nothing else is affected.

What the connector does, and nothing more:

* Finds each server's instance in the environment's compartment (by display name, as for metrics), its boot volume
  attachment and (unless switched off) its block volume attachments.
* Creates a **FULL** boot volume backup / volume backup of each, named `pegasus-<server>-boot-<time>` or
  `pegasus-<server>-vol-<time>`, with the freeform tags `pegasus=true` and `pegasus-job=<Pegasus job id>`, and waits
  until OCI reports it `CREATING` (the point-in-time copy exists; the upload then finishes in the background). A
  patch window only starts once every backup has reached that point, and stops if one fails.
* Deletes **only its own** backups (tag `pegasus=true`) of the volumes it has just backed up once they are older
  than the number of days you choose (1 to 90, default 14).
* Never restores, changes, detaches or deletes a volume. Restores are done by you in the OCI Console from the
  backup Pegasus lists.

Add these statements to the policy (same dynamic group, same compartments as above):

```
Allow dynamic-group pegasus-connector to use volumes in compartment <compartment name>
Allow dynamic-group pegasus-connector to manage boot-volume-backups in compartment <compartment name>
Allow dynamic-group pegasus-connector to manage volume-backups in compartment <compartment name>
Allow dynamic-group pegasus-connector to inspect volume-attachments in compartment <compartment name>
```

`read instances` from step 3 is still needed (finding the instances and their boot volume attachments). Why each one:

| Statement | Needed for |
|---|---|
| `use volumes` | `CreateBootVolumeBackup` and `CreateVolumeBackup` need `use` on the source volume (`GetBootVolume`, `GetVolume` need `inspect`). `use` can't create, delete or move volumes. |
| `manage boot-volume-backups` | create, read, list and delete boot volume backups (`BOOT_VOLUME_BACKUP_CREATE`, `..._DELETE`) |
| `manage volume-backups` | the same for block volume backups (`VOLUME_BACKUP_CREATE`, `..._DELETE`) |
| `inspect volume-attachments` | `ListVolumeAttachments`, to find the block volumes attached to each server |

If the backups are kept in a different compartment from the volumes, grant the two `manage ...-backups` lines in
that compartment as well. If you never want Pegasus to delete a backup, add
`where request.permission != 'BOOT_VOLUME_BACKUP_DELETE'` (and `'VOLUME_BACKUP_DELETE'` on the volume-backups line);
backups are then still taken, and Pegasus notes in the job that it couldn't delete the old ones. Leave out
`inspect volume-attachments` (and switch off "include block volumes" in Pegasus) to back up boot volumes only.

The connector must be version 0.14.0 or newer, with the OCI SDK installed (`install.sh --oci`), and a connector
whose local policy is `read_only` or `paused` refuses backups. Every backup run, settings change and deletion is in
Pegasus's activity log and in the job's console. Backups are billed by OCI as Block Volume backup storage.

## Removing it

Clear the compartment in Pegasus (Settings), then delete the policy and the dynamic group in OCI. Backups Pegasus
made stay in OCI until you delete them (filter by the tag `pegasus=true`).
