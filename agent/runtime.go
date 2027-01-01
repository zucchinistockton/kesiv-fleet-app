package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

// A driver reads one container runtime. The rest of the agent does not know which one it is.
// What changes something is in change.go, and reached only through a signed order.
type driver interface {
	facts(ctx context.Context) (runtimeFacts, error)
	list(ctx context.Context) ([]container, error)
}

type runtimeFacts struct {
	Kind    string `json:"kind"`
	Version string `json:"version"`
	Changes bool   `json:"changes"` // can this driver change anything?
}

type portRule struct {
	Protocol string `json:"protocol"`
	Listen   string `json:"listen"`
	Connect  string `json:"connect"`
	NAT      bool   `json:"nat"`
	Note     string `json:"note"`
}

type limits struct {
	CPU       string `json:"cpu"`
	Memory    string `json:"memory"`
	Disk      string `json:"disk"`
	Processes string `json:"processes"`
	Ingress   string `json:"ingress"`
	Egress    string `json:"egress"`
}

type container struct {
	Name      string     `json:"name"`
	Runtime   string     `json:"runtime"`
	State     string     `json:"state"`
	VM        bool       `json:"vm"`
	Image     string     `json:"image"`
	CreatedAt *time.Time `json:"created_at"`
	Autostart bool       `json:"autostart"`
	Addresses []string   `json:"addresses"`
	Limits    limits     `json:"limits"`
	Ports     []portRule `json:"ports"`
	Secrets   []string   `json:"secrets"`
	Managed   bool       `json:"managed"` // may the console change it?

	// For measuring; not sent.
	cards    []string // the host's end of its network cards
	assigned []string // addresses that the runtime gives it
	disk     *float64 // percent of its limit
	now      taken
}

// Where the runtimes put their socket. A host can have both, one of them often empty.
var sockets = []struct{ kind, path string }{
	{"incus", "/var/lib/incus/unix.socket"},
	{"lxd", "/var/snap/lxd/common/lxd/unix.socket"},
	{"lxd", "/var/lib/lxd/unix.socket"},
}

func findRuntimes() []driver {
	var found []driver
	for _, s := range sockets {
		if info, err := os.Stat(s.path); err == nil && info.Mode()&os.ModeSocket != 0 {
			found = append(found, newLXC(s.kind, s.path))
		}
	}
	return found
}

// lxc talks to Incus or LXD. Both kept the same API for everything that is read here.
type lxc struct {
	kind string
	http *http.Client
}

// Incus and LXD take the next connection only after the first byte of the one before. A connection
// that says nothing therefore stops the whole runtime, for everybody. Go keeps such spare
// connections for reuse, so nothing is kept here: one connection for one question, closed at once,
// and dead after patience whatever happens.
const patience = 20 * time.Second

func newLXC(kind, socket string) *lxc {
	dial := func(ctx context.Context, _, _ string) (net.Conn, error) {
		conn, err := (&net.Dialer{}).DialContext(ctx, "unix", socket)
		if err != nil {
			return nil, err
		}
		time.AfterFunc(patience, func() { conn.Close() })
		return conn, nil
	}
	return &lxc{kind, &http.Client{
		Timeout:   patience,
		Transport: &http.Transport{DialContext: dial, DisableKeepAlives: true},
	}}
}

// get only asks.
func (l *lxc) get(ctx context.Context, path string, into any) error {
	_, err := l.getTagged(ctx, path, into)
	return err
}

