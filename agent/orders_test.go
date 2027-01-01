package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const thisNode = "11111111-2222-4333-8444-555555555555"

func (a authority) order(t *testing.T, o order) signedOrder {
	t.Helper()
	text, err := json.Marshal(o)
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("kesiv-order-v1\n" + string(text)))
	signature, err := ecdsa.SignASN1(rand.Reader, a.key, sum[:])
	if err != nil {
		t.Fatal(err)
	}
	return signedOrder{string(text), base64.StdEncoding.EncodeToString(signature)}
}

func TestOnlyASignedOrderForAManagedContainerCounts(t *testing.T) {
	mine, other, dir := newAuthority(t), newAuthority(t), t.TempDir()
	key, _, _, _ := newKey()
	leaf, _ := x509.ParseCertificate(mine.sign(key.Public(), "node:"+thisNode, x509.ExtKeyUsageClientAuth, 1))
	c := &client{authority: mine.cert, leaf: leaf}
	d, methods := fakeRuntime(t, "incus")
	e := newExecutor(dir, nil)
	e.runtime = func() *lxc { return d.(*lxc) }
	good := order{ID: "1", Node: thisNode, Until: time.Now().Add(10 * time.Minute), Container: "c1", Action: "unknown"}
	run := func(s signedOrder) string { return e.carryOut(context.Background(), c, s).Error }
	expect := func(got, want string) {
		t.Helper()
		if !strings.Contains(got, want) {
			t.Errorf("%q, want %q", got, want)
		}
	}
	expect(run(mine.order(t, good)), "root on this server has to allow it")
	if err := setManaged(dir, "c1", true); err != nil {
		t.Fatal(err)
	}
	expect(run(other.order(t, good)), "did not sign")
	forged := mine.order(t, good)
	forged.Order = strings.Replace(forged.Order, "unknown", "delete", 1)
	expect(run(forged), "did not sign")
	late, far, elsewhere := good, good, good
	late.Until, far.Until, elsewhere.Node = time.Now().Add(-time.Second), time.Now().Add(48*time.Hour), "another"
	expect(run(mine.order(t, late)), "too old")
	expect(run(mine.order(t, far)), "too old")
	expect(run(mine.order(t, elsewhere)), "another server")
	expect(run(mine.order(t, good)), "unknown action")
	expect(run(mine.order(t, good)), "before")
	again := newExecutor(dir, nil) // after a restart
	again.runtime = e.runtime
	e = again
	expect(run(mine.order(t, good)), "before")
	if len(*methods) != 0 {
		t.Errorf("the runtime was asked: %v", *methods)
	}
	for i, want := range []string{"runs", "runs", "runs", "deletions an hour"} {
		o := good
		o.ID, o.Action = strings.Repeat("d", i+1), "delete"
		expect(run(mine.order(t, o)), want)
	}
	if err := setManaged(dir, "c1", false); err != nil || len(managed(dir)) != 0 {
		t.Errorf("%v %v", err, managed(dir))
	}
}

// The ports of a change, as they are written back to the runtime.
func changed(t *testing.T, c change) (map[string]device, error) {
	t.Helper()
	l, _ := fakeRuntime(t, "incus")
	var wrote struct {
		Devices map[string]device `json:"devices"`
		Config  map[string]string `json:"config"`
	}
	onWrite = func(r *http.Request) {
		if r.Header.Get("If-Match") != "v1" {
			t.Error("the version is missing")
		}
		_ = json.NewDecoder(r.Body).Decode(&wrote)
	}
	err := l.(*lxc).changePorts(context.Background(), "c1", c)
	if err == nil && wrote.Config["user.vps-lxc.password"] == "" {
		t.Error("a setting got lost")
	}
	return wrote.Devices, err
}

