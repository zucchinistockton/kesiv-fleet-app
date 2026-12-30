package main

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"net/netip"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"
)

// The kernel tells every listener about new connections and when they were answered. Only the first
// packet's addresses are looked at, never content, and nothing on the host is switched on for it.

// Bounds, so that a scan fills the report and not the memory of the host.
const (
	pairsPerContainer = 20_000 // host and port, one container, one minute
	pairsTotal        = 60_000
)

type address [16]byte // IPv4 as ::ffff:a.b.c.d

func toAddress(text string) (address, bool) {
	ip, err := netip.ParseAddr(text)
	if err != nil {
		return address{}, false
	}
	return ip.As16(), true
}

func (a address) String() string { return netip.AddrFrom16(a).Unmap().String() }

func (a address) private() bool {
	ip := netip.AddrFrom16(a).Unmap()
	return ip.IsPrivate() || ip.IsLinkLocalUnicast()
}

type event struct {
	src, dst address
	port     uint16
	proto    uint8
	fresh    bool // a new connection, not news about a known one
	answered bool
}

type pair struct {
	host address
	port uint16
}

type use struct {
	count    uint32
	answered bool
}

// bucket is what one container did in one minute.
type bucket struct {
	connections, smtp, submission int
	pairs                         map[pair]use
}

type watcher struct {
	mu      sync.Mutex
	names   map[address]string           // address of a container → its name
	minutes map[int64]map[string]*bucket // minutes since 1970 → container
	pairs   int
	lost    int
	broken  error
}

func newWatcher() *watcher {
	return &watcher{names: map[address]string{}, minutes: map[int64]map[string]*bucket{}}
}

func (w *watcher) add(e event, minute int64) {
	name, ours := w.names[e.src]
	if !ours || e.port == 53 && e.dst.private() { // questions to the host's own name server
		return
	}
	key := pair{e.dst, e.port}
	if !e.fresh {
		// The answer can arrive just after the minute has changed.
		for _, m := range []int64{minute, minute - 1} {
			if b := w.minutes[m][name]; b != nil && e.answered {
				if u, ok := b.pairs[key]; ok {
					u.answered = true
					b.pairs[key] = u
				}
			}
		}
		return
	}
	if w.minutes[minute] == nil {
		w.minutes[minute] = map[string]*bucket{}
	}
	b := w.minutes[minute][name]
	if b == nil {
		b = &bucket{pairs: map[pair]use{}}
		w.minutes[minute][name] = b
	}
	b.connections++
	if e.proto != syscall.IPPROTO_TCP && e.proto != syscall.IPPROTO_UDP {
		return
	}
	switch e.port {
	case 25:
		b.smtp++
	case 465, 587:
		b.submission++
	}
	u, known := b.pairs[key]
	if !known {
		if len(b.pairs) >= pairsPerContainer || w.pairs >= pairsTotal {
			return // counted above, only the address is not kept
		}
		w.pairs++
	}
	u.count++
	u.answered = u.answered || e.answered
	b.pairs[key] = u
}

// take hands out one finished minute and forgets it and everything older.
func (w *watcher) take(minute int64) map[string]*bucket {
	w.mu.Lock()
	defer w.mu.Unlock()
	found := w.minutes[minute]
	for m, boxes := range w.minutes {
		if m <= minute {
			for _, b := range boxes {
				w.pairs -= len(b.pairs)
			}
			delete(w.minutes, m)
		}
	}
	return found
}