// getTagged also returns the version of what it read, for a change that must not overwrite another.
func (l *lxc) getTagged(ctx context.Context, path string, into any) (string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+l.kind+path, nil)
	if err != nil {
		return "", err
	}
	res, err := l.http.Do(req)
	if err != nil {
		return "", err
	}
	defer res.Body.Close()
	var envelope struct {
		Metadata json.RawMessage `json:"metadata"`
		Error    string          `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(res.Body, 64<<20)).Decode(&envelope); err != nil {
		return "", err
	}
	if res.StatusCode != http.StatusOK {
		return "", fmt.Errorf("%s: %s", path, envelope.Error)
	}
	return res.Header.Get("ETag"), json.Unmarshal(envelope.Metadata, into)
}

func (l *lxc) facts(ctx context.Context) (runtimeFacts, error) {
	var server struct {
		Environment struct {
			ServerVersion string `json:"server_version"`
		} `json:"environment"`
	}
	err := l.get(ctx, "/1.0", &server)
	return runtimeFacts{Kind: l.kind, Version: server.Environment.ServerVersion, Changes: l.kind == "incus"}, err
}

type device map[string]string

type instance struct {
	Name            string            `json:"name"`
	Type            string            `json:"type"`
	Status          string            `json:"status"`
	CreatedAt       time.Time         `json:"created_at"`
	ExpandedConfig  map[string]string `json:"expanded_config"`
	ExpandedDevices map[string]device `json:"expanded_devices"`
	State           *struct {
		Processes int64      `json:"processes"`
		StartedAt *time.Time `json:"started_at"`
		Disk      map[string]struct {
			Usage int64 `json:"usage"`
			Total int64 `json:"total"`
		} `json:"disk"`
		Network map[string]struct {
			Addresses []struct {
				Address string `json:"address"`
				Scope   string `json:"scope"`
			} `json:"addresses"`
		} `json:"network"`
	} `json:"state"`
}

func (l *lxc) list(ctx context.Context) ([]container, error) {
	var found []instance
	if err := l.get(ctx, "/1.0/instances?recursion=2", &found); err != nil {
		return nil, err
	}
	out := make([]container, 0, len(found))
	for _, i := range found {
		out = append(out, l.describe(i))
	}
	slices.SortFunc(out, func(a, b container) int { return strings.Compare(a.Name, b.Name) })
	return out, nil
}

var (
	// Values of settings with such a name are passwords that somebody left in plain text.
	secretName = regexp.MustCompile(`(?i)passw|secret|token|private`)
	cardName   = regexp.MustCompile(`^volatile\.[^.]+\.host_name$`)
	safeCard   = regexp.MustCompile(`^[A-Za-z0-9_-]{1,15}$`)
	states     = map[string]string{"Running": "running", "Stopped": "stopped", "Frozen": "frozen"}
)

// describe picks the settings that are known to be harmless. Everything under "user." stays here:
// only the names of suspicious ones are reported.
func (l *lxc) describe(i instance) container {
	c := container{
		Name: i.Name, Runtime: l.kind, State: states[i.Status], VM: i.Type == "virtual-machine",
		Image: short(i.ExpandedConfig["image.description"]), Autostart: i.ExpandedConfig["boot.autostart"] == "true",
		Addresses: []string{}, Ports: []portRule{}, Secrets: []string{},
		Limits: limits{
			CPU: i.ExpandedConfig["limits.cpu"], Memory: i.ExpandedConfig["limits.memory"],
			Processes: i.ExpandedConfig["limits.processes"],
		},
	}
	if allowance := i.ExpandedConfig["limits.cpu.allowance"]; allowance != "" {
		c.Limits.CPU = strings.TrimSpace(c.Limits.CPU + " " + allowance)
	}
	if c.State == "" {
		c.State = "error"
	}
	if !i.CreatedAt.IsZero() {
		c.CreatedAt = &i.CreatedAt
	}
	for name := range i.ExpandedConfig {
		if strings.HasPrefix(name, "user.") && secretName.MatchString(name) && len(c.Secrets) < 20 {
			c.Secrets = append(c.Secrets, short(name))
		}
	}
	slices.Sort(c.Secrets)
	for name, value := range i.ExpandedConfig {
		if cardName.MatchString(name) && safeCard.MatchString(value) {
			c.cards = append(c.cards, value)
		}
	}
	for _, d := range i.ExpandedDevices {
		switch d["type"] {
		case "disk":
			if d["path"] == "/" {
				c.Limits.Disk = d["size"]
			}
		case "nic":
			c.Limits.Ingress, c.Limits.Egress = d["limits.ingress"], d["limits.egress"]
			for _, key := range []string{"ipv4.address", "ipv6.address"} {
				if d[key] != "" && d[key] != "none" {
					c.assigned = append(c.assigned, d[key])
				}
			}
		case "proxy":
			protocol, listen, _ := strings.Cut(d["listen"], ":")
			_, connect, _ := strings.Cut(d["connect"], ":")
			if len(c.Ports) < 300 {
				c.Ports = append(c.Ports, portRule{protocol, short(listen), short(connect), d["nat"] == "true", short(d["user.note"])})
			}
		}
	}
	slices.SortFunc(c.Ports, func(a, b portRule) int { return strings.Compare(a.Protocol+a.Listen, b.Protocol+b.Listen) })
	if i.State != nil {
		d := i.State.Disk["root"]
		c.now = taken{Disk: max(0, d.Usage), DiskLimit: max(0, d.Total), Processes: max(0, i.State.Processes)}
		if at := i.State.StartedAt; at != nil && at.Year() > 2000 {
			c.now.StartedAt = at
		}
		if d.Total > 0 && d.Usage > 0 {
			c.disk = percent(float64(d.Usage), float64(d.Total))
		}
		for name, n := range i.State.Network {
			for _, a := range n.Addresses {
				if name != "lo" && a.Scope == "global" && len(c.Addresses) < 16 {
					c.Addresses = append(c.Addresses, a.Address)
				}
			}
		}
	}
	slices.Sort(c.Addresses)
	return c
}
