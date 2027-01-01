# 08 · Operations

The controller runs in its own container (`fleet`) on an Incus or LXD host. Nothing is installed on the host itself, so `fleetctl` runs in the container:

```
ssh <host> 'incus exec fleet -- fleetctl status'
```

On an LXD host write `lxc` instead of `incus`. Below, only the `fleetctl` part is shown.

## Open the console
It listens on the host's loopback only. From your computer:

```
ssh -N -L 8080:127.0.0.1:8080 -p <ssh port> root@<host>
```

Then open <http://localhost:8080>. The first time, `fleetctl setup-link` prints a link that is valid for 30 minutes and works once.

### At a name of your own
The console dials out to Cloudflare; no port is opened, the certificate is Cloudflare's, and requests in the clear are sent on to https.

1. In the Cloudflare account: a tunnel with local configuration, and a proxied CNAME `<name>` → `<tunnel id>.cfargotunnel.com`.
2. `fleetctl address domain <name> < tunnel.json`, with the credentials file of the tunnel (`AccountTag`, `TunnelID`, `TunnelSecret`). It counts only when the name answers; otherwise everything stays as it was.

Whoever knows the name reaches the sign-in page. Password, authenticator and the limit on attempts protect it. `fleetctl address close` goes back to loopback. The SSH tunnel works all the time.

### Without a name: a trial address
`fleetctl address open` gives the console a web address at once: a Cloudflare quick tunnel, without account, token or open port. For trying out only:

- It counts only when the address answers. Until then the console stays as it was, the service tries again every few minutes, and the address comes by Telegram.
- The name is random and changes when the tunnel restarts; the new one is sent by Telegram.
- Whoever knows the name reaches the sign-in page. Password, authenticator and the limit on attempts protect it; there is no list of allowed addresses.
- `fleetctl address close` goes back to loopback. The SSH tunnel works all the time.

## Everyday commands
| Command | What it does |
|---|---|
| `fleetctl status` | Services, timers, version, newest backup, recent errors |
| `fleetctl logs [lines]` | Log |
| `fleetctl jobs` | Run the hourly jobs now: exchange rates, due dates, reminders |
| `fleetctl backup` | Back up now (it also runs every night at 03:20 UTC) |
| `fleetctl restore <file> --check` | Prove that a backup can be restored, without changing anything |
| `fleetctl restore <file>` | Go back to a backup; the replaced database is kept aside |
| `fleetctl offsite <user@host> [port]` | Copy every backup to a second machine as well |
| `fleetctl setup-link --reset` | New password, authenticator, recovery codes and recovery key |
| `fleetctl vault-check` | Try to open every stored credential |

## Backups
- `/var/backups/kesiv-fleet/` in the container: 14 days, readable by root only, encrypted to the server's key and to your recovery key. It is a storage volume of its own (`fleet-backups`), so it survives when the container is deleted.
- **That is still the same machine.** Until a second one is set up, the dashboard says so:
  1. `fleetctl offsite <user@host> [port]` prints the other machine's host key and one line.
  2. Compare the host key, then add the line to `~/.ssh/authorized_keys` of that user on the other machine. The key in it can only add a file under `~/backups/kesiv-fleet/`. It cannot log in, read, change or delete anything.
  3. `fleetctl backup` tests it. From then on every nightly backup is copied and its checksum compared.
- The second machine keeps up to 3000 files and deletes nothing by itself.
- Test a copy once in a while: bring one back and run `fleetctl restore <file> --check`.

## Import
**Import** in the console reads three kinds of files. The preview shows every record before anything is stored, and an import never replaces what is on record; it only completes what is empty.
| File | What happens |
|---|---|
| `fleet.yaml` (form: `fleet/fleet.example.yaml`) | New servers with everything below them. A known server gets what it does not have yet: empty fields, its contract, a missing end, containers, links and benchmarks. So a bare list can be imported first and completed later |
| JSON list of hosts | New servers; passwords go straight into the vault |
| A host's `/etc/vps-lxc/lifecycle.json` | Containers of the server you choose. The preview says how the grace days were read, because the file exists in three forms |

