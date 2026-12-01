# Pegasus connector

Runs inside a client's network, next to their PeopleSoft servers. It only makes **outbound HTTPS** calls to the
Pegasus control plane, asks for work, runs it over SSH on the client's servers, and streams the output back.
Nothing connects to it, and the SSH key it uses never leaves the machine it runs on.

## What it will and won't do

* It runs only **named operations**, listed in `operations.py`: connection test, psadmin status/start/stop,
  patch levels, finding PeopleSoft domains on a server (`discover`) and trusting a server's host key after an operator
  compared its fingerprint (`hostkey.trust`), the latest-release lookup (`catalog`), patch download and staging, a check that no WebLogic or
  Tuxedo process is running, patch apply, SSH key check/add/remove, and monitoring reads (host metrics from `/proc`
  and `df`, OCI Monitoring metrics and firing alarms, and the last lines of a fixed list of PeopleSoft logs under
  `PS_CFG_HOME`, in `monitoring.py`). Commands and scripts (including the apply
  scripts, in `patching.py`) are built here from fixed templates; every value is validated and shell-quoted.
  Nothing sent by the control plane is ever run as a shell command.
* Every job must carry a valid **signature** from the control plane's key (learned once, at registration), be
  addressed to this connector, and be inside its validity window. Replayed jobs are refused.
* **Local policy** (`policy.json` next to `config.json`) lets the client restrict it further, and the control
  plane can't override it:

```json
{ "read_only": true, "blocked_hosts": ["hrprddb01"], "allowed_hosts": [], "paused": false }
```

`read_only` allows only checks (ping, status, patch levels, scanning for domains, latest-release lookup, the process
check, SSH key checks, and the monitoring reads). `paused` refuses everything (a kill switch that keeps the connector online). `allowed_operations` limits it
to a list. Stopping the service cuts Pegasus off completely.

## Identity: its own key and a certificate

At registration the connector creates its own Ed25519 key, and Pegasus issues a certificate for it (valid 90 days).
The key stays in `config.json` (readable only by its owner) and never leaves the machine: every request the connector
makes is signed with it, with a timestamp and a one-off nonce, so nothing secret travels over the wire and a captured
request can't be replayed or altered. About once a month the connector creates a fresh key and renews its
certificate by itself. Removing the connector in Pegasus revokes its certificate at once.

This works through any HTTPS proxy, load balancer or Cloudflare tunnel, unlike TLS client certificates.

A connector registered before certificates existed (a shared secret in `config.json`) switches over on its own: the
first time the new code starts, it asks for a certificate, and the shared secret stops working. Nothing to do but
update the code and restart it.

If a connector is offline for more than 90 days its certificate expires, and it has to be registered again with a new
token.

## Updates

Pegasus can update the connector, with these safeguards:

* **Only Astute-signed releases.** A release must be signed by a key listed in `pegasus_connector/release_keys.py`,
  which is part of the connector's own code. The control plane hands out releases but can't sign one, so even a
  compromised control plane can't run new code here.
* **Checked twice.** The connector checks the signature, that the release is newer, every file's SHA-256 and that the
  bundle holds exactly the signed files. Each start checks the installed files again; an edited file means that
  version isn't used.
* **Never in the middle of a job.** It waits until nothing is running, and takes no new work meanwhile.
* **Rollback.** Updates go into `versions/<version>/` next to `config.json`; the code you installed is never changed.
  `run` starts the newest verified version as a child process; if that version stops before it ever reaches Pegasus,
  it's marked bad and the connector goes back to the previous one.
* **The client decides.** `"auto_update": false` in `policy.json` refuses every update. In Pegasus, each client is on
  manual updates (an admin clicks **Update**) or automatic ones.

A release that needs a Python package this machine doesn't have is refused with the `pip install` to run. Updating
the code by hand (`git pull`) still works: if it's newer than anything installed, it runs.

## Oracle Support account (for patching)

All downloads (the JDK included) and the WebLogic/Tuxedo/Database client lookups use the client's own Oracle Support
account, saved only on this machine (`oracle.json` next to `config.json`, readable only by its owner):

```bash
python3 -m pegasus_connector oracle-login --user name@client.com          # asks for the password
python3 -m pegasus_connector jdk-find 21.0.13.0.2                        # check the JDK search, no download
python3 -m pegasus_connector jdk-patch 21.0.13 <patch number>           # only if the JDK search on Oracle Support fails
python3 -m pegasus_connector oracle-login --forget
```

