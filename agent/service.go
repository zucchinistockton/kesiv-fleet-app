package main

import (
	"fmt"
	"os"
	"os/exec"
)

const unitFile = "/etc/systemd/system/kesiv-agent.service"

// Root, because the sockets of Incus and LXD belong to root; everything else is taken away. It can
// read the host and write only its own folder.
const unit = `[Unit]
Description=Kesiv Fleet agent (reads only)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/local/bin/kesiv-agent run
Restart=always
RestartSec=10
StateDirectory=kesiv-agent
StateDirectoryMode=0700
MemoryMax=64M
TasksMax=32
CPUWeight=20

# CAP_NET_ADMIN: connection events of the kernel can only be read with it.
CapabilityBoundingSet=CAP_DAC_READ_SEARCH CAP_DAC_OVERRIDE CAP_NET_ADMIN
LockPersonality=yes
MemoryDenyWriteExecute=yes
NoNewPrivileges=yes
PrivateDevices=yes
PrivateTmp=yes
ProtectClock=yes
ProtectControlGroups=yes
ProtectHome=yes
ProtectHostname=yes
ProtectKernelLogs=yes
ProtectKernelModules=yes
ProtectKernelTunables=yes
ProtectSystem=strict
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources
UMask=0077

[Install]
WantedBy=multi-user.target
`

func install() error {
	if err := os.WriteFile(unitFile, []byte(unit), 0o644); err != nil {
		return err
	}
	for _, args := range [][]string{{"daemon-reload"}, {"enable", "-q", "kesiv-agent"}, {"restart", "kesiv-agent"}} {
		if err := systemctl(args...); err != nil {
			return err
		}
	}
	fmt.Println("This server is connected. Log: journalctl -u kesiv-agent")
	return nil
}

func remove(dir string) error {
	_ = systemctl("disable", "-q", "--now", "kesiv-agent") // it may never have been installed
	for _, path := range []string{unitFile, dir} {
		if err := os.RemoveAll(path); err != nil {
			return err
		}
	}
	_ = systemctl("daemon-reload")
	fmt.Println("Removed. The program itself: rm /usr/local/bin/kesiv-agent")
	return nil
}

func systemctl(args ...string) error {
	cmd := exec.Command("systemctl", args...)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	return cmd.Run()
}
