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

// taken is what a container takes right now, for the eye. The rules for abuse look at samples.
type taken struct {
	StartedAt   *time.Time `json:"started_at"`
	CPU         *float64   `json:"cpu"` // percent of its cores in the last minute
	Cores       float64    `json:"cores"`
	Memory      uint64     `json:"memory"` // bytes
	MemoryLimit uint64     `json:"memory_limit"`
	Disk        int64      `json:"disk"`
	DiskLimit   int64      `json:"disk_limit"`
	Processes   int64      `json:"processes"`
	Rx          uint64     `json:"rx"` // bytes since its start
	Tx          uint64     `json:"tx"`
	Connections int        `json:"connections"` // new ones in the last minute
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

func groupOf(name string) string { return filepath.Join(cgroups, "lxc.payload."+name) }

// measure reads the files of one container on the host's side, where the container cannot write.
func measure(c container, now time.Time) (n counters, used, limit uint64) {
	group := groupOf(c.Name)
	n = counters{at: now, cpu: number(field(read(filepath.Join(group, "cpu.stat")), "usage_usec ")),
		oom: number(field(read(filepath.Join(group, "memory.events")), "oom_kill "))}
	for _, card := range c.cards {
		statistics := filepath.Join(cards, card, "statistics")
		// What the host's end receives is what the container sent.
		n.tx += number(read(filepath.Join(statistics, "rx_bytes")))
		n.txPackets += number(read(filepath.Join(statistics, "rx_packets")))
		n.rx += number(read(filepath.Join(statistics, "tx_bytes")))
	}
	used, limit = memoryOf(group)
	return n, used, limit
}

// memoryOf leaves out the file cache: the kernel gives it back when it is needed, so a
// container that copies big files is not "full".
func memoryOf(group string) (used, limit uint64) {
	used = number(read(filepath.Join(group, "memory.current")))
	stat := read(filepath.Join(group, "memory.stat"))
	if cache, shared := number(field(stat, "file ")), number(field(stat, "shmem ")); cache > shared {
		used -= min(used, cache-shared)
	}
	limit = number(read(filepath.Join(group, "memory.max"))) // "max" becomes 0
	if limit == 0 {
		limit = uint64(kilobytes(read("/proc/meminfo"), "MemTotal:"))
	}
	return used, limit
}

// cores is what the container may use: its processors, or less if it has a hard allowance.
func cores(name string) float64 {
	group := groupOf(name)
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
	usage   map[string]taken
	disk    *diskCounter
	busy    uint64 // processor time of the server
	all     uint64
}

const (
	settle      = 8 * time.Second // time for the last connections of a minute to be answered
	keepMinutes = 60
	keepTotal   = 2000
)

// newSampler starts with the current minute. It is not complete, but a scan in it counts too.
func newSampler(w *watcher, now time.Time) *sampler {
	return &sampler{watch: w, last: map[string]counters{}, waiting: map[string][]sample{}, disk: newDiskCounter(), done: now.Unix()/60 - 1}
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
	busy, all := processorTime(read("/proc/stat"))
	if s.all > 0 && all > s.all {
		r.Facts.CPU = percent(float64(grown(s.busy, busy)), float64(all-s.all))
	}
	s.busy, s.all = busy, all
	running, usage := map[string]counters{}, map[string]taken{}
	for _, c := range r.Containers {
		if c.State != "running" {
			continue
		}
		before, known := s.last[c.Name]
		if known && !fresh {
			running[c.Name], usage[c.Name] = before, s.usage[c.Name]
			continue
		}
		n, used, limit := measure(c, now)
		running[c.Name] = n
		one, u := sample{}, c.now
		u.Cores, u.Memory, u.MemoryLimit, u.Rx, u.Tx = cores(c.Name), used, limit, n.rx, n.tx
		if u.Disk == 0 {
			u.Disk = s.disk.of(c.Name)
		}
		usage[c.Name] = u
		if !fresh {
			continue
		}
		var memory *float64
		if used > 0 {
			memory = percent(float64(used), float64(limit))
		}
		one = sample{Minute: time.Unix(minute*60, 0).UTC(), Memory: memory, Disk: c.disk,
			Ports: []portUse{}, Targets: []targetUse{}}
		if known {
			elapsed := now.Sub(before.at)
			one.CPU = percent(float64(grown(before.cpu, n.cpu)), float64(elapsed.Microseconds())*u.Cores)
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
		u.CPU, u.Connections = one.CPU, one.Connections
		usage[c.Name] = u
		list := append(s.waiting[c.Name], one)
		s.waiting[c.Name] = list[max(0, len(list)-keepMinutes):]
	}
	s.last, s.usage = running, usage
	s.shorten(keepTotal)
	r.Samples, r.Usage = s.waiting, usage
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
