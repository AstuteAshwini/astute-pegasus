#!/usr/bin/env bash
# Install the Pegasus connector's Python dependencies into a virtual environment next to this script.
#
#   ./install.sh            requests, paramiko, cryptography (everything the connector needs)
#   ./install.sh --oci      also the OCI Python SDK, for OCI Monitoring metrics and alarms, and print the dynamic
#                           group and the read-only IAM policy to create in the OCI Console (plus the optional
#                           policy for volume backups)
#
# Options:
#   --venv DIR              where to create the virtual environment (default: ./venv next to this script)
#   --compartment NAME      the compartment the PeopleSoft instances are in, used in the printed policy
#   --group NAME            the dynamic group name used in the printed policy (default: pegasus-connector)
#
# Then register and run the connector with the virtual environment's python, e.g.
#   ./venv/bin/python -m pegasus_connector register --url https://<control plane> --token <token> --ssh-user opc --ssh-key ~/.ssh/pegasus
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$HERE/venv"
OCI=0
COMPARTMENT="<compartment name>"
GROUP="pegasus-connector"
while [ $# -gt 0 ]; do
  case "$1" in
    --oci) OCI=1 ;;
    --venv) VENV="$2"; shift ;;
    --compartment) COMPARTMENT="$2"; shift ;;
    --group) GROUP="$2"; shift ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 is needed (3.9 or newer)." >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || { echo "python3 is too old: 3.9 or newer is needed." >&2; exit 1; }

if [ ! -x "$VENV/bin/python" ]; then
  echo "Creating a virtual environment in $VENV"
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -r "$HERE/requirements.txt"
echo "Installed the connector's dependencies."

if [ "$OCI" = 1 ]; then
  "$VENV/bin/python" -m pip install --quiet oci
  "$VENV/bin/python" -c 'import oci; print("Installed the OCI Python SDK", oci.__version__)'
  INSTANCE="$(curl -s -m 3 -H 'Authorization: Bearer Oracle' http://169.254.169.254/opc/v2/instance/id 2>/dev/null || true)"
  case "$INSTANCE" in ocid1.instance.*) ;; *) INSTANCE="<this connector instance's OCID>" ;; esac
  cat <<EOF

OCI Monitoring: the connector signs in as this instance (an instance principal), so no API keys are stored.
Create these in the OCI Console (Identity & Security), then set each environment's compartment OCID in Pegasus
(Settings, OCI Monitoring) and press Test.

1. Dynamic group "$GROUP" with the matching rule:

   ALL {instance.id = '$INSTANCE'}

2. Policy (read-only) in the tenancy or the compartment's parent:

   Allow dynamic-group $GROUP to read metrics in compartment $COMPARTMENT
   Allow dynamic-group $GROUP to read alarms in compartment $COMPARTMENT
   Allow dynamic-group $GROUP to read instances in compartment $COMPARTMENT

Nothing here lets Pegasus change anything in OCI. Full guide: docs/monitoring/CUSTOMER_OCI_SETUP.md

3. Optional, only if you want Pegasus to back up the servers' boot and block volumes (off by default; it creates
   FULL backups tagged pegasus=true and deletes only those once they're past the retention you choose):

   Allow dynamic-group $GROUP to use volumes in compartment $COMPARTMENT
   Allow dynamic-group $GROUP to manage boot-volume-backups in compartment $COMPARTMENT
   Allow dynamic-group $GROUP to manage volume-backups in compartment $COMPARTMENT
   Allow dynamic-group $GROUP to inspect volume-attachments in compartment $COMPARTMENT

   See "Volume backups (optional)" in the guide.
EOF
fi
