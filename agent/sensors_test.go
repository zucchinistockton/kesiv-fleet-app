package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func attribute(kind uint16, value []byte) []byte {
	out := binary.NativeEndian.AppendUint16(nil, uint16(4+len(value)))
	out = append(binary.NativeEndian.AppendUint16(out, kind), value...)
	return append(out, make([]byte, align(len(out))-len(out))...)
}

// message is an event as the kernel writes it.
func message(src, dst string, proto uint8, port uint16, status uint32, fresh bool) []byte {
	a, b := netip.MustParseAddr(src), netip.MustParseAddr(dst)
	kinds := [2]uint16{ctaIPv4Src, ctaIPv4Dst}
	if a.Is6() {
		kinds = [2]uint16{ctaIPv6Src, ctaIPv6Dst}
	}
	ip := append(attribute(kinds[0], a.AsSlice()), attribute(kinds[1], b.AsSlice())...)
	ports := append(attribute(ctaProtoNum, []byte{proto}), attribute(ctaProtoDstPort, binary.BigEndian.AppendUint16(nil, port))...)
	tuple := append(attribute(ctaTupleIP|0x8000, ip), attribute(ctaTupleProto|0x8000, ports)...)
	body := append([]byte{2, 0, 0, 0}, attribute(ctaTupleOrig|0x8000, tuple)...)
	body = append(body, attribute(ctaStatus, binary.BigEndian.AppendUint32(nil, status))...)
	var flags uint16
	if fresh {
		flags = flagsNew
	}
	head := binary.NativeEndian.AppendUint32(nil, uint32(16+len(body)))
	head = binary.NativeEndian.AppendUint16(head, connectionNew)
	head = binary.NativeEndian.AppendUint16(head, flags)
	return append(append(head, make([]byte, 8)...), body...)
}

func watcherFor(names map[string]string) *watcher {
	w := newWatcher()
	var all []container
	for ip, name := range names {
		all = append(all, container{Name: name, Addresses: []string{ip}})
	}
	w.know(all)
	return w
}

func (w *watcher) feed(minute int64, messages ...[]byte) {
	for _, m := range messages {
		parseEvents(m, func(e event) { w.add(e, minute) })
	}
}

func TestAScanLooksDifferentFromABusyProxy(t *testing.T) {
	w := watcherFor(map[string]string{"10.0.0.5": "scanner", "fd00::7": "proxy"})
	for i := range 200 {
		w.feed(7, message("10.0.0.5", fmt.Sprintf("203.0.113.%d", i), 6, 8080, 0, true))
		if i < 10 { // refused: there is a reply, but no handshake
			w.feed(7, message("10.0.0.5", fmt.Sprintf("203.0.113.%d", i), 6, 8080, statusSeenReply, false))
		}
		if i >= 195 {
			w.feed(8, message("10.0.0.5", fmt.Sprintf("203.0.113.%d", i), 6, 8080, statusSeenReply|statusConfirmed, false))
		}
		host := fmt.Sprintf("2001:db8::%x", i+1)
		w.feed(7, message("fd00::7", host, 6, 443, 0, true), message("fd00::7", host, 6, 443, 6, false))
	}
	w.feed(7, message("192.0.2.1", "203.0.113.1", 6, 22, 0, true)) // not a container
	w.feed(7, message("10.0.0.5", "10.0.0.1", 17, 53, 0, true))    // the host's name server
	found := w.take(7)
	if len(found) != 2 || found["scanner"].connections != 200 {
		t.Fatalf("%+v", found)
	}
	ports, targets := found["scanner"].summary()
	if len(ports) != 1 || ports[0].Port != 8080 || ports[0].Hosts != 200 || ports[0].Failed != 195 || len(ports[0].Examples) != 5 || len(targets) != 0 {
		t.Errorf("scanner: %+v %+v", ports, targets)
	}
	if ports, _ := found["proxy"].summary(); ports[0].Hosts != 200 || ports[0].Failed != 0 || len(ports[0].Examples) != 0 {
		t.Errorf("proxy: %+v", ports)
	}
	if w.pairs != 0 || len(w.minutes) != 0 {
		t.Error("a minute that was handed out stays in memory")
	}
}

func TestManyPortsOfOneHostAndMail(t *testing.T) {
	w := watcherFor(map[string]string{"10.0.0.5": "c1"})
	for port := range uint16(300) {
		w.feed(7, message("10.0.0.5", "203.0.113.9", 6, port+1, 0, true))
	}
	w.feed(7, message("10.0.0.5", "203.0.113.10", 6, 25, 6, true), message("10.0.0.5", "203.0.113.10", 6, 587, 6, true))
	b := w.take(7)["c1"]
	_, targets := b.summary()
	if len(targets) != 1 || targets[0].Host != "203.0.113.9" || targets[0].Ports != 300 || targets[0].Failed != 300 {
		t.Errorf("%+v", targets)
	}
	if b.smtp != 2 || b.submission != 1 {
		t.Errorf("mail %d, submission %d", b.smtp, b.submission)
	}
}

