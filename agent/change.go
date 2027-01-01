package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"runtime"
	"strings"
)

// What changes a container. Only Incus: LXD is read only (ADR-016).

func instancePath(name string) string { return "/1.0/instances/" + url.PathEscape(name) }

// send asks the runtime to change something and waits until it is done.
func (l *lxc) send(ctx context.Context, method, path string, body any, header map[string]string) error {
	var data []byte
	switch b := body.(type) {
	case []byte: // the content of a file
		data = b
	default:
		var err error
		if data, err = json.Marshal(body); err != nil {
			return err
		}
	}
	req, err := http.NewRequestWithContext(ctx, method, "http://"+l.kind+path, bytes.NewReader(data))
	if err != nil {
		return err
	}
	for k, v := range header {
		req.Header.Set(k, v)
	}
	res, err := l.http.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	var answer struct {
		Operation string `json:"operation"`
		Error     string `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(res.Body, 1<<20)).Decode(&answer); err != nil {
		return err
	}
	switch {
	case res.StatusCode == http.StatusPreconditionFailed:
		return errors.New("somebody else changed this container at the same moment; try again")
	case res.StatusCode >= 400:
		return errors.New(answer.Error)
	case res.StatusCode != http.StatusAccepted:
		return nil
	}
	for ctx.Err() == nil {
		var op struct {
			StatusCode int    `json:"status_code"`
			Err        string `json:"err"`
		}
		if err := l.get(ctx, answer.Operation+"/wait?timeout=10", &op); err != nil {
			return err
		}
		if op.StatusCode >= 400 {
			return errors.New(op.Err)
		}
		if op.StatusCode == http.StatusOK {
			return nil
		}
	}
	return errors.New("Incus is still working on it after two minutes")
}

func (l *lxc) power(ctx context.Context, name, action string, force bool) error {
	return l.send(ctx, http.MethodPut, instancePath(name)+"/state", map[string]any{
		"action": action, "timeout": 30, "force": force, "stateful": false,
	}, nil)
}

func (l *lxc) remove(ctx context.Context, name string) error {
	var i instance
	if err := l.get(ctx, instancePath(name), &i); err != nil {
		return err
	}
	if i.Status != "Stopped" {
		return errors.New("the container still runs; only a stopped one is deleted")
	}
	return l.send(ctx, http.MethodDelete, instancePath(name), map[string]any{}, nil)
}

// edit reads a container, lets f change its own settings and writes it back, unless somebody else
// changed it in between. Everything that f leaves alone stays as it is.
func (l *lxc) edit(ctx context.Context, name string, f func(i *instance, config map[string]string, devices map[string]device) error) error {
	var raw json.RawMessage
	tag, err := l.getTagged(ctx, instancePath(name), &raw)
	if err != nil {
		return err
	}
	var i instance
	var own struct {
		Architecture string            `json:"architecture"`
		Config       map[string]string `json:"config"`
		Devices      map[string]device `json:"devices"`
		Ephemeral    bool              `json:"ephemeral"`
		Profiles     []string          `json:"profiles"`
		Stateful     bool              `json:"stateful"`
		Description  string            `json:"description"`
	}
	if err := errors.Join(json.Unmarshal(raw, &i), json.Unmarshal(raw, &own)); err != nil {
		return err
	}
	if own.Config == nil {
		own.Config = map[string]string{}
	}
	if own.Devices == nil {
		own.Devices = map[string]device{}
	}
	if err := f(&i, own.Config, own.Devices); err != nil {
		return err
	}
	return l.send(ctx, http.MethodPut, instancePath(name), own, map[string]string{"If-Match": tag})
}

var notInNote = regexp.MustCompile(`[\x00-\x1f\x7f]`)

func (l *lxc) changePorts(ctx context.Context, name string, c change) error {
	var all []instance
	if err := l.get(ctx, "/1.0/instances?recursion=1", &all); err != nil {
		return err
	}
	var used []occupied
	for _, i := range all {
		if i.Name == name {
			continue
		}
		for _, d := range i.ExpandedDevices {
			used = append(used, occupiedBy(d, i.Name)...)
		}
	}
	return l.edit(ctx, name, func(i *instance, _ map[string]string, devices map[string]device) error {
		for _, r := range c.Remove {
			found := false
			for key, d := range devices {
				if d["type"] == "proxy" && d["listen"] == r.Protocol+":"+r.Listen {
					delete(devices, key)
					found = true
				}
			}
			if !found {
				return fmt.Errorf("there is no rule for %s %s in this container's own settings", r.Protocol, r.Listen)
			}
		}
		// The address of the existing rules, or that of the server's card.
		host, inside := "", ""
		for _, d := range i.ExpandedDevices {
			switch {
			case d["type"] == "proxy" && d["nat"] == "true" && host == "":
				_, listen, _ := strings.Cut(d["listen"], ":")
				if h, _, err := net.SplitHostPort(listen); err == nil && strings.Contains(h, ".") {
					host = h
				}
			case d["type"] == "nic" && d["ipv4.address"] != "" && d["ipv4.address"] != "none":
				inside = d["ipv4.address"]
			}
		}
		if host == "" {
			for _, a := range addressesOf(outside(read("/proc/net/route"))) {
				if strings.Contains(a, ".") {
					host = a
					break
				}
			}
		}
		for _, d := range devices {
			used = append(used, occupiedBy(d, "this container")...)
		}
		server := listening()
		for _, p := range c.Add {
			if p.Protocol != "tcp" && p.Protocol != "udp" {
				return fmt.Errorf("unknown protocol %q", p.Protocol)
			}
			first, last, err := portRange(p.External)
			if err != nil {
				return err
			}
			a, b, err := portRange(p.Internal)
			if err != nil {
				return err
			}
			if a != b && b-a != last-first {
				return fmt.Errorf("%s and %s are not equally many ports", p.External, p.Internal)
			}
			if by := clash(used, p.Protocol, first, last); by != "" {
				return fmt.Errorf("%s %s is used by %s", p.Protocol, p.External, by)
			}
			if by := clash(server, p.Protocol, first, last); by != "" {
				return fmt.Errorf("%s %s is used by %s", p.Protocol, p.External, by)
			}
			d := device{"type": "proxy", "listen": p.Protocol + ":0.0.0.0:" + p.External, "connect": p.Protocol + ":127.0.0.1:" + p.Internal}
			if inside != "" && host != "" { // the container then sees the real address of a visitor
				d["listen"], d["connect"] = p.Protocol+":"+host+":"+p.External, p.Protocol+":"+inside+":"+p.Internal
				d["nat"] = "true"
			}
			if note := strings.TrimSpace(notInNote.ReplaceAllString(p.Note, " ")); note != "" {
				d["user.note"] = short(note)
			}
			devices["kf-"+p.Protocol+"-"+p.External] = d
			used = append(used, occupied{p.Protocol, first, last, "another new rule"})
		}
		return nil
	})
}

func occupiedBy(d device, name string) []occupied {
	if d["type"] != "proxy" {
		return nil
	}
	protocol, listen, _ := strings.Cut(d["listen"], ":")
	first, last, err := portRange(listen[strings.LastIndex(listen, ":")+1:])
	if err != nil {
		return nil
	}
	return []occupied{{protocol, first, last, name}}
}

func (l *lxc) changeLimits(ctx context.Context, name string, c change) error {
	f := hostFacts()
	if c.CPU < 0 || c.CPU > f.CPUs {
		return fmt.Errorf("this server has %d processors", runtime.NumCPU())
	}
	size := c.Memory << 20
	if c.Memory != 0 && (c.Memory < 64 || size > f.Memory) {
		return fmt.Errorf("memory must be between 64 MiB and %d MiB", f.Memory>>20)
	}
	if used, _ := memoryOf(groupOf(name)); size > 0 && uint64(size) < used+used/10 {
		return fmt.Errorf("the container uses %d MiB right now; with less it would lose programs", used>>20)
	}
	return l.edit(ctx, name, func(_ *instance, config map[string]string, _ map[string]device) error {
		if c.CPU > 0 {
			config["limits.cpu"] = fmt.Sprint(c.CPU)
		}
		if c.Memory > 0 {
			config["limits.memory"] = fmt.Sprintf("%dMiB", c.Memory)
		}
		return nil
	})
}

var publicKey = regexp.MustCompile(`^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]{60,}( [ -~]{1,100})?$`)

// addKey lets the owner of an SSH key log in as root, without a password.
func (l *lxc) addKey(ctx context.Context, name, key string) error {
	if len(key) > 3000 || !publicKey.MatchString(key) {
		return errors.New("this is not a public SSH key")
	}
	files := instancePath(name) + "/files?path="
	known, err := l.file(ctx, files+"/root/.ssh/authorized_keys")
	if err != nil {
		return err
	}
	for line := range strings.Lines(known) {
		if strings.TrimSpace(line) == key {
			return nil
		}
	}
	write := "append"
	switch {
	case known == "":
		write = "overwrite" // Incus appends only to a file that is there
	case !strings.HasSuffix(known, "\n"):
		key = "\n" + key
	}
	own := func(kind, mode string) map[string]string {
		return map[string]string{"Content-Type": "application/octet-stream", "X-Incus-uid": "0", "X-Incus-gid": "0", "X-Incus-type": kind, "X-Incus-mode": mode, "X-Incus-write": write}
	}
	if known == "" {
		if err := l.send(ctx, http.MethodPost, files+"/root/.ssh", []byte{}, own("directory", "0700")); err != nil {
			return err
		}
	}
	return l.send(ctx, http.MethodPost, files+"/root/.ssh/authorized_keys", []byte(key+"\n"), own("file", "0600"))
}

// file is the text of a file in the container, empty if there is none.
func (l *lxc) file(ctx context.Context, path string) (string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+l.kind+path, nil)
	if err != nil {
		return "", err
	}
	res, err := l.http.Do(req)
	if err != nil {
		return "", err
	}
	defer res.Body.Close()
	data, err := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	if res.StatusCode == http.StatusNotFound {
		return "", err
	}
	if err == nil && res.StatusCode != http.StatusOK {
		err = fmt.Errorf("the file cannot be read (%d)", res.StatusCode)
	}
	return string(data), err
}