// know tells the watcher which address belongs to which container. An address that two containers
// claim counts for the one it is assigned to in the runtime, otherwise for nobody.
func (w *watcher) know(containers []container) (doubtful []string) {
	names, assigned := map[address]string{}, map[address]bool{}
	for _, c := range containers {
		for _, text := range c.assigned {
			if a, ok := toAddress(text); ok {
				names[a], assigned[a] = c.Name, true
			}
		}
	}
	for _, c := range containers {
		for _, text := range c.Addresses {
			a, ok := toAddress(text)
			if !ok || names[a] == c.Name {
				continue
			}
			if other, taken := names[a]; taken {
				doubtful = append(doubtful, fmt.Sprintf("%s is used by %s and %s", text, other, c.Name))
				if !assigned[a] {
					names[a] = "" // no container has this name
				}
				continue
			}
			names[a] = c.Name
		}
	}
	for a, name := range names {
		if name == "" {
			delete(names, a)
		}
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	w.names = names
	return doubtful
}

// trouble says why connections could not be counted completely since the last call.
func (w *watcher) trouble() string {
	w.mu.Lock()
	defer w.mu.Unlock()
	lost := w.lost
	w.lost = 0
	switch setting := strings.TrimSpace(read("/proc/sys/net/netfilter/nf_conntrack_events")); {
	case w.broken != nil:
		return fmt.Sprintf("connection events: %v", w.broken)
	case setting == "":
		return "connections are not tracked on this host"
	case setting == "0":
		return "connection events are switched off on this host"
	case lost > 0:
		return fmt.Sprintf("connection events were lost %d times", lost)
	}
	return ""
}

// listen reads events until ctx ends, and opens the socket again when something breaks.
func (w *watcher) listen(ctx context.Context) {
	for ctx.Err() == nil {
		err := w.follow(ctx)
		w.mu.Lock()
		w.broken = err
		w.mu.Unlock()
		if err != nil && !sleep(ctx, time.Minute) {
			return
		}
	}
}

const (
	netfilter     = 12    // NETLINK_NETFILTER
	groups        = 1 | 2 // connections: new, changed
	forceBuffer   = 33    // SO_RCVBUFFORCE
	receiveBuffer = 4 << 20
)

func (w *watcher) follow(ctx context.Context) error {
	fd, err := syscall.Socket(syscall.AF_NETLINK, syscall.SOCK_RAW|syscall.SOCK_CLOEXEC, netfilter)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	if syscall.SetsockoptInt(fd, syscall.SOL_SOCKET, forceBuffer, receiveBuffer) != nil {
		_ = syscall.SetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_RCVBUF, receiveBuffer)
	}
	second := syscall.Timeval{Sec: 1}
	if err := syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &second); err != nil {
		return err
	}
	if err := syscall.Bind(fd, &syscall.SockaddrNetlink{Family: syscall.AF_NETLINK, Groups: groups}); err != nil {
		return err
	}
	w.mu.Lock()
	w.broken = nil
	w.mu.Unlock()
	buffer := make([]byte, 64<<10)
	for ctx.Err() == nil {
		n, from, err := syscall.Recvfrom(fd, buffer, 0)
		switch {
		case errors.Is(err, syscall.EAGAIN) || errors.Is(err, syscall.EINTR):
			continue
		case errors.Is(err, syscall.ENOBUFS): // the kernel had more to say than fits
			w.mu.Lock()
			w.lost++
			w.mu.Unlock()
			continue
		case err != nil:
			return err
		}
		if sender, ok := from.(*syscall.SockaddrNetlink); !ok || sender.Pid != 0 {
			continue // not from the kernel
		}
		minute := time.Now().Unix() / 60
		w.mu.Lock()
		parseEvents(buffer[:n], func(e event) { w.add(e, minute) })
		w.mu.Unlock()
	}
	return nil
}

// ---- the kernel's format: linux/netfilter/nfnetlink_conntrack.h
const (
	connectionNew = 1<<8 | 0 // subsystem conntrack, message "new", also used for changes
	flagsNew      = syscall.NLM_F_CREATE | syscall.NLM_F_EXCL

	ctaTupleOrig, ctaStatus          = 1, 3
	ctaTupleIP, ctaTupleProto        = 1, 2
	ctaIPv4Src, ctaIPv4Dst           = 1, 2
	ctaIPv6Src, ctaIPv6Dst           = 3, 4
	ctaProtoNum, ctaProtoDstPort     = 1, 3
	statusSeenReply, statusConfirmed = 1 << 1, 1 << 2 // the second: assured, a complete handshake
)

func parseEvents(data []byte, each func(event)) {
	for len(data) >= syscall.NLMSG_HDRLEN {
		length := int(binary.NativeEndian.Uint32(data))
		kind, flags := binary.NativeEndian.Uint16(data[4:]), binary.NativeEndian.Uint16(data[6:])
		if length < syscall.NLMSG_HDRLEN || length > len(data) {
			return
		}
		if kind == connectionNew && length >= syscall.NLMSG_HDRLEN+4 {
			e := event{fresh: flags&flagsNew == flagsNew}
			if e.read(data[syscall.NLMSG_HDRLEN+4 : length]) {
				each(e)
			}
		}
		data = data[min(align(length), len(data)):]
	}
}

