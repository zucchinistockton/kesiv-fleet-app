package main

import (
	"bufio"
	"context"
	"crypto/ecdsa"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// An order changes one container. It counts only if the console signed it: the process that talks
// to the servers cannot make one up. And it is carried out only for containers that root on this
// server has named with "kesiv-agent manage", so even a stolen console cannot touch the others.
type order struct {
	ID        string    `json:"id"`
	Node      string    `json:"node"`
	Until     time.Time `json:"until"`
	Container string    `json:"container"`
	Action    string    `json:"action"`
	Args      change    `json:"args"`
}

type change struct {
	Add    []newPort `json:"add,omitempty"`
	Remove []oldPort `json:"remove,omitempty"`
	CPU    int       `json:"cpu,omitempty"`
	Memory int64     `json:"memory,omitempty"` // MiB
	Key    string    `json:"key,omitempty"`
}

type newPort struct {
	Protocol string `json:"protocol"`
	External string `json:"external"` // "20022" or "30000-30019"
	Internal string `json:"internal"`
	Note     string `json:"note"`
}

type oldPort struct {
	Protocol string `json:"protocol"`
	Listen   string `json:"listen"`
}

type signedOrder struct {
	Order     string `json:"order"`
	Signature string `json:"signature"`
}

type result struct {
	ID    string `json:"id"`
	OK    bool   `json:"ok"`
	Error string `json:"error"`
}

const (
	ordersFile   = "orders.json"
	managedFile  = "managed"
	deletesAHour = 3
)

// ---------------------------------------------------------------- which containers
func managed(dir string) map[string]bool {
	names := map[string]bool{}
	for line := range strings.Lines(read(filepath.Join(dir, managedFile))) {
		if name := strings.TrimSpace(line); name != "" {
			names[name] = true
		}
	}
	return names
}

func setManaged(dir, name string, on bool) error {
	names := managed(dir)
	if names[name] = true; !on {
		delete(names, name)
	}
	list := make([]string, 0, len(names))
	for n := range names {
		list = append(list, n)
	}
	slices.Sort(list)
	return store(dir, managedFile, []byte(strings.Join(append(list, ""), "\n")))
}

// manage is run by root on the server, never by an order.
func manage(ctx context.Context, dir, name string, on bool) error {
	if _, err := os.Stat(filepath.Join(dir, "identity.pem")); err != nil {
		return errors.New("this server is not connected yet")
	}
	if on {
		r := gather(ctx, findRuntimes())
		at := slices.IndexFunc(r.Containers, func(c container) bool { return c.Name == name })
		if at < 0 {
			return fmt.Errorf("there is no container %q here", name)
		}
		if r.Containers[at].Runtime != "incus" {
			return errors.New("only containers of Incus can be changed; LXD is read only")
		}
		if g, known := r.Guard[name]; known && g.ExpiresAt != nil {
			return fmt.Errorf("%s still decides over %s: two programs must not manage one container", guardFile, name)
		}
	}
	if err := setManaged(dir, name, on); err != nil {
		return err
	}
	if on {
		fmt.Printf("The console may now change %s, and delete it. Undo: kesiv-agent unmanage %s\n", name, name)
	} else {
		fmt.Printf("The console can no longer change %s.\n", name)
	}
	return nil
}

// ---------------------------------------------------------------- receiving
type executor struct {
	dir     string
	wake    chan<- struct{} // something changed: report at once
	runtime func() *lxc
	// Remembered on disk, so that no order runs twice, whatever is sent again.
	Done    map[string]time.Time `json:"done"`
	Deleted []time.Time          `json:"deleted"`
}

func newExecutor(dir string, wake chan<- struct{}) *executor {
	e := &executor{dir: dir, wake: wake, runtime: func() *lxc {
		for _, d := range findRuntimes() {
			if l, ok := d.(*lxc); ok && l.kind == "incus" {
				return l
			}
		}
		return nil
	}}
	_ = json.Unmarshal([]byte(read(filepath.Join(dir, ordersFile))), e)
	if e.Done == nil {
		e.Done = map[string]time.Time{}
	}
	return e
}

// listen asks for orders and holds the line; without a managed container it stays silent.
func (e *executor) listen(ctx context.Context) {
	var results []result
	for ctx.Err() == nil {
		if len(managed(e.dir)) == 0 && len(results) == 0 {
			sleep(ctx, 15*time.Second)
			continue
		}
		var answer struct {
			Orders []signedOrder `json:"orders"`
		}
		c, err := openClient(e.dir) // the certificate may have been renewed
		if err == nil {
			ask := map[string]any{"results": append([]result{}, results...)}
			if err = c.post(ctx, "orders", ask, &answer); err != nil && !errors.Is(err, errRefused) {
				err = c.post(ctx, "orders", ask, &answer) // new connections get lost now and then
			}
		}
		if err != nil {
			if ctx.Err() == nil {
				log.Printf("asking for orders failed: %v", err)
			}
			sleep(ctx, 20*time.Second)
			continue
		}
		results = nil
		for _, s := range answer.Orders {
			r := e.carryOut(ctx, c, s)
			log.Printf("order %s: ok=%v %s", r.ID, r.OK, r.Error)
			results = append(results, r)
		}
		if len(results) > 0 {
			select {
			case e.wake <- struct{}{}:
			default:
			}
		}
	}
}

// verify returns the order only if the authority of this server's console signed it for this server.
func (c *client) verify(s signedOrder, now time.Time) (o order, err error) {
	signature, err := base64.StdEncoding.DecodeString(s.Signature)
	if err != nil {
		return o, err
	}
	key, ok := c.authority.PublicKey.(*ecdsa.PublicKey)
	sum := sha256.Sum256([]byte("kesiv-order-v1\n" + s.Order))
	if !ok || !ecdsa.VerifyASN1(key, sum[:], signature) {
		return o, errors.New("the console did not sign this order")
	}
	if err := json.Unmarshal([]byte(s.Order), &o); err != nil {
		return o, err
	}
	if c.leaf.Subject.CommonName != "node:"+o.Node {
		return o, errors.New("this order is for another server")
	}
	if now.After(o.Until) || o.Until.Sub(now) > time.Hour {
		return o, errors.New("this order is too old, or the clock of this server is wrong")
	}
	return o, nil
}

func (e *executor) carryOut(ctx context.Context, c *client, s signedOrder) result {
	now := time.Now()
	o, err := c.verify(s, now)
	if err == nil {
		err = e.once(o, now)
	}
	if err == nil {
		// An order that has begun is finished, also when the service stops.
		work, cancel := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Minute)
		defer cancel()
		err = e.do(work, o)
	}
	if err != nil {
		return result{ID: o.ID, Error: short(err.Error())}
	}
	return result{ID: o.ID, OK: true}
}

