package main

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const twoContainers = `[
 {"name":"c2","type":"container","status":"Stopped","created_at":"2026-12-01T10:00:00Z",
  "expanded_config":{"limits.memory":"512MiB","boot.autostart":"false"},
  "expanded_devices":{"root":{"type":"disk","path":"/","pool":"default"},"web":{"type":"proxy","listen":"tcp:203.0.113.5:20300","connect":"tcp:10.0.3.6:80"}}},
 {"name":"c1","type":"container","status":"Running","created_at":"2026-12-01T10:00:00Z",
  "expanded_config":{"limits.cpu":"2","limits.cpu.allowance":"50%","limits.memory":"1GiB","limits.processes":"500",
    "boot.autostart":"true","image.description":"Debian trixie","user.vps-lxc.password":"HUNTER2-VALUE","user.note":"mine"},
  "expanded_devices":{
    "root":{"type":"disk","path":"/","pool":"default","size":"20GiB"},
    "eth0":{"type":"nic","network":"lxdbr0","limits.egress":"100Mbit","ipv4.address":"10.0.3.5"},
    "ssh":{"type":"proxy","listen":"tcp:203.0.113.5:20123","connect":"tcp:0.0.0.0:22","nat":"true"},
    "hy2":{"type":"proxy","listen":"udp:0.0.0.0:30000-30019","connect":"udp:127.0.0.1:30000-30019"}},
  "state":{"network":{"lo":{"addresses":[{"address":"127.0.0.1","scope":"local"}]},
    "eth0":{"addresses":[{"address":"10.0.3.5","scope":"global"},{"address":"fe80::1","scope":"link"}]}}}}]`

// What a test wants to see of a change; the fake runtime does not change anything.
var onWrite func(*http.Request)

// fakeRuntime answers like Incus and remembers how it was asked.
func fakeRuntime(t *testing.T, kind string) (driver, *[]string) {
	t.Helper()
	socket := filepath.Join(t.TempDir(), "s")
	l, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	var methods []string
	mux := http.NewServeMux()
	answer := func(w http.ResponseWriter, body string) {
		_, _ = w.Write([]byte(`{"type":"sync","status_code":200,"metadata":` + body + `}`))
	}
	mux.HandleFunc("/1.0", func(w http.ResponseWriter, r *http.Request) {
		answer(w, `{"environment":{"server_version":"6.0.4"}}`)
	})
	mux.HandleFunc("/1.0/instances", func(w http.ResponseWriter, r *http.Request) { answer(w, twoContainers) })
	mux.HandleFunc("/1.0/instances/c1", func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPut {
			onWrite(r)
			answer(w, "{}")
			return
		}
		var all []map[string]any
		_ = json.Unmarshal([]byte(twoContainers), &all)
		c := all[1]
		c["config"] = c["expanded_config"]
		devices := map[string]any{}
		for name, d := range c["expanded_devices"].(map[string]any) {
			if name == "ssh" || name == "hy2" {
				devices[name] = d
			}
		}
		c["devices"] = devices
		text, _ := json.Marshal(c)
		w.Header().Set("ETag", "v1")
		answer(w, string(text))
	})
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		methods = append(methods, r.Method)
		mux.ServeHTTP(w, r)
	}))
	server.Listener = l
	server.Start()
	t.Cleanup(server.Close)
	return newLXC(kind, socket), &methods
}

