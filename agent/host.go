package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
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
	Load1      float64        `json:"load1"`
	Memory     int64          `json:"memory"`
	MemoryFree int64          `json:"memory_free"`
	Disk       uint64         `json:"disk"`
	DiskFree   uint64         `json:"disk_free"`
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
	f := facts{CPUs: runtime.NumCPU(), Runtimes: []runtimeFacts{}, Gaps: []string{}}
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
	var disk syscall.Statfs_t
	if syscall.Statfs("/", &disk) == nil {
		f.Disk, f.DiskFree = disk.Blocks*uint64(disk.Bsize), disk.Bavail*uint64(disk.Bsize)
	}
	return f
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