## The server is lost
You need a backup file and your recovery key. On a new Ubuntu 24.04 machine or container:
1. Install the same or a newer release (below).
2. `fleetctl restore <file> --recovery-key` asks for the key and moves the credentials to the new server's key.
3. `fleetctl setup-link --reset` creates a new sign-in.

CI runs exactly this for every pull request (`deploy/test/install_test.py`).

Without the installer, `age` and PostgreSQL are enough: `age -d -i key.txt fleet-….dump.age | pg_restore -d <database>`. Each `secret_versions.ciphertext` opens with the same key.

## Install or update
From a checkout of this repo on any machine that can log in to the host as root over SSH:

```
git pull && FLEET_HOST=<ssh name> deploy/host/update.sh
```

Or on the host itself without `FLEET_HOST`. It uses Incus if it is there, otherwise LXD (`FLEET_RUNTIME=lxc` forces one).

It builds the checked-out commit in a throwaway container (about two minutes) and installs it. An update makes a backup first and goes back to the previous version if the new one does not answer. Without either, build with `deploy/build.sh`, unpack the release on Ubuntu 24.04 and run its `deploy/install.sh` as root.

## What the container can reach
- **In:** nothing. The console listens on `127.0.0.1:8080` of the host and arrives over the container's own loopback. There is no SSH server in it.
- **Out:** the internet, and DNS on the bridge. Other containers and private networks are blocked (`deploy/host/isolate.sh`, renewed at every update).
- **Limits:** 768 MiB memory, 2 CPUs, 400 processes (`FLEET_MEMORY` and `FLEET_CPU` at the first install).

## Servers report what runs on them
The agent `kesiv-agent` reads the containers of one server over the local Incus or LXD socket and reports them once a minute. It opens no port, changes only containers that root has named (see below), and sends no value of a setting that looks like a password, only its name. The console shows it next to what is on record, on the page of the server.

The port that agents dial is **closed** after the installation. Opening it makes one port of the host reachable from the internet, so it is the owner's decision:

```
FLEET_HOST=<ssh name> deploy/host/agent-port.sh open <public address> <port>
FLEET_HOST=<ssh name> deploy/host/agent-port.sh close
```

Inside the container a filter lets in only the recorded addresses of servers that were connected in the console and not cut off (renewed every 15 seconds). A server behind NAT may leave from another address than the one on record: record that one too.

- **Connect a server:** its page → *Connect* → run the printed command there as root. It works once, within 30 minutes.
- **Records and reality:** the server page lists every difference. *Record it* adds a container nobody recorded; *Use the server's dates* takes the end and the days from the server's own guard. Both change only the record.
- **See first what would be reported:** `kesiv-agent look` on the server, before or after connecting.
- **Remove:** `kesiv-agent remove` on the server.
- **Cut off** one server on its page, or all at once if something is wrong: `fleetctl cut-off`. It counts from the next request; containers keep running.
- A server that says nothing for 3 minutes gives one Telegram message, not one a minute.

## Change containers from the console
The console shows every container of a connected server, but changes none until root on that server allows it, one container at a time (Incus only):

```
kesiv-agent manage web-1      # from now on the console may change web-1
kesiv-agent unmanage web-1    # take it back; an order on its way is refused
```

- **One manager only.** `manage` refuses a container that `vps-lxc-lifecycle` still ends by itself. Take it out there first.
- **What is possible:** start, stop, restart, stop by force, ports, CPU and memory, a public SSH key for root, delete. Each asks for the second factor and is in the audit log. There is no way to run a command in a container; log in with SSH.
- **Ports:** a new rule follows the rules the container already has (the same address of the server, NAT or not). A port that the server or another container uses is refused. Rules made here are devices named `kf-…`.
- **Delete:** stops the container at once, waits 24 hours and then removes it with its files. Until then it can be undone on its page. Telegram tells every step. At most three an hour.
- **No answer:** an order that the server does not fetch within ten minutes expires and is not carried out later. An order that was fetched but not answered is shown as "no answer": look at the state of the container before you repeat it.

## Files
| Path in the container | Content |
|---|---|
| `/etc/kesiv-fleet/env` | Settings, no secrets |
| `/etc/kesiv-fleet/vault_identity` | The vault key, root only. Backups do not contain it; the recovery key replaces it |
| `/opt/kesiv-fleet/current` | The running release; the two before it are kept |