func TestPortRules(t *testing.T) {
	devices, err := changed(t, change{
		Add:    []newPort{{"tcp", "20200", "80", "web\nsite"}, {"udp", "31000-31009", "31000-31009", ""}},
		Remove: []oldPort{{"tcp", "203.0.113.5:20123"}},
	})
	if err != nil {
		t.Fatal(err)
	}
	if d := devices["kf-tcp-20200"]; d["listen"] != "tcp:203.0.113.5:20200" || d["connect"] != "tcp:10.0.3.5:80" || d["nat"] != "true" || d["user.note"] != "web site" {
		t.Errorf("%v", d)
	}
	if _, there := devices["ssh"]; there || devices["hy2"] == nil || devices["kf-udp-31000-31009"] == nil {
		t.Errorf("%v", devices)
	}
	for want, c := range map[string]change{
		"used by this container": {Add: []newPort{{"udp", "30019", "1", ""}}},
		"used by c2":             {Add: []newPort{{"tcp", "20300", "1", ""}}},
		"another new rule":       {Add: []newPort{{"tcp", "20400-20410", "1", ""}, {"tcp", "20410", "1", ""}}},
		"is not a port":          {Add: []newPort{{"tcp", "0", "1", ""}}},
		"is not a range":         {Add: []newPort{{"tcp", "70000", "1", ""}}},
		"not equally many":       {Add: []newPort{{"tcp", "20500-20505", "1-3", ""}}},
		"unknown protocol":       {Add: []newPort{{"unix", "20500", "1", ""}}},
		"no rule for":            {Remove: []oldPort{{"tcp", "0.0.0.0:1"}}},
	} {
		if _, err := changed(t, c); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%v, want %q", err, want)
		}
	}
}

func TestAKeyIsAKey(t *testing.T) {
	good := "ssh-ed25519 " + strings.Repeat("A", 68)
	for key, want := range map[string]bool{
		good: true, good + " me@home": true, good + "\nssh-rsa x": false,
		"-----BEGIN OPENSSH PRIVATE KEY-----": false, `command="x" ` + good: false,
	} {
		if publicKey.MatchString(key) != want {
			t.Errorf("%q", key)
		}
	}
}

// In the lab and in CI: every order against a real Incus, on a container made for it.
func TestRealOrders(t *testing.T) {
	name := os.Getenv("KESIV_CHANGE")
	if name == "" {
		t.Skip("set KESIV_CHANGE to a container that may be deleted")
	}
	dir := t.TempDir()
	_ = setManaged(dir, name, true)
	e := newExecutor(dir, nil)
	l, ctx := e.runtime(), context.Background()
	now := func() container {
		all, err := l.list(ctx)
		if err != nil {
			t.Fatal(err)
		}
		return find(all, name)
	}
	do := func(action string, c change) {
		t.Helper()
		if err := e.do(ctx, order{Container: name, Action: action, Args: c}); err != nil {
			t.Fatalf("%s: %v", action, err)
		}
	}
	refused := func(action string, c change, want string) {
		t.Helper()
		if err := e.do(ctx, order{Container: name, Action: action, Args: c}); err == nil || !strings.Contains(err.Error(), want) {
			t.Fatalf("%s: %v, want %q", action, err, want)
		}
	}
	do("ports", change{Add: []newPort{{"tcp", "21022", "22", "ssh"}, {"udp", "21000-21003", "5000-5003", ""}}})
	if p := now().Ports; len(p) != 2 || p[0].Note != "ssh" {
		t.Errorf("%+v", p)
	}
	refused("ports", change{Add: []newPort{{"tcp", "21022", "23", ""}}}, "used by this container")
	do("ports", change{Remove: []oldPort{{"tcp", now().Ports[0].Listen}, {"udp", now().Ports[1].Listen}}})
	do("limits", change{CPU: 1, Memory: 200})
	if c := now(); len(c.Ports) != 0 || c.Limits.CPU != "1" || c.Limits.Memory != "200MiB" {
		t.Errorf("%+v", c)
	}
	refused("limits", change{Memory: 10}, "between")
	refused("limits", change{CPU: 999}, "processors")
	key := "ssh-ed25519 " + strings.Repeat("B", 68)
	for _, k := range []string{key, key + " two", key} {
		do("key", change{Key: k})
	}
	text, err := l.file(ctx, instancePath(name)+"/files?path=/root/.ssh/authorized_keys")
	if err != nil || strings.Count(text, key) != 2 {
		t.Errorf("%v %q", err, text)
	}
	refused("delete", change{}, "still runs")
	do("restart", change{})
	do("stop", change{})
	if now().State != "stopped" {
		t.Error("it still runs")
	}
	do("start", change{})
	do("kill", change{})
	do("delete", change{})
	if now().Name != "" || len(managed(dir)) != 0 {
		t.Error("it is still there")
	}
	if _, err := os.Stat(filepath.Join(dir, managedFile)); err != nil {
		t.Error(err)
	}
}
