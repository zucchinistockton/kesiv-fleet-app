package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
)

type facts struct {
	Hostname   string         `json:"hostname"`
	OS         string         `json:"os"`
	Kernel     string         `json:"kernel"`
	BootID     string         `json:"boot_id"`
	UptimeS    int64          `json:"uptime_s"`
	CPUs       int            `json:"cpus"`
	CPUModel   string         `json:"cpu_model"`
	CPU        *float64       `json:"cpu"` // percent of all processors in the last minute
	Load1      float64        `json:"load1"`
	Memory     int64          `json:"memory"`
	MemoryFree int64          `json:"memory_free"`
	Swap       int64          `json:"swap"`
	SwapFree   int64          `json:"swap_free"`
	Disk       uint64         `json:"disk"`
	DiskFree   uint64         `json:"disk_free"`
	Card       string         `json:"card"` // the network card with the default route
	Addresses  []string       `json:"addresses"`
	Rx         uint64         `json:"rx"` // bytes of that card since the start of the server
	Tx         uint64         `json:"tx"`
	Runtimes   []runtimeFacts `json:"runtimes"`
	Gaps       []string       `json:"gaps"`
}

// An entry of the host's own /etc/vps-lxc/lifecycle.json: dates and days, nothing else.
type guard struct {
	ExpiresAt       *string `json:"expires_at"`
	GraceDays       *int    `json:"grace_days"`
	ExpiryGraceDays *int    `json:"expiry_grace_days"`
	FreezeGraceDays *int    `json:"freeze_grace_days"`
	AutoDestroy     *bool   `json:"auto_destroy,omitempty"`
	State           *string `json:"state"`
}

type report struct {
	Version    string              `json:"version"`
	Facts      facts               `json:"facts"`
	Containers []container         `json:"containers"`
	Missed     bool                `json:"missed"` // a runtime did not answer: containers are missing here
	Guard      map[string]guard    `json:"guard"`
	Samples    map[string][]sample `json:"samples,omitempty"`
	Usage      map[string]taken    `json:"usage,omitempty"` // running containers, just now
}

var guardFile = "/etc/vps-lxc/lifecycle.json"

// gather reads everything once. What cannot be read is named in "gaps" and left out; a problem in
// one place never hides the rest.
func gather(ctx context.Context, drivers []driver) *report {
	r := &report{Version: version, Facts: hostFacts(), Containers: []container{}, Guard: map[string]guard{}}
	gap := func(what string, err error) {
		r.Facts.Gaps = append(r.Facts.Gaps, short(fmt.Sprintf("%s: %v", what, err)))
	}
	if len(drivers) == 0 {
		r.Facts.Gaps = append(r.Facts.Gaps, "neither Incus nor LXD runs here")
	}
	for _, d := range drivers {
		f, err := d.facts(ctx)
		if err != nil {
			gap("container runtime", err)
			r.Missed = true
			continue
		}
		r.Facts.Runtimes = append(r.Facts.Runtimes, f)
		found, err := d.list(ctx)
		if err != nil {
			gap(f.Kind+" containers", err)
			r.Missed = true
			continue
		}
		r.Containers = append(r.Containers, found...)
	}
	if data, err := os.ReadFile(guardFile); err == nil {
		var file struct {
			Containers map[string]guard `json:"containers"`
		}
		if err := json.Unmarshal(data, &file); err != nil {
			gap("lifecycle.json", err)
		} else if file.Containers != nil {
			r.Guard = file.Containers
			for name, g := range r.Guard {
				if g.AutoDestroy == nil { // the host's program deletes unless told otherwise
					yes := true
					g.AutoDestroy = &yes
					r.Guard[name] = g
				}
			}
		}
	}
	return r
}

func short(s string) string {
	if r := []rune(s); len(r) > 190 {
		return string(r[:190]) + "…"
	}
	return s
}

func hostFacts() facts {
	f := facts{CPUs: runtime.NumCPU(), Runtimes: []runtimeFacts{}, Gaps: []string{}, Addresses: []string{}}
	f.Hostname, _ = os.Hostname()
	f.OS = field(read("/etc/os-release"), "PRETTY_NAME=")
	f.Kernel = strings.TrimSpace(read("/proc/sys/kernel/osrelease"))
	f.BootID = strings.TrimSpace(read("/proc/sys/kernel/random/boot_id"))
	if up := strings.Fields(read("/proc/uptime")); len(up) > 0 {
		seconds, _ := strconv.ParseFloat(up[0], 64)
		f.UptimeS = int64(seconds)
	}
	if load := strings.Fields(read("/proc/loadavg")); len(load) > 0 {
		f.Load1, _ = strconv.ParseFloat(load[0], 64)
	}
	memory := read("/proc/meminfo")
	f.Memory, f.MemoryFree = kilobytes(memory, "MemTotal:"), kilobytes(memory, "MemAvailable:")
	f.Swap, f.SwapFree = kilobytes(memory, "SwapTotal:"), kilobytes(memory, "SwapFree:")
	_, model, _ := strings.Cut(field(read("/proc/cpuinfo"), "model name"), ":")
	f.CPUModel = short(strings.TrimSpace(model))
	if f.Card = outside(read("/proc/net/route")); f.Card != "" {
		f.Rx = number(read(filepath.Join(cards, f.Card, "statistics", "rx_bytes")))
		f.Tx = number(read(filepath.Join(cards, f.Card, "statistics", "tx_bytes")))
		f.Addresses = addressesOf(f.Card)
	}
	var disk syscall.Statfs_t
	if syscall.Statfs("/", &disk) == nil {
		f.Disk, f.DiskFree = disk.Blocks*uint64(disk.Bsize), disk.Bavail*uint64(disk.Bsize)
	}
	return f
}

// outside is the network card of the default route.
func outside(routes string) string {
	for line := range strings.Lines(routes) {
		if f := strings.Fields(line); len(f) > 7 && f[1] == "00000000" && f[7] == "00000000" && safeCard.MatchString(f[0]) {
			return f[0]
		}
	}
	return ""
}

func addressesOf(card string) []string {
	out := []string{}
	nic, err := net.InterfaceByName(card)
	if err != nil {
		return out
	}
	found, _ := nic.Addrs()
	for _, a := range found {
		if n, ok := a.(*net.IPNet); ok && n.IP.IsGlobalUnicast() && len(out) < 16 {
			out = append(out, n.IP.String())
		}
	}
	return out
}

// processorTime is what all processors did since the start: busy and altogether.
func processorTime(stat string) (busy, all uint64) {
	first, _, _ := strings.Cut(stat, "\n")
	for i, text := range strings.Fields(first) {
		if i == 0 || i > 8 { // "cpu", and guests, who are counted in "user" already
			continue
		}
		all += number(text)
		if i != 4 && i != 5 { // idle, waiting for the disk
			busy += number(text)
		}
	}
	return busy, all
}

func read(path string) string {
	data, _ := os.ReadFile(path)
	return string(data)
}

// field is the rest of the line that starts with name, without quotes.
func field(text, name string) string {
	for line := range strings.Lines(text) {
		if value, ok := strings.CutPrefix(line, name); ok {
			return strings.Trim(strings.TrimSpace(value), `"`)
		}
	}
	return ""
}

func kilobytes(text, name string) int64 {
	n, _ := strconv.ParseInt(strings.TrimSuffix(field(text, name), " kB"), 10, 64)
	return n * 1024
}

func look(ctx context.Context) error {
	out := json.NewEncoder(os.Stdout)
	out.SetIndent("", "  ")
	return out.Encode(gather(ctx, findRuntimes()))
}
