"""Simulated PeopleSoft servers, standing in for SSH in tests and demos."""
import hashlib
import math
import random
import re
import time


def levels_output(jdk="21.0.5", psu="250705"):
    return (f"PL|pt|8.62.12\nPL|jdk|{jdk}|/u01/pt/jdk\nPL|owner|/u01/pt/jdk|psadm1\n"
            "PL|wlver|14.1.2.0.0|/u01/pt/bea\nPL|owner|/u01/pt/bea|psadm1\n"
            f"PL|wlpatch|37000001|WLS PATCH SET UPDATE 14.1.2.0.{psu}\n")


class FakeServers:
    """Answers psadmin, the levels script, staging copies, the apply launcher and poll, the process check and the
    authorized_keys script, keeping a little state so tests can see the effect."""

    def __init__(self):
        self.user = "opc"
        self.calls = []
        self.state = {}
        self.files = {}          # (host, path) -> sha256
        self.applied = set()     # (host, component) once an apply finished
        self.pending = {}        # host -> component being applied
        self.fail_apply = False
        self.running = []        # process lines host.idle should report
        self.keys = {}           # (host, account) -> set of key bodies
        self.trusted = {"10.0.1.11", "10.0.1.21", "10.0.9.21"}   # host keys already in known_hosts
        self.host_fp = "SHA256:" + "A" * 43
        self.os_updates = False   # yum check-update finds updates (off unless a test turns it on)
        self.os_kernel = True     # the available OS updates include a new kernel (so a reboot is needed)
        self.boot = {}            # host -> boot id; changes when the host reboots
        self.reboot_needed = set()
        self.os_downloaded = set()
        self.free_kb = {}          # mount -> free KB that df reports (default: plenty)
        self.home_kb = 3000000     # what du reports for a home
        self.metrics = {}          # host -> {"cpu", "mem", "load1", "disk": {mount: used %}} to report instead
        self.metrics_down = set()  # hosts whose metrics probe gets no answer

    def run(self, target, command, stdin=None, on_output=None, timeout=900, stdin_path=None):
        self.calls.append((target["host"], command))
        out, code, host = "", 0, target["host"]
        stdin = stdin or ""
        if "PEGASUS_REBOOT_SENT" in command:                         # host.reboot (checked first: it says "shutdown")
            self.boot[host] = "22222222-2222-2222-2222-" + "2" * 12
            self.reboot_needed.discard(host)
            self.rebooted = getattr(self, "rebooted", []) + [host]
            out = "PEGASUS_REBOOT_SENT\n"
        elif "MH|v1" in stdin:                                       # metrics.host
            if host in self.metrics_down:
                out, code = "ssh: connect to host timed out\n", 255
            else:
                out = self.host_metrics(host)
        elif "LOG|file" in stdin:                                    # logs.read
            sub = re.search(r"^SUB=(\S+)$", stdin, re.M).group(1).strip("'")
            pat = re.search(r"^PAT=(\S+)$", stdin, re.M).group(1).strip("'")
            lines = int(re.search(r"^LINES=(\d+)$", stdin, re.M).group(1))
            name = pat.replace("*", "1201")
            path = f"/u01/cfg/{sub.replace('*', 'PIA')}/{name}"
            body = "".join(f"{time.strftime('%H.%M.%S')} PSAPPSRV.{i} (0) [{name}] line {i}\n" for i in range(1, 1501))
            body = "".join(body.splitlines(True)[-lines:])
            out = f"LOG|file|{path}|{len(body)}|2026-12-01T22:00:00Z\n" + body
        elif "hostname" in command and "uptime" in command:
            out = f"{host}\nopc\n 10:00 up 3 days\n"
        elif "sstatus" in command or "-p status" in command or "-w status" in command:
            up = self.state.get(target["domain"], True)
            out = ("BBL  ( IDLE )\nPSAPPSRV ( IDLE )\n" if target["role"] == "app" else "started\n") if up else \
                "is not started\n"
        elif " boot " in command or "-p start" in command or "-w start" in command:
            self.state[target["domain"]] = True
            out = "started\n"
        elif "shutdown" in command or "-p stop" in command:
            self.state[target["domain"]] = False
            out = "stopped\n"
        elif "SPACECHK" in stdin and "-iu psadm9" in command:        # an owner sudo refuses
            out, code = "sudo: unknown user psadm9\nsudo: error initializing audit plugin sudoers_audit\n", 1
        elif "SPACECHK" in stdin:                                    # space.check
            m = re.search(r"for d in (.*?); do \[", stdin)
            out = "SPACECHK\n" + "".join(f"DU|{d}|{self.home_kb}\n" for d in re.findall(r"'?([^' ]+)'?", m.group(1))
                                         if d.startswith("/"))
            out += "ST|104857600\n"
            m = re.search(r"for d in (.*?); do x=", stdin)
            for d in re.findall(r"'?([^' ]+)'?", m.group(1)):
                mount = "/" if d in ("/tmp", "/usr", "/var/cache", "/boot") else "/u01"
                out += f"DF|{d}|{mount}|{self.free_kb.get(mount, 99999000)}\n"
        elif "STAGECHK" in command:                                  # free space before staging
            out = f"STAGECHK\n/dev/sda1 100000000 1000 {self.free_kb.get('/u01', 99999000)} 1% /u01\n"
        elif "test -w" in command:
            out = "PSOK\n"
        elif "cat >" in command and stdin_path:
            dest = re.search(r"mv -f \S+ (\S+) &&", command).group(1).strip("'")
            with open(stdin_path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            self.files[(host, dest)] = digest
            out = f"{digest}  {dest}\n"
        elif "sha256sum" in command and "df -Pk" in command:
            out = "".join(f"{d}  {p}\n" for (h, p), d in self.files.items() if h == host)
            out += "/dev/sda1 100000000 1000 99999000 1% /u01\n"
        elif "ps -u" in command:
            out = "".join(f"{l}\n" for l in self.running)
        elif command.startswith("INNER="):
            out = ("PSH|fsdev01\nPSN|running processes owned by: psadm2\n"
                   "PSD|psadm2|env|/u01/pt/ps_home8.62.12|/u01/cfg|/u01/pt/jdk|\n"
                   "PSD|psadm2|web|peoplesoft||psadm2|yes|/u01/cfg/webserv/peoplesoft\n"
                   "PSD|psadm2|app|FSDEV||psadm2|yes|/u01/cfg/appserv/FSDEV\n"
                   "PSD|psadm2|prcs|PRCSDOM||psadm2|yes|/u01/cfg/appserv/prcs/PRCSDOM\n"
                   "PSD|psadm2|app|FSCOPY||psadm2|no|/u01/cfg/appserv/FSCOPY\n")
        elif "CC|" in stdin:
            if self.state.get(target["domain"], True):
                out, code = f"CC|error|the {target['role']} domain {target['domain']} still has processes running\n", 4
            else:
                self.cleared = getattr(self, "cleared", []) + [(host, target["role"], target["domain"])]
                out = f"CC|cleared|/u01/cfg/{target['role']}/{target['domain']}/CACHE|120|35M\n"
        elif "OS|name" in stdin:                                     # os.check
            out = "OS|name|Oracle Linux Server 8.10\nOS|kernel|5.15.0-200.el8uek.x86_64\nOS|pm|yum\n"
            if (host, "os") in self.applied or not self.os_updates:
                out += "OS|rc|0\n"
            else:
                out += ("OS|rc|100\nOS|pkg|openssl.x86_64|1:1.1.1k-14.el8_10\nOS|pkg|glibc.x86_64|2.28-251.0.3.el8\n"
                        + ("OS|pkg|kernel-uek.x86_64|5.15.0-210.el8uek\n" if self.os_kernel else "")
                        + "OS|sec|ELSA-2026-7001|Important/Sec.\nOS|sec|ELSA-2026-7002|Critical/Sec.\n")
            out += f"OS|reboot|{'yes' if host in self.reboot_needed else 'no'}\n"
        elif "--assumeno" in stdin:                                  # space.check: what yum says the updates need
            root = self.free_kb.get("/", 99999000)
            out = ("OSZ|Total download size: 312 M\nOSZ|Installed size: 1.1 G\n"
                   f"DF|/var/cache/dnf|/|{root}\nDF|/usr|/|{root}\nDF|/boot|/boot|{self.free_kb.get('/boot', 800000)}\n"
                   "BOOTK|120000\nCACHE|/var/cache/dnf\n")
        elif "--downloadonly" in stdin:                              # os.download
            self.os_downloaded.add(host)
            out = "Downloading updates with yum (not installing)\nPEGASUS_DOWNLOADED\n"
        elif "'NEED|yes'" in stdin:                                  # host.reboot: is one needed?
            out = self.boot.setdefault(host, "11111111-1111-1111-1111-" + "1" * 12) + "\n"
            out += "NEED|yes\n" if host in self.reboot_needed else "NEED|no\n"
        elif command == "cat /proc/sys/kernel/random/boot_id":
            out = self.boot.setdefault(host, "11111111-1111-1111-1111-" + "1" * 12) + "\n"
        elif "MODE=" in stdin:
            out = self.access(host, command, stdin)
        elif "PSA|started" in stdin:
            out = "PSA|started|/home/psadm1/pegasus_apply/x\n"
            self.pending[host] = ("os" if "PEGASUS_REBOOT" in stdin else "jdk" if "NEWVER=" in stdin
                                  else "weblogic" if "SPB=" in stdin else "other")
        elif "OFFSET=" in stdin:
            comp = self.pending.pop(host, None)
            if self.fail_apply:
                out = "RC=1\nSIZE=40\nAPPLY FAILED: opatch apply failed\n"
            elif comp == "os":
                self.applied.add((host, "os"))
                if self.os_kernel:
                    self.reboot_needed.add(host)
                out = ("RC=0\nSIZE=40\nRunning: sudo yum -y update\nUpdates installed.\n"
                       + ("PEGASUS_REBOOT|yes\n" if self.os_kernel else "PEGASUS_REBOOT|no\n"))
            else:
                self.applied.add((host, comp))
                out = "RC=0\nSIZE=40\nApplying patch\nAPPLY OK\n"
        elif command.endswith("bash -l -s") and "PL|" in stdin:
            out = levels_output("21.0.8" if (host, "jdk") in self.applied else "21.0.5",
                                "251015" if (host, "weblogic") in self.applied else "250705")
        else:
            out, code = f"unexpected command: {command[:80]}\n", 1
        if on_output:
            on_output(out)
        return code

    def host_metrics(self, host):
        """/proc and df as the probe prints them: numbers that drift with time so charts move, unless a test set
        exact ones in self.metrics."""
        seed = int(hashlib.sha256(host.encode()).hexdigest()[:6], 16)
        t = time.time()
        wave = lambda period, phase: math.sin(t / period + phase + seed % 7)
        m = self.metrics.get(host) or {}
        cpu = m.get("cpu", max(1.0, min(99.0, 35 + 25 * wave(900, 0) + random.uniform(-4, 4))))
        mem = m.get("mem", max(5.0, min(99.0, 60 + 10 * wave(3600, 1) + random.uniform(-1, 1))))
        load = m.get("load1", round(max(0.05, cpu / 25 + random.uniform(-0.2, 0.2)), 2))
        disk = m.get("disk") or {"/u01": 70 + seed % 15 + ((t / 86400) % 1) * 2, "/": 40 + seed % 10}
        busy = int(cpu * 10)
        s1 = [100000, 0, 50000, 800000, 1000, 0, 0, 0]
        s2 = [s1[0] + busy * 7 // 10, 0, s1[2] + busy - busy * 7 // 10, s1[3] + 1000 - busy, s1[4], 0, 0, 0]
        total = 16384000
        # disk activity and network traffic over the probe's one second (bytes, operations), drifting like cpu
        io = m.get("io") or {"read_bps": max(0.0, 900000 + 700000 * wave(600, 2) + random.uniform(-50000, 50000)),
                             "write_bps": max(0.0, 400000 + 300000 * wave(1100, 3) + random.uniform(-30000, 30000)),
                             "read_iops": max(0.0, 40 + 25 * wave(600, 2) + random.uniform(-3, 3)),
                             "write_iops": max(0.0, 20 + 12 * wave(1100, 3) + random.uniform(-2, 2))}
        net = m.get("net") or {"in_bps": max(0.0, 250000 + 200000 * wave(800, 4) + random.uniform(-20000, 20000)),
                               "out_bps": max(0.0, 900000 + 600000 * wave(500, 5) + random.uniform(-40000, 40000))}
        base = int(t) * 1000                     # counters that keep growing between rounds, as real ones do
        d1 = [1000 + base // 7, 200000 + base, 3000 + base // 9, 400000 + base * 2]
        d2 = [d1[0] + int(io["read_iops"]), d1[1] + int(io["read_bps"]) // 512,
              d1[2] + int(io["write_iops"]), d1[3] + int(io["write_bps"]) // 512]
        n1 = {"lo": (5000000 + base * 9, 5000000 + base * 9), "eth0": (10 ** 9 + base * 3, 2 * 10 ** 9 + base * 5),
              "docker0": (base, base), "veth1a2b": (base * 2, base * 2)}
        n2 = {"lo": (n1["lo"][0] + 777777, n1["lo"][1] + 777777),             # loopback and virtual ones are left out
              "eth0": (n1["eth0"][0] + int(net["in_bps"]), n1["eth0"][1] + int(net["out_bps"])),
              "docker0": (base + 55555, base + 55555), "veth1a2b": (base * 2 + 4444, base * 2 + 4444)}
        lines = ["MH|v1", "T1|1000.00", "S1|cpu  " + " ".join(map(str, s1)) + " 0 0",
                 "D1|sda|" + "|".join(map(str, d1)), "D1|sda1|900|180000|2900|390000"]
        lines += [f"N1|{i}|{rx}|{tx}" for i, (rx, tx) in n1.items()]
        lines += ["T2|1001.00", "S2|cpu  " + " ".join(map(str, s2)) + " 0 0",
                  "D2|sda|" + "|".join(map(str, d2)), "D2|sda1|900|180000|2900|390000"]
        lines += [f"N2|{i}|{rx}|{tx}" for i, (rx, tx) in n2.items()]
        lines += [f"M|MemTotal:       {total} kB", f"M|MemAvailable:   {int(total * (1 - mem / 100))} kB",
                 f"L|{load} {load} {load} 2/400 12345", "C|/u01/cfg"]
        for mount, pct in disk.items():
            size = 100000000
            used = int(size * pct / 100)
            lines.append(f"F|{mount}|{mount}|{size}|{used}|{size - used}")
        return "\n".join(lines) + "\n"

    def host_key_status(self, target):
        state = "known" if target["address"] in self.trusted else "unknown"
        return {"state": state, "key_type": "ssh-ed25519", "fingerprint": self.host_fp}

    def trust_host_key(self, target, fingerprint):
        if fingerprint != self.host_fp:
            raise RuntimeError("The server's host key isn't the one you approved.")
        self.trusted.add(target["address"])

    def access(self, host, command, stdin):
        m = re.search(r"sudo -n -iu (\S+)", command)
        account = m.group(1).strip("'") if m else self.user
        mode = re.search(r"^MODE=(\S+)", stdin, re.M).group(1).strip("'")
        body = re.search(r"^BODY=(\S+)", stdin, re.M).group(1).strip("'")
        keys = self.keys.setdefault((host, account), set())
        res = {"check": "PRESENT" if body in keys else "ABSENT",
               "add": "EXISTS" if body in keys else "ADDED",
               "remove": "REMOVED" if body in keys else "NOT_PRESENT"}[mode]
        if mode == "add":
            keys.add(body)
        if mode == "remove":
            keys.discard(body)
        return f"ACCOUNT:{account}\nRESULT:{res}\n"


class FakeOCIMonitoring:
    """A stand-in for the OCI Monitoring API (telemetry.<region>.oraclecloud.com) on localhost: SummarizeMetricsData
    for namespace oci_computeagent and ListAlarmsStatus. Point a connector at it with PEGASUS_OCI_ENDPOINT.

    It also answers the Core Services calls volume backups need (/20160918: instances, boot volume and volume
    attachments, boot volumes and volumes, and create / get / list / delete of boot volume and volume backups). Each
    host is a RUNNING instance with a boot volume and `block_volumes` block volumes. A new backup is REQUEST_RECEIVED,
    CREATING from the first read on, and AVAILABLE `available_after` seconds after it was made."""

    def __init__(self, hosts=(), alarms=None, block_volumes=1, available_after=20.0):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.hosts = list(hosts)          # instance display names it reports metrics for
        self.alarms = alarms if alarms is not None else []
        self.values = {}                  # host -> {OCI metric name: value} to report instead of drifting numbers
        self.deny = False                 # answer 404 NotAuthorizedOrNotFound, as OCI does without a policy
        self.throttle = 0                 # answer 429 this many times first
        self.requests = []
        self.block_volumes = block_volumes
        self.available_after = available_after
        self.deny_backups = False         # 404 NotAuthorizedOrNotFound on backup calls: only the read-only policy
        self.backups = {}                 # backup OCID -> backup as OCI shows it
        self.n = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body, headers=None):
                import json
                data = json.dumps(body).encode() if code != 204 else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def gate(self):
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                fake.requests.append((self.command, urlparse(self.path).path, q))
                if fake.throttle > 0:
                    fake.throttle -= 1
                    self.reply(429, {"code": "TooManyRequests", "message": "slow down"}, {"Retry-After": "0"})
                    return None
                if fake.deny:
                    self.reply(404, {"code": "NotAuthorizedOrNotFound", "message": "Authorization failed"})
                    return None
                return q

            def core(self, q, body=None):
                from urllib.parse import urlparse
                code, out, headers = fake.core(self.command, urlparse(self.path).path[len("/20160918"):], q, body)
                self.reply(code, out, headers)

            def do_DELETE(self):
                q = self.gate()
                if q is not None:
                    self.core(q)

            def do_POST(self):
                import json
                q = self.gate()
                if q is None:
                    return
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path.startswith("/20160918/"):
                    return self.core(q, body)
                if not self.path.startswith("/20180401/metrics/actions/summarizeMetricsData") or \
                        body.get("namespace") != "oci_computeagent":
                    return self.reply(404, {"code": "NotFound", "message": "no such API"})
                name = body["query"].split("[", 1)[0]
                self.reply(200, [fake.series(h, name, q["compartmentId"][0]) for h in fake.hosts])

            def do_GET(self):
                q = self.gate()
                if q is None:
                    return
                if self.path.startswith("/20160918/"):
                    return self.core(q)
                if not self.path.startswith("/20180401/alarms/status"):
                    return self.reply(404, {"code": "NotFound", "message": "no such API"})
                self.reply(200, [dict(a, status="FIRING") for a in fake.alarms])

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def series(self, host, name, compartment):
        seed = int(hashlib.sha256(host.encode()).hexdigest()[:6], 16)
        t = time.time()
        default = {"CpuUtilization": 30 + 20 * math.sin(t / 700 + seed % 5), "MemoryUtilization": 55 + seed % 20,
                   "LoadAverage": 1.0 + (seed % 10) / 10, "DiskBytesRead": 50000 + 30000 * math.sin(t / 500 + seed % 4),
                   "DiskBytesWritten": 120000 + 60000 * math.sin(t / 800 + seed % 5),
                   "DiskIopsRead": 12.0 + 6 * math.sin(t / 400 + seed % 3), "DiskIopsWritten": 30.0,
                   "NetworksBytesIn": 300000 + 150000 * math.sin(t / 650 + seed % 4),
                   "NetworksBytesOut": 1200000 + 500000 * math.sin(t / 900 + seed % 6)}
        v = (self.values.get(host) or {}).get(name, default.get(name, 0))
        stamp = lambda s: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(s))
        return {"namespace": "oci_computeagent", "name": name, "compartmentId": compartment,
                "dimensions": {"resourceDisplayName": host, "resourceId": f"ocid1.instance.oc1.phx.{seed:x}"},
                "aggregatedDatapoints": [{"timestamp": stamp(t - 120), "value": v * 0.9},
                                         {"timestamp": stamp(t - 60), "value": v}]}

    # ---- Core Services (Compute and Block Volume)
    def instance(self, host, compartment):
        seed = int(hashlib.sha256(host.encode()).hexdigest()[:8], 16)
        return {"id": f"ocid1.instance.oc1.phx.{seed:x}", "displayName": host, "compartmentId": compartment,
                "availabilityDomain": "Uocm:PHX-AD-1", "lifecycleState": "RUNNING", "seed": seed}

    def volumes_of(self, host, compartment):
        i = self.instance(host, compartment)
        boot = {"id": f"ocid1.bootvolume.oc1.phx.{i['seed']:x}", "displayName": f"{host} (Boot Volume)",
                "compartmentId": compartment, "sizeInGBs": 50, "instance": i["id"]}
        blocks = [{"id": f"ocid1.volume.oc1.phx.{i['seed']:x}{k}", "displayName": f"{host}-u01" + (f"-{k}" if k else ""),
                   "compartmentId": compartment, "sizeInGBs": 200, "instance": i["id"]}
                  for k in range(self.block_volumes)]
        return boot, blocks

    def core(self, method, path, q, body):
        one = lambda k: (q.get(k) or [None])[0]                 # noqa: E731
        comp = one("compartmentId") or "ocid1.compartment.oc1..aaaaaaaadevstack"
        hosts = self.hosts
        state = lambda b: self.state(b)                         # noqa: E731
        backup_path = re.match(r"^/(bootVolumeBackups|volumeBackups)(?:/([^/]+))?$", path)
        if backup_path and self.deny_backups:
            return 404, {"code": "NotAuthorizedOrNotFound", "message": "Authorization failed or requested resource "
                                                                      "not found."}, {}
        if path == "/instances" and method == "GET":
            return 200, [{k: v for k, v in self.instance(h, comp).items() if k != "seed"} for h in hosts], {}
        if path == "/bootVolumeAttachments" and method == "GET":
            assert one("availabilityDomain"), "ListBootVolumeAttachments needs availabilityDomain"
            out = []
            for h in hosts:
                boot, _ = self.volumes_of(h, comp)
                if boot["instance"] == one("instanceId"):
                    out.append({"id": "ocid1.bootvolumeattachment." + boot["id"][-8:], "bootVolumeId": boot["id"],
                                "instanceId": boot["instance"], "lifecycleState": "ATTACHED"})
            return 200, out, {}
        if path == "/volumeAttachments" and method == "GET":
            out = []
            for h in hosts:
                _, blocks = self.volumes_of(h, comp)
                out += [{"id": "ocid1.volumeattachment." + v["id"][-8:], "volumeId": v["id"], "instanceId": v["instance"],
                         "lifecycleState": "ATTACHED", "attachmentType": "iscsi"} for v in blocks
                        if v["instance"] == one("instanceId")]
            return 200, out, {}
        m = re.match(r"^/(bootVolumes|volumes)/([^/]+)$", path)
        if m and method == "GET":
            for h in hosts:
                boot, blocks = self.volumes_of(h, comp)
                for v in [boot] + blocks:
                    if v["id"] == m.group(2):
                        return 200, {k: x for k, x in v.items() if k != "instance"}, {}
            return 404, {"code": "NotAuthorizedOrNotFound", "message": "not found"}, {}
        if backup_path:
            kind, bid = backup_path.groups()
            vol_key = "bootVolumeId" if kind == "bootVolumeBackups" else "volumeId"
            if method == "POST":
                assert body.get("type") == "FULL" and body.get(vol_key), body
                self.n += 1
                prefix = "bootvolumebackup" if kind == "bootVolumeBackups" else "volumebackup"
                b = {"id": f"ocid1.{prefix}.oc1.phx.aaaa{self.n:04d}", "displayName": body.get("displayName"),
                     vol_key: body[vol_key], "compartmentId": comp, "type": "FULL",
                     "freeformTags": body.get("freeformTags") or {}, "lifecycleState": "REQUEST_RECEIVED",
                     "timeCreated": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "made": time.time(),
                     "sizeInGBs": 50 if kind == "bootVolumeBackups" else 200}
                self.backups[b["id"]] = b
                return 200, self.public(b), {}
            if method == "GET" and bid:
                b = self.backups.get(bid)
                if not b:
                    return 404, {"code": "NotAuthorizedOrNotFound", "message": "not found"}, {}
                state(b)
                return 200, self.public(b), {}
            if method == "GET":
                out = [self.public(state(b)) for b in self.backups.values() if vol_key in b and
                       (not one(vol_key) or b[vol_key] == one(vol_key))]
                return 200, out, {}
            if method == "DELETE" and bid in self.backups:
                self.backups[bid]["lifecycleState"] = "TERMINATED"
                return 204, {}, {}
        return 404, {"code": "NotFound", "message": f"no such API {method} {path}"}, {}

    def state(self, b):
        if b["lifecycleState"] == "REQUEST_RECEIVED":
            b["lifecycleState"] = "CREATING"
        elif b["lifecycleState"] == "CREATING" and time.time() - b["made"] >= self.available_after:
            b["lifecycleState"] = "AVAILABLE"
        return b

    @staticmethod
    def public(b):
        return {k: v for k, v in b.items() if k != "made"}

    def close(self):
        self.server.shutdown()