func TestReadingChangesNothing(t *testing.T) {
	for _, kind := range []string{"incus", "lxd"} {
		d, methods := fakeRuntime(t, kind)
		checkDriver(t, d, kind)
		found, err := d.list(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		c := found[0]
		if c.Name != "c1" || c.State != "running" || !c.Autostart || c.Addresses[0] != "10.0.3.5" || len(c.Addresses) != 1 {
			t.Errorf("c1 is described wrongly: %+v", c)
		}
		if want := (limits{"2 50%", "1GiB", "20GiB", "500", "", "100Mbit"}); c.Limits != want {
			t.Errorf("limits %+v, want %+v", c.Limits, want)
		}
		if want := (portRule{"tcp", "203.0.113.5:20123", "0.0.0.0:22", true, ""}); c.Ports[0] != want {
			t.Errorf("port %+v, want %+v", c.Ports[0], want)
		}
		if !slices.Equal(c.Secrets, []string{"user.vps-lxc.password"}) {
			t.Errorf("secrets %v", c.Secrets)
		}
		for _, m := range *methods {
			if m != http.MethodGet {
				t.Errorf("the driver sent %s", m)
			}
		}
	}
}

// checkDriver is the contract every driver keeps, a fake one or a real one (issue 13).
func checkDriver(t *testing.T, d driver, kind string) {
	t.Helper()
	f, err := d.facts(context.Background())
	if err != nil || f.Kind != kind || f.Version == "" {
		t.Fatalf("facts: %+v, %v", f, err)
	}
	if f.Changes != (kind == "incus") {
		t.Error("only containers of Incus can be changed")
	}
	found, err := d.list(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if !slices.IsSortedFunc(found, func(a, b container) int { return strings.Compare(a.Name, b.Name) }) {
		t.Error("containers are not sorted")
	}
	for _, c := range found {
		if c.Name == "" || c.Runtime != kind || !slices.Contains([]string{"running", "stopped", "frozen", "error"}, c.State) {
			t.Errorf("container %+v", c)
		}
		if c.Ports == nil || c.Addresses == nil || c.Secrets == nil {
			t.Errorf("%s: an empty list must not become null", c.Name)
		}
	}
}

func TestNoValueOfASecretIsReported(t *testing.T) {
	d, _ := fakeRuntime(t, "incus")
	realFile := guardFile
	t.Cleanup(func() { guardFile = realFile })
	guardFile = filepath.Join(t.TempDir(), "lifecycle.json")
	content := `{"containers":{"c1":{"expires_at":"2027-01-01","expiry_grace_days":3,"password":"HUNTER2-VALUE","note":"private"}}}`
	if err := os.WriteFile(guardFile, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	r := gather(context.Background(), []driver{d})
	text, err := json.Marshal(r)
	if err != nil {
		t.Fatal(err)
	}
	for _, hidden := range []string{"HUNTER2", "mine", "private"} {
		if strings.Contains(string(text), hidden) {
			t.Errorf("the report contains %q", hidden)
		}
	}
	if g := r.Guard["c1"]; *g.ExpiresAt != "2027-01-01" || *g.ExpiryGraceDays != 3 || !*g.AutoDestroy {
		t.Errorf("guard %+v", g)
	}
}

func TestOneBrokenRuntimeDoesNotHideTheOther(t *testing.T) {
	good, _ := fakeRuntime(t, "incus")
	bad := newLXC("lxd", "/nonexistent")
	r := gather(context.Background(), []driver{bad, good})
	if !r.Missed || len(r.Containers) != 2 || len(r.Facts.Gaps) != 1 || !strings.Contains(r.Facts.Gaps[0], "container runtime") {
		t.Errorf("containers %d, gaps %v", len(r.Containers), r.Facts.Gaps)
	}
}

// Runs in CI and in the lab, where a real Incus is installed.
func TestRealRuntime(t *testing.T) {
	if os.Getenv("KESIV_REAL_RUNTIME") == "" {
		t.Skip("set KESIV_REAL_RUNTIME=1 where Incus or LXD runs")
	}
	found := findRuntimes()
	if len(found) == 0 {
		t.Fatal("no runtime found")
	}
	for _, d := range found {
		checkDriver(t, d, d.(*lxc).kind)
	}
	r := gather(context.Background(), found)
	if len(r.Containers) == 0 || len(r.Facts.Gaps) != 0 {
		t.Errorf("containers %d, gaps %v", len(r.Containers), r.Facts.Gaps)
	}
	// Reading must never stop others from using the runtime. With connections kept for reuse a real
	// Incus stood still after 175 of these rounds.
	for n := range 500 {
		if r := gather(context.Background(), findRuntimes()); r.Missed {
			t.Fatalf("round %d: %v", n, r.Facts.Gaps)
		}
		if n%10 == 0 {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			_, err := findRuntimes()[0].facts(ctx)
			cancel()
			if err != nil {
				t.Fatalf("round %d: the runtime does not answer others: %v", n, err)
			}
		}
	}
}

// Incus waits for the first byte of a connection before it takes the next one. This listener
// remembers every connection, so a spare one that never says anything is found.
type watched struct {
	net.Listener
	mu    sync.Mutex
	conns []*watchedConn
}

type watchedConn struct {
	net.Conn
	spoke, closed atomic.Bool
}

func (l *watched) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	w := &watchedConn{Conn: c}
	l.mu.Lock()
	l.conns = append(l.conns, w)
	l.mu.Unlock()
	return w, nil
}

func (c *watchedConn) Read(b []byte) (int, error) {
	n, err := c.Conn.Read(b)
	if n > 0 {
		c.spoke.Store(true)
	}
	return n, err
}

func (c *watchedConn) Close() error {
	c.closed.Store(true)
	return c.Conn.Close()
}

func TestNoConnectionToTheRuntimeStaysOpen(t *testing.T) {
	socket := filepath.Join(t.TempDir(), "s")
	plain, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	l := &watched{Listener: plain}
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasPrefix(r.URL.Path, "/1.0/instances") {
			_, _ = w.Write([]byte(`{"metadata":[]}`))
			return
		}
		_, _ = w.Write([]byte(`{"metadata":{"environment":{"server_version":"6.0.4"}}}`))
	})}
	go func() { _ = server.Serve(l) }()
	defer server.Close()

	const rounds = 300
	for range rounds { // with a new client each time, like run()
		if r := gather(context.Background(), []driver{newLXC("incus", socket)}); r.Missed {
			t.Fatal(r.Facts.Gaps)
		}
	}
	time.Sleep(200 * time.Millisecond)
	l.mu.Lock()
	defer l.mu.Unlock()
	silent, open := 0, 0
	for _, c := range l.conns {
		if !c.spoke.Load() {
			silent++
		}
		if !c.closed.Load() {
			open++
		}
	}
	if silent != 0 || open != 0 || len(l.conns) != 2*rounds {
		t.Errorf("%d connections for %d questions, %d said nothing, %d are still open", len(l.conns), 2*rounds, silent, open)
	}
}