// once writes the order down before it is carried out.
func (e *executor) once(o order, now time.Time) error {
	if !managed(e.dir)[o.Container] {
		return fmt.Errorf("the console may not change %s: root on this server has to allow it", o.Container)
	}
	if _, known := e.Done[o.ID]; known {
		return errors.New("this order was carried out before")
	}
	for id, until := range e.Done {
		if now.Sub(until) > time.Hour {
			delete(e.Done, id)
		}
	}
	e.Done[o.ID] = o.Until
	if o.Action == "delete" {
		e.Deleted = slices.DeleteFunc(e.Deleted, func(t time.Time) bool { return now.Sub(t) > time.Hour })
		if len(e.Deleted) >= deletesAHour {
			return fmt.Errorf("this server allows %d deletions an hour", deletesAHour)
		}
		e.Deleted = append(e.Deleted, now)
	}
	data, err := json.Marshal(e)
	if err != nil {
		return err
	}
	return store(e.dir, ordersFile, data)
}

func (e *executor) do(ctx context.Context, o order) error {
	l := e.runtime()
	if l == nil {
		return errors.New("Incus does not run here")
	}
	switch o.Action {
	case "start", "stop", "restart":
		return l.power(ctx, o.Container, o.Action, false)
	case "kill":
		return l.power(ctx, o.Container, "stop", true)
	case "ports":
		return l.changePorts(ctx, o.Container, o.Args)
	case "limits":
		return l.changeLimits(ctx, o.Container, o.Args)
	case "key":
		return l.addKey(ctx, o.Container, o.Args.Key)
	case "delete":
		if err := l.remove(ctx, o.Container); err != nil {
			return err
		}
		return setManaged(e.dir, o.Container, false) // a new one with this name is another container
	}
	return fmt.Errorf("unknown action %q: this agent may be too old", o.Action)
}

// ---------------------------------------------------------------- ports
var portText = regexp.MustCompile(`^[1-9][0-9]{0,4}(-[1-9][0-9]{0,4})?$`)

func portRange(text string) (first, last int, err error) {
	if !portText.MatchString(text) {
		return 0, 0, fmt.Errorf("%q is not a port", text)
	}
	a, b, isRange := strings.Cut(text, "-")
	first, _ = strconv.Atoi(a)
	if last = first; isRange {
		last, _ = strconv.Atoi(b)
	}
	if last < first || last > 65535 || last-first > 999 {
		return 0, 0, fmt.Errorf("%q is not a range of at most 1000 ports", text)
	}
	return first, last, nil
}

type occupied struct {
	protocol    string
	first, last int
	by          string
}

func clash(all []occupied, protocol string, first, last int) string {
	for _, t := range all {
		if t.protocol == protocol && first <= t.last && t.first <= last {
			return t.by
		}
	}
	return ""
}

// listening are the ports that programs of the server itself use. A rule on such a port would take
// it away from them, for example from the server's own SSH.
func listening() []occupied {
	var out []occupied
	for _, file := range []string{"tcp", "tcp6", "udp", "udp6"} {
		lines := bufio.NewScanner(strings.NewReader(read("/proc/net/" + file)))
		for lines.Scan() {
			f := strings.Fields(lines.Text())
			if len(f) < 4 {
				continue
			}
			protocol := strings.TrimSuffix(file, "6")
			if protocol == "tcp" && f[3] != "0A" || protocol == "udp" && f[3] != "07" {
				continue
			}
			_, hex, _ := strings.Cut(f[1], ":")
			if port, err := strconv.ParseInt(hex, 16, 32); err == nil {
				out = append(out, occupied{protocol, int(port), int(port), "the server itself"})
			}
		}
	}
	return out
}
