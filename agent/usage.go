package main

import (
	"math"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

var (
	cgroups = "/sys/fs/cgroup"
	cards   = "/sys/class/net"
)

// counters only ever grow, until the container starts again.
type counters struct {
	at                          time.Time
	cpu, oom, rx, tx, txPackets uint64
}

type sample struct {
	Minute      time.Time   `json:"minute"`
	CPU         *float64    `json:"cpu"`
	Memory      *float64    `json:"memory"`
	Disk        *float64    `json:"disk"`
	OOMKills    uint64      `json:"oom_kills"`
	Rx          uint64      `json:"rx"`
	Tx          uint64      `json:"tx"`
	TxPackets   uint64      `json:"tx_packets"`
	Connections int         `json:"connections"`
	SMTP        int         `json:"smtp"`
	Submission  int         `json:"submission"`
	Ports       []portUse   `json:"ports"`
	Targets     []targetUse `json:"targets"`
}

// measure reads the files of one container on the host's side, where the container cannot write.
func measure(c container, now time.Time) (counters, *float64) {
	group := filepath.Join(cgroups, "lxc.payload."+c.Name)
	n := counters{at: now, cpu: number(field(read(filepath.Join(group, "cpu.stat")), "usage_usec ")),
		oom: number(field(read(filepath.Join(group, "memory.events")), "oom_kill "))}
	for _, card := range c.cards {
		statistics := filepath.Join(cards, card, "statistics")
		// What the host's end receives is what the container sent.
		n.tx += number(read(filepath.Join(statistics, "rx_bytes")))
		n.txPackets += number(read(filepath.Join(statistics, "rx_packets")))
		n.rx += number(read(filepath.Join(statistics, "tx_bytes")))
	}
	return n, memoryPercent(group)
}

// memoryPercent leaves out the file cache: the kernel gives it back when it is needed, so a
// container that copies big files is not "full".
func memoryPercent(group string) *float64 {
	used, stat := number(read(filepath.Join(group, "memory.current"))), read(filepath.Join(group, "memory.stat"))
	if used == 0 {
		return nil
	}
	if cache, shared := number(field(stat, "file ")), number(field(stat, "shmem ")); cache > shared {
		used -= min(used, cache-shared)
	}
	limit := number(read(filepath.Join(group, "memory.max"))) // "max" becomes 0
	if limit == 0 {
		limit = uint64(kilobytes(read("/proc/meminfo"), "MemTotal:"))
	}
	return percent(float64(used), float64(limit))
}

// cores is what the container may use: its processors, or less if it has a hard allowance.
func cores(name string) float64 {
	group := filepath.Join(cgroups, "lxc.payload."+name)
	n := 0.0
	for part := range strings.SplitSeq(strings.TrimSpace(read(filepath.Join(group, "cpuset.cpus.effective"))), ",") {
		first, last, isRange := strings.Cut(part, "-")
		if !isRange {
			last = first
		}
		a, errA := strconv.Atoi(first)
		b, errB := strconv.Atoi(last)
		if errA == nil && errB == nil && b >= a {
			n += float64(b - a + 1)
		}
	}
	if quota := strings.Fields(read(filepath.Join(group, "cpu.max"))); len(quota) == 2 && quota[0] != "max" {
		if limit := float64(number(quota[0])) / math.Max(1, float64(number(quota[1]))); n == 0 || limit < n {
			n = limit
		}
	}
	return n
}

func percent(part, whole float64) *float64 {
	if whole <= 0 {
		return nil
	}
	p := math.Round(part/whole*1000) / 10
	return &p
}

func number(text string) uint64 {
	n, _ := strconv.ParseUint(strings.TrimSpace(text), 10, 64)
	return n
}

// grown is how far a counter went. A smaller number means that it began again at zero.
func grown(before, now uint64) uint64 {
	if now < before {
		return now
	}
	return now - before
}

// sampler turns counters into one sample per container and minute, and keeps those that the
// controller has not confirmed yet.
type sampler struct {
	watch   *watcher
	last    map[string]counters
	done    int64 // the newest minute that was handed out
	waiting map[string][]sample
}

const (
	settle      = 8 * time.Second // time for the last connections of a minute to be answered
	keepMinutes = 60
	keepTotal   = 2000
)

// newSampler starts with the current minute. It is not complete, but a scan in it counts too.
func newSampler(w *watcher, now time.Time) *sampler {
	return &sampler{watch: w, last: map[string]counters{}, waiting: map[string][]sample{}, done: now.Unix()/60 - 1}
}

// collect closes the newest finished minute, if that has not happened yet.
func (s *sampler) collect(r *report, now time.Time) {
	for _, text := range s.watch.know(r.Containers) {
		r.Facts.Gaps = append(r.Facts.Gaps, short(text))
	}
	if text := s.watch.trouble(); text != "" {
		r.Facts.Gaps = append(r.Facts.Gaps, short(text))
	}
	minute := now.Add(-settle).Unix()/60 - 1
	fresh := minute > s.done
	var seen map[string]*bucket
	if fresh {
		seen = s.watch.take(minute)
		s.done = minute
	}
	running := map[string]counters{}
	for _, c := range r.Containers {
		if c.State != "running" {
			continue
		}
		before, known := s.last[c.Name]
		if known && !fresh {
			running[c.Name] = before
			continue
		}
		n, memory := measure(c, now)
		running[c.Name] = n
		if !fresh {
			continue
		}
		one := sample{Minute: time.Unix(minute*60, 0).UTC(), Memory: memory, Disk: c.disk,
			Ports: []portUse{}, Targets: []targetUse{}}
		if known {
			elapsed := now.Sub(before.at)
			one.CPU = percent(float64(grown(before.cpu, n.cpu)), float64(elapsed.Microseconds())*cores(c.Name))
			one.OOMKills = grown(before.oom, n.oom)
			one.Rx, one.Tx = grown(before.rx, n.rx), grown(before.tx, n.tx)
			if elapsed < 90*time.Second { // after a pause the packets of many minutes look like a flood
				one.TxPackets = grown(before.txPackets, n.txPackets)
			}
		}
		if b := seen[c.Name]; b != nil {
			one.Connections, one.SMTP, one.Submission = b.connections, b.smtp, b.submission
			one.Ports, one.Targets = b.summary()
		}
		list := append(s.waiting[c.Name], one)
		s.waiting[c.Name] = list[max(0, len(list)-keepMinutes):]
	}
	s.last = running
	s.shorten(keepTotal)
	r.Samples = s.waiting
}

// shorten drops the oldest samples until at most n are left.
func (s *sampler) shorten(n int) {
	total := 0
	for _, list := range s.waiting {
		total += len(list)
	}
	for keep := keepMinutes; total > n && keep > 0; keep /= 2 {
		total = 0
		for name, list := range s.waiting {
			s.waiting[name] = list[max(0, len(list)-keep):]
			total += len(s.waiting[name])
		}
	}
}

func (s *sampler) confirmed() { s.waiting = map[string][]sample{} }
