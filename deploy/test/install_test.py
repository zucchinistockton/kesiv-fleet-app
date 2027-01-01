#!/usr/bin/env python3
"""Test an installed release end to end, including the loss of the server.

    sudo deploy/install.sh && sudo python3 deploy/test/install_test.py <unpacked release>

For throwaway machines only: it creates an owner, then deletes the database and the vault key.
Refuses to run where an owner already exists. Standard library only.
"""

import base64
import hashlib
import hmac
import http.cookiejar
import json
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request

RELEASE = sys.argv[1]
API = "http://127.0.0.1:8000/api/v1"
VALUE = "S3cret-of-the-install-test"
PASSWORD = "correct horse battery"


def run(*cmd: str, stdin: str = "", ok: bool = True) -> str:
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=240)
    if ok and p.returncode:
        sys.exit(f"FAILED: {' '.join(cmd)}\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    return p.stdout + p.stderr


def sql(query: str, database: str = "kesiv_fleet") -> str:
    return run("runuser", "-u", "postgres", "--", "psql", "-qXAt", "-d", database, "-c", query).strip()


class Browser:
    def __init__(self) -> None:
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def __call__(self, method: str, path: str, body: object = None, want: int = 200) -> dict:
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Requested-With": "fetch", "Content-Type": "application/json"}
        request = urllib.request.Request(API + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=20) as r:
                status, text = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read()
        assert status == want, f"{method} {path}: {status} {text[:300]!r}"
        return json.loads(text) if text else {}


def totp(secret: str) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[at : at + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def sign_up(*flags: str) -> tuple[Browser, dict]:
    token = re.search(r"/setup#(\S+)", run("fleetctl", "setup-link", *flags))[1]
    web = Browser()
    secret = web("POST", "/setup/begin", {"token": token})["totp_secret"]
    kept = web("POST", "/setup/finish", {
        "token": token, "email": "owner@example.com", "password": PASSWORD, "code": totp(secret),
        "timezone": "UTC", "language": "en"})  # fmt: skip
    return web, kept


def step(text: str) -> None:
    print("ok  ", text, flush=True)


if sql("SELECT count(*) FROM users") != "0":
    sys.exit("An owner exists here. This test deletes data and only runs on a throwaway machine.")

web, kept = sign_up()
step("the setup link creates the owner")
server = web("POST", "/servers", {"alias": "la-1", "ips": [{"ip": "198.51.100.10"}]}, 201)["id"]
new = {"label": "root password", "kind": "password", "value": VALUE}
secret = web("POST", f"/servers/{server}/secrets", new, 201)["id"]
assert web("POST", f"/secrets/{secret}/reveal", {"purpose": "show"})["value"] == VALUE
step("a credential is stored and shown")

page = urllib.request.urlopen("http://127.0.0.1:8000/servers", timeout=5).read().decode()
assert "<script" in page
step("the console is served")

sockets = run("ss", "-Hltnp")
assert not re.search(r":5432\b", sockets) and "127.0.0.1:8000" in sockets, sockets
assert not re.search(r"(0\.0\.0\.0|\*|\[::\]):8000", sockets), sockets
step("PostgreSQL has no network port and the app listens on loopback only")

pid = run("systemctl", "show", "-P", "MainPID", "kesiv-fleet").strip()
assert run("stat", "-c", "%U %a", "/etc/kesiv-fleet/vault_identity").strip() == "root 600"
assert run("stat", "-c", "%U", f"/proc/{pid}").strip() == "fleet_app"
assert "denied" in run("runuser", "-u", "fleet_app", "--", "cat", "/etc/kesiv-fleet/vault_identity", ok=False)
step("the app runs unprivileged and cannot read the key file")

run("fleetctl", "backup")
backup = run("sh", "-c", "ls /var/backups/kesiv-fleet/*.age | tail -1").strip()
raw = open(backup, "rb").read()
assert raw.startswith(b"age-encryption.org/v1") and raw.count(b"\n-> X25519") == 2, "two keys expected"
assert "can be restored" in run("fleetctl", "restore", backup, "--check")
step("a backup is encrypted to both keys and restores")

assert run("fleetctl", "jobs")
web("GET", "/dashboard")
codes = [p["code"] for p in web("GET", "/dashboard")["problems"]]
assert codes == ["reminders_off", "offsite_off"], codes
step("jobs and backups report to the dashboard")

for unit in ("kesiv-fleet", "kesiv-fleet-jobs", "kesiv-fleet-backup", "kesiv-fleet-offsite"):
    assert run("systemctl", "show", "-P", "NoNewPrivileges", unit).strip() == "yes", unit
step("the sandbox is on, although the image switches it off")

# A second machine, played by an SSH server on another port of this one.
run("sh", "-c", "mkdir -p /run/sshd /root/.ssh /root/second && chmod 700 /root/.ssh")
run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/root/second/host")
run("/usr/sbin/sshd", "-f", "/dev/null", "-p", "2299", "-o", "ListenAddress=127.0.0.1",
    "-h", "/root/second/host", "-o", "PidFile=/root/second/pid",
    "-o", "AuthorizedKeysFile=/root/second/keys", "-o", "StrictModes=no")  # fmt: skip
told = run("fleetctl", "offsite", "root@127.0.0.1", "2299")
line = next(x for x in told.splitlines() if x.startswith("restrict,command="))
with open("/root/second/keys", "w") as f:
    f.write(line + "\n")
run("fleetctl", "backup")
for _ in range(60):
    if "offsite_off" not in [p["code"] for p in web("GET", "/dashboard")["problems"]]:
        break
    time.sleep(0.5)
else:
    sys.exit(run("journalctl", "-u", "kesiv-fleet-offsite", "--no-pager"))
copy = run("sh", "-c", "ls /root/backups/kesiv-fleet/*.age | tail -1").strip()
assert "can be restored" in run("fleetctl", "restore", copy, "--check")
step("every backup is copied to a second machine, and that copy restores")
before = run("sha256sum", copy)
asked = run("ssh", "-i", "/etc/kesiv-fleet/offsite_key", "-p", "2299", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "root@127.0.0.1", "cat /etc/shadow", ok=False)  # fmt: skip
assert "root:" not in asked, asked
assert run("sha256sum", copy) == before
step("the key for the second machine cannot run a command there")

web("PUT", f"/servers/{server}", {"alias": "renamed", "ips": []}, 204)
run("fleetctl", "restore", backup)
assert web("GET", f"/servers/{server}")["alias"] == "la-1"
step("restore brings back the older state, and the session still works")

run(f"{RELEASE}/deploy/install.sh")
assert "1 credentials open, 0 do not" in run("fleetctl", "vault-check")
step("installing again keeps the key and the data")

run("mv", "/etc/kesiv-fleet/vault_identity", "/root/key")
assert "vault_identity is missing" in run(f"{RELEASE}/deploy/install.sh", ok=False)
assert "vault_identity" not in run("sh", "-c", "ls /etc/kesiv-fleet").split()
run("mv", "/root/key", "/etc/kesiv-fleet/vault_identity")
step("a lost key is reported, not silently replaced")

# A server connects. Here it is this machine itself, with the Incus that CI installed.
run("fleetctl", "agent-port", "open", "127.0.0.1:8443")
run("sh", "-c", f"{RELEASE}/deploy/healthy.sh")
for _ in range(60):
    if run("systemctl", "is-active", "kesiv-fleet-agents", ok=False).strip() == "active" and \
            "8443" in run("ss", "-ltnH"):
        break
    time.sleep(0.5)
command = web("POST", f"/servers/{server}/node", {}, 201)["command"]
run("sh", "-c", command)
for _ in range(60):
    node = web("GET", f"/servers/{server}/node")["node"]
    if node["state"] == "online":
        break
    time.sleep(0.5)
assert node["state"] == "online", run("journalctl", "-u", "kesiv-agent", "-n", "30", "--no-pager")
assert [(c["name"], c["seen"]["state"]) for c in node["containers"]] == [("ct-1", "running")], node
agent = run("systemctl", "show", "-P", "MainPID", "kesiv-agent").strip()
assert f"pid={agent}," not in run("ss", "-lntup"), "the agent must not listen"
step("a server connects with the printed command and shows its container; the agent opens no port")

# Its container knocks at addresses that nobody has. The packets end on this machine.
assert not node["facts"]["gaps"], node["facts"]["gaps"]
web("POST", f"/servers/{server}/containers", {"name": "ct-1"}, 201)
knock = "for i in $(seq 1 100); do nc -w 1 203.0.113.$i 8080 </dev/null >/dev/null 2>&1 & done; wait; exit 0"
began, cases = time.time(), []
while not cases and time.time() - began < 150:
    run("incus", "exec", "ct-1", "--", "sh", "-c", knock)
    cases = [c for c in web("GET", "/abuse/cases") if c["rule"] == "scan_hosts"]
    time.sleep(5)
assert cases and cases[0]["name"] == "ct-1" and cases[0]["port"] == 8080, cases
assert time.time() - began < 120, "an alert must come within two minutes"
assert run("incus", "list", "-f", "csv", "-c", "s", "ct-1").strip() == "RUNNING", "nothing may be stopped"
memory = int(run("systemctl", "show", "-P", "MemoryPeak", "kesiv-agent")) // 2**20
step(f"a port scan opens a case after {time.time() - began:.0f} s; the agent needed {memory} MiB at most")

# Changing a container: first the server has to allow it, then every order goes the whole way.
HERE = f"/servers/{server}/instances/ct-1"
sql("UPDATE sessions SET stepup_until = now() + interval '10 minutes'")


def until(what: str, check) -> dict:
    for _ in range(180):
        page = web("GET", HERE)
        if check(page):
            return page
        time.sleep(0.5)
    sys.exit(f"{what}: {page['orders'][:2]} {page['seen']}\n" + run("journalctl", "-u", "kesiv-agent", "-n", "20", "--no-pager"))


def change(**body: object) -> None:
    made = web("POST", f"{HERE}/orders", body, 202)["id"]
    page = until(str(body), lambda p: p["orders"][0]["id"] == made and p["orders"][0]["finished_at"])
    assert page["orders"][0]["state"] == "done", page["orders"][0]


web("POST", f"{HERE}/orders", {"action": "stop"}, 409)
run("kesiv-agent", "manage", "ct-1")
until("managed", lambda p: p["seen"]["managed"])
rule = {"protocol": "tcp", "external": "20080", "internal": "80", "note": "web"}
change(action="ports", add=[rule, {**rule, "protocol": "udp", "external": "20100-20109", "internal": "20100-20109"}])
run("incus", "exec", "ct-1", "--", "sh", "-c", "nohup nc -lk -p 80 -e echo hello >/dev/null 2>&1 &")
time.sleep(1)
with socket.create_connection(("127.0.0.1", 20080), 5) as s:
    assert s.recv(10).startswith(b"hello")
page = until("ports", lambda p: len(p["seen"]["ports"]) == 2)
change(action="ports", remove=[{"protocol": p["protocol"], "listen": p["listen"]} for p in page["seen"]["ports"]])
assert ":20080" not in run("ss", "-Hltn")
change(action="limits", cpu=1, memory=200)
assert run("incus", "config", "get", "ct-1", "limits.memory").strip() == "200MiB"
change(action="key", key=open("/root/second/host.pub").read().strip())
assert "ssh-ed25519" in run("incus", "exec", "ct-1", "--", "cat", "/root/.ssh/authorized_keys")
change(action="restart")
step("ports, limits, a login key and a restart go from the console to the container")

web("POST", f"{HERE}/deletion", {"name": "ct-1"}, 202)
until("stopped", lambda p: p["seen"]["state"] == "stopped")
assert run("incus", "list", "-f", "csv", "-c", "s", "ct-1").strip() == "STOPPED"
time.sleep(20)
assert "ct-1" in run("incus", "list", "-f", "csv", "-c", "n"), "it must wait a day"
sql("UPDATE containers SET delete_at = now()")
for _ in range(180):
    if "ct-1" not in run("incus", "list", "-f", "csv", "-c", "n"):
        break
    time.sleep(0.5)
else:
    sys.exit(f"not deleted: {web('GET', HERE)['orders'][:2]}")
step("a deletion stops the container, waits, and then removes it")

assert "1 agents are cut off" in run("fleetctl", "cut-off")
run("systemctl", "restart", "kesiv-agent")
for _ in range(40):
    if "refuses this server" in run("journalctl", "-u", "kesiv-agent", "--no-pager"):
        break
    time.sleep(0.5)
else:
    sys.exit("the agent was not refused")
run("kesiv-agent", "remove")
run("fleetctl", "agent-port", "close")
step("the emergency command cuts it off")

# The server is lost: only the backup file and the owner's recovery key remain.
run("fleetctl", "backup")
run("sh", "-c", f"cp $(ls /var/backups/kesiv-fleet/*.age | tail -1) /root/saved.age && rm -f /var/backups/kesiv-fleet/*")
run("systemctl", "stop", "kesiv-fleet", "kesiv-fleet-jobs.timer", "kesiv-fleet-backup.timer")
names = sql("SELECT datname FROM pg_database WHERE datname LIKE 'kesiv_fleet%'", "postgres").split()
for name in names:
    sql(f"DROP DATABASE {name}", "postgres")
run("sh", "-c", "rm -rf /etc/kesiv-fleet /opt/kesiv-fleet")
run(f"{RELEASE}/deploy/install.sh")
assert "age:" in run("fleetctl", "restore", "/root/saved.age", ok=False), "the new key must not open it"
out = run("fleetctl", "restore", "/root/saved.age", "--recovery-key", stdin=kept["recovery_key"] + "\n")
assert "now belong to this server" in out, out
# The password and the key of the agents' authority, so connected servers stay connected.
assert "2 credentials open, 0 do not" in run("fleetctl", "vault-check")
web, _ = sign_up("--reset")
assert web("POST", f"/secrets/{secret}/reveal", {"purpose": "show"})["value"] == VALUE
step("a new server opens the credentials with the backup and the recovery key")

log = run("journalctl", "-u", "kesiv-fleet*", "--no-pager")
for hidden in (VALUE, PASSWORD, kept["recovery_key"], *kept["recovery_codes"]):
    assert hidden not in log
step("no secret in the log")
print("all passed")