func TestAFloodDoesNotFillTheMemory(t *testing.T) {
	w := watcherFor(map[string]string{"10.0.0.5": "a", "10.0.0.6": "b", "10.0.0.7": "c", "10.0.0.8": "d", "10.0.0.9": "e"})
	for i := range uint32(100_000) {
		host := netip.AddrFrom4([4]byte{100, byte(i >> 16), byte(i >> 8), byte(i)}).As16()
		for last := range byte(5) {
			w.add(event{src: netip.AddrFrom4([4]byte{10, 0, 0, 5 + last}).As16(), dst: host, port: 80, proto: 6, fresh: true}, 7)
		}
	}
	if w.pairs > pairsTotal {
		t.Errorf("%d pairs are kept", w.pairs)
	}
	b := w.take(7)["a"]
	if ports, _ := b.summary(); b.connections != 100_000 || ports[0].Hosts < 10_000 {
		t.Errorf("%d connections, %+v", b.connections, ports)
	}
}

func TestHarmlessTrafficDoesNotHideAScan(t *testing.T) {
	w := watcherFor(map[string]string{"10.0.0.5": "c1"})
	for port := range uint16(30) {
		for host := range 80 {
			w.feed(7, message("10.0.0.5", fmt.Sprintf("198.51.100.%d", host), 6, 1000+port, 6, true))
		}
	}
	for host := range 60 {
		w.feed(7, message("10.0.0.5", fmt.Sprintf("203.0.113.%d", host), 6, 22, 0, true))
	}
	ports, _ := w.take(7)["c1"].summary()
	if len(ports) != atMost || ports[0].Port != 22 {
		t.Errorf("%+v", ports)
	}
}

func TestAnAddressThatTwoContainersClaim(t *testing.T) {
	w := newWatcher()
	thief := container{Name: "thief", Addresses: []string{"10.0.0.5", "10.0.0.6"}}
	doubtful := w.know([]container{
		{Name: "a", Addresses: []string{"10.0.0.5"}, assigned: []string{"10.0.0.5"}},
		{Name: "b", Addresses: []string{"10.0.0.6"}}, thief,
	})
	first, _ := toAddress("10.0.0.5")
	second, _ := toAddress("10.0.0.6")
	if len(doubtful) != 2 || w.names[first] != "a" || w.names[second] != "" {
		t.Errorf("%v %v", doubtful, w.names)
	}
}

func TestBrokenMessagesAreHarmless(t *testing.T) {
	good := message("10.0.0.5", "203.0.113.1", 6, 80, 0, true)
	for i := range good {
		parseEvents(good[:i], func(event) {})
		bad := append([]byte{}, good...)
		bad[i] ^= 0xff
		parseEvents(bad, func(event) {})
	}
}