**OS updates** run the same command the team runs by hand, `yum update`, as the connector's SSH user (e.g. opc) with
sudo. That user needs passwordless sudo for `yum`, `needs-restarting` and `systemctl reboot`. Pegasus checks for
updates with `yum check-update` (read-only), can download them ahead of the window with `yum update --downloadonly`,
installs them in the same maintenance window as the middleware patches, and reboots a server only when Linux reports
it's needed (after all updates, before PeopleSoft starts again).

Downloaded patches are kept in `cache/` next to `config.json` (set `PEGASUS_CACHE` to put them elsewhere) and
copied to the servers over SSH. The connector needs outbound HTTPS to `updates.oracle.com`, `login.oracle.com` and
`java.oraclecloud.com` for this. A patch zip copied into `cache/<patch number>/` by hand is used as is.

## Install and register (Python on Linux or Windows)

On Linux, `./install.sh` creates a virtual environment (`./venv`) with everything the connector needs;
`./install.sh --oci` also installs the OCI Python SDK for OCI Monitoring and prints the dynamic group and read-only
policy to create (see `docs/monitoring/CUSTOMER_OCI_SETUP.md`). Or by hand:

```bash
python3 -m pip install -r requirements.txt
python3 -m pegasus_connector register --url https://<control plane> --token <one-time token> \
        --ssh-user opc --ssh-key /home/opc/.ssh/id_rsa
python3 -m pegasus_connector run          # foreground; runs the newest verified update; a service comes in milestone 3
python3 -m pegasus_connector oracle-login --user name@client.com
python3 -m pegasus_connector status
```

The token comes from **Add connector** in Pegasus. It works once and expires after 24 hours. `register` creates the
connector's key, gets its certificate, and prints the control plane's signing key fingerprint; check it matches the
one Pegasus shows. `status` shows the certificate's expiry, the release keys it trusts and the installed updates. Configuration is written to
`/etc/pegasus-connector/config.json` (root), `~/.pegasus-connector/config.json` (other users) or
`%ProgramData%\PegasusConnector\config.json` (Windows), readable only by the owner. If the SSH key has a
passphrase, set `PEGASUS_SSH_PASSPHRASE`.

The connector needs outbound HTTPS to the control plane, and SSH (22) to the PeopleSoft servers. The servers'
host keys must already be in the connector user's `known_hosts`.

Any SSH user works (`opc` on OCI, or a dedicated account the client creates). If the PeopleSoft owner (`os_user`,
e.g. psadm2) differs from the SSH user, commands run with `sudo -n -iu <os_user>`, so the SSH user needs a
passwordless sudo rule for it. The complete rule set, for a dedicated user named `pegasus`:

```
# /etc/sudoers.d/pegasus  (check with: visudo -cf /etc/sudoers.d/pegasus)
Defaults:pegasus !requiretty
pegasus ALL=(psadm1,psadm2) NOPASSWD: ALL                     # run psadmin and patches as the PeopleSoft owners
# OS patching only; leave these out if Pegasus shouldn't patch Linux
pegasus ALL=(root) NOPASSWD: /usr/bin/yum, /usr/bin/dnf, /usr/bin/needs-restarting, \
                             /usr/bin/systemctl --no-block reboot, /usr/sbin/shutdown -r now
```

Create the staging folder once, owned by the PeopleSoft owner, and Pegasus needs no other root rights for staging. Patches are applied as the owner of
each home (e.g. psadm1 for the JDK and WebLogic), and SSH keys are added for the account you choose, the same way.

The connector runs up to 4 jobs at once (`PEGASUS_WORKERS`), so a status check doesn't wait behind a long download.
Pegasus still allows only one job per environment at a time.

## Monitoring

Every minute Pegasus asks the connector for each server's CPU, memory, load and disk use. The probe is read-only and
runs as the SSH user; only `PS_CFG_HOME` is looked up as the PeopleSoft owner (at most every 6 hours per server).
With the OCI SDK installed (`install.sh --oci`) and a compartment set for an environment in Pegasus, the connector
also reads that compartment's instance metrics and firing alarms from the OCI Monitoring API, signed as its own
instance (no keys stored); without the SDK those reads fail with "OCI SDK not installed" and everything else carries
on. `PEGASUS_OCI_ENDPOINT` (or `"oci": {"endpoint": ...}` in `config.json`) points it at another Monitoring endpoint;
plain `http://` is accepted only for localhost (the dev stack's stand-in).