func (e *event) read(data []byte) bool {
	var status uint32
	attributes(data, func(kind uint16, value []byte) {
		switch {
		case kind == ctaStatus && len(value) == 4:
			status = binary.BigEndian.Uint32(value)
		case kind == ctaTupleOrig:
			attributes(value, func(kind uint16, value []byte) {
				if kind == ctaTupleIP {
					attributes(value, e.readAddress)
				} else if kind == ctaTupleProto {
					attributes(value, e.readPort)
				}
			})
		}
	})
	if e.proto == syscall.IPPROTO_TCP {
		// A refused connection has a reply too, but never a complete handshake.
		e.answered = status&statusConfirmed != 0
	} else {
		e.answered = status&statusSeenReply != 0
	}
	return e.src != address{} && e.dst != address{}
}

func (e *event) readAddress(kind uint16, value []byte) {
	target := &e.src
	if kind == ctaIPv4Dst || kind == ctaIPv6Dst {
		target = &e.dst
	}
	switch {
	case len(value) == 4 && (kind == ctaIPv4Src || kind == ctaIPv4Dst):
		*target = netip.AddrFrom4([4]byte(value)).As16()
	case len(value) == 16 && (kind == ctaIPv6Src || kind == ctaIPv6Dst):
		*target = address(value)
	}
}

func (e *event) readPort(kind uint16, value []byte) {
	switch {
	case kind == ctaProtoNum && len(value) == 1:
		e.proto = value[0]
	case kind == ctaProtoDstPort && len(value) == 2:
		e.port = binary.BigEndian.Uint16(value)
	}
}

func attributes(data []byte, each func(kind uint16, value []byte)) {
	for len(data) >= 4 {
		length := int(binary.NativeEndian.Uint16(data))
		if length < 4 || length > len(data) {
			return
		}
		each(binary.NativeEndian.Uint16(data[2:])&0x3fff, data[4:length])
		data = data[min(align(length), len(data)):]
	}
}

func align(n int) int { return (n + 3) &^ 3 }

// ---- from a bucket to the numbers that are sent
type portUse struct {
	Port     uint16   `json:"port"`
	Hosts    int      `json:"hosts"`
	Failed   int      `json:"failed"`
	Examples []string `json:"examples"`
}

type targetUse struct {
	Host        string `json:"host"`
	Connections int    `json:"connections"`
	Ports       int    `json:"ports"`
	Failed      int    `json:"failed"`
}

const (
	worthTelling = 5 // hosts per port or ports per host; below that nothing is sent
	atMost       = 10
	examples     = 5
)

func (b *bucket) summary() ([]portUse, []targetUse) {
	ports, targets := map[uint16]*portUse{}, map[address]*targetUse{}
	for p, u := range b.pairs {
		port, target := ports[p.port], targets[p.host]
		if port == nil {
			port = &portUse{Port: p.port, Examples: []string{}}
			ports[p.port] = port
		}
		if target == nil {
			target = &targetUse{}
			targets[p.host] = target
		}
		port.Hosts++
		target.Ports++
		target.Connections += int(u.count)
		if !u.answered {
			port.Failed++
			target.Failed++
			if len(port.Examples) < examples {
				port.Examples = append(port.Examples, p.host.String())
			}
		}
	}
	var outPorts []portUse
	for _, p := range ports {
		if p.Hosts >= worthTelling {
			slices.Sort(p.Examples)
			outPorts = append(outPorts, *p)
		}
	}
	var outTargets []targetUse
	for host, t := range targets {
		if t.Ports >= worthTelling || t.Connections >= 100 {
			t.Host = host.String()
			outTargets = append(outTargets, *t)
		}
	}
	return top(outPorts, func(p portUse) (int, int) { return p.Failed, p.Hosts }),
		top(outTargets, func(t targetUse) (int, int) { return t.Failed, t.Connections })
}

// top keeps the five highest by the first number and fills up by the second, so that much harmless
// traffic cannot push a scan out of the list.
func top[T any](all []T, rank func(T) (int, int)) []T {
	by := func(second bool) func(a, b T) int {
		return func(a, b T) int {
			a1, a2 := rank(a)
			b1, b2 := rank(b)
			if second {
				return b2 - a2
			}
			return b1 - a1
		}
	}
	slices.SortFunc(all, by(false))
	if len(all) > atMost {
		slices.SortFunc(all[atMost/2:], by(true))
		all = all[:atMost]
	}
	if all == nil {
		return []T{}
	}
	return all
}