// fakeHost writes the files that the kernel shows for one container.
func fakeHost(t *testing.T) func(name, content string) {
	t.Helper()
	realGroups, realCards := cgroups, cards
	t.Cleanup(func() { cgroups, cards = realGroups, realCards })
	cgroups, cards = filepath.Join(t.TempDir(), "cgroup"), filepath.Join(t.TempDir(), "net")
	return func(name, content string) {
		path := filepath.Join(cgroups, "lxc.payload.c1", name)
		if strings.HasSuffix(name, "bytes") || strings.HasSuffix(name, "packets") {
			path = filepath.Join(cards, "veth1", "statistics", name)
		}
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content+"\n"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

func TestCountersBecomeSamples(t *testing.T) {
	write := fakeHost(t)
	write("cpuset.cpus.effective", "0,2-3")
	write("cpu.max", "100000 100000")
	write("memory.max", "1000")
	write("memory.current", "900")
	write("memory.stat", "anon 100\nfile 700\nshmem 100")
	set := func(cpu, tx, packets, killed int) {
		write("cpu.stat", fmt.Sprintf("usage_usec %d\nuser_usec 1", cpu))
		write("memory.events", fmt.Sprintf("low 0\noom 0\noom_kill %d\noom_group_kill 0", killed))
		write("rx_bytes", fmt.Sprint(tx))
		write("rx_packets", fmt.Sprint(packets))
		write("tx_bytes", "5")
	}
	start := time.Now().Truncate(time.Minute).Add(20 * time.Second)
	w := newWatcher()
	s := newSampler(w, start)
	var now taken
	collect := func(after time.Duration) []sample {
		c1 := container{Name: "c1", State: "running", cards: []string{"veth1"}, Addresses: []string{"10.0.0.5"},
			now: taken{Disk: 7, Processes: 9}}
		r := &report{Containers: []container{c1, {Name: "off", State: "stopped"}}}
		s.collect(r, start.Add(after))
		if _, known := r.Usage["off"]; known {
			t.Error("a stopped container uses nothing")
		}
		now = r.Usage["c1"]
		return r.Samples["c1"]
	}
	set(1_000_000, 1000, 10, 1)
	if got := collect(0); len(got) != 0 {
		t.Fatalf("the first minute is not over: %+v", got)
	}
	w.feed(start.Unix()/60, message("10.0.0.5", "203.0.113.1", 6, 25, 0, true))
	set(31_000_000, 5000, 70, 2)
	got := collect(time.Minute)
	if len(got) != 1 || *got[0].CPU != 50 || *got[0].Memory != 30 || got[0].Tx != 4000 || got[0].Rx != 0 || got[0].TxPackets != 60 || got[0].OOMKills != 1 || got[0].SMTP != 1 {
		t.Fatalf("%+v", got)
	}
	check := func(when string) {
		if now.CPU == nil || *now.CPU != 50 || now.Cores != 1 || now.Memory != 300 || now.MemoryLimit != 1000 || now.Tx != 5000 || now.Disk != 7 || now.Processes != 9 || now.Connections != 1 {
			t.Errorf("%s: %+v", when, now)
		}
	}
	check("after a minute")
	again := collect(time.Minute + 5*time.Second)
	check("within the same minute")
	if len(again) != 1 {
		t.Errorf("one minute gave two samples: %+v", again)
	}
	set(3_000_000, 700, 7, 0) // the container was started again
	got = collect(2 * time.Minute)
	if len(got) != 2 || got[1].Tx != 700 || *got[1].CPU != 5 || got[1].OOMKills != 0 {
		t.Errorf("%+v", got)
	}
	set(3_000_000, 90_000, 9_000_000, 0)
	if got = collect(30 * time.Minute); got[2].TxPackets != 0 || got[2].Tx != 89_300 {
		t.Errorf("after a pause: %+v", got[2])
	}
	for i := range 100 {
		got = collect(time.Duration(40+i) * time.Minute)
	}
	if len(got) != keepMinutes {
		t.Errorf("%d samples wait", len(got))
	}
	s.confirmed()
	if got = collect(200 * time.Minute); len(got) != 1 {
		t.Errorf("%d samples after the controller confirmed", len(got))
	}
}

func TestTheOldestSamplesGoFirst(t *testing.T) {
	s := newSampler(newWatcher(), time.Now())
	for i := range 100 {
		for m := range keepMinutes {
			name := fmt.Sprint("c", i)
			s.waiting[name] = append(s.waiting[name], sample{Minute: time.Unix(int64(m*60), 0)})
		}
	}
	s.shorten(keepTotal)
	if n := len(s.waiting["c1"]); n != 15 || s.waiting["c1"][n-1].Minute.Unix() != 59*60 {
		t.Errorf("%d are left", n)
	}
}

// Runs in CI and in the lab: a real container knocks at addresses that nobody has.
func TestRealScan(t *testing.T) {
	name := os.Getenv("KESIV_SCAN_FROM")
	if name == "" {
		t.Skip("set KESIV_SCAN_FROM to a container that may scan 203.0.113.0/24")
	}
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	r := gather(ctx, findRuntimes())
	for range 40 { // a new container needs a moment for its address
		if len(find(r.Containers, name).Addresses) > 0 {
			break
		}
		time.Sleep(500 * time.Millisecond)
		r = gather(ctx, findRuntimes())
	}
	w := newWatcher()
	w.know(r.Containers)
	go w.listen(ctx)
	time.Sleep(300 * time.Millisecond)
	if text := w.trouble(); text != "" {
		t.Fatal(text)
	}
	knock := `for i in $(seq 1 80); do nc -w 1 203.0.113.$i 8080 </dev/null >/dev/null 2>&1 & done; wait; exit 0`
	if out, err := exec.Command("incus", "exec", name, "--", "sh", "-c", knock).CombinedOutput(); err != nil {
		t.Fatalf("%v: %s", err, out)
	}
	time.Sleep(time.Second)
	hosts, failed := 0, 0
	now := time.Now().Unix() / 60
	for _, m := range []int64{now - 1, now} { // the minute may have changed in between
		if b := w.take(m)[name]; b != nil {
			ports, _ := b.summary()
			for _, p := range ports {
				if p.Port == 8080 {
					hosts, failed = hosts+p.Hosts, failed+p.Failed
				}
			}
		}
	}
	if hosts < 75 || failed != hosts {
		t.Errorf("%d hosts, %d failed", hosts, failed)
	}
	n, memory, limit := measure(find(r.Containers, name), time.Now())
	if n.cpu == 0 || n.tx == 0 || memory == 0 || limit == 0 || cores(name) == 0 {
		t.Errorf("counters %+v, memory %v, cores %v", n, memory, cores(name))
	}
}

func find(all []container, name string) container {
	for _, c := range all {
		if c.Name == name {
			return c
		}
	}
	return container{}
}
