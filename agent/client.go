package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// The name in the controller's certificate, whatever address is dialled.
const controllerName = "fleet-controller"

const maxBody = 1_900_000 // the controller takes 2 MiB

var (
	errRefused  = errors.New("not accepted")
	errTooLarge = errors.New("the report is too large")
)

type client struct {
	dir     string
	address string
	http    *http.Client
	leaf    *x509.Certificate
	// The console's authority, pinned at the connection of this server.
	authority *x509.Certificate
}

type token struct{ id, secret, pin string }

func parseToken(s string) (token, error) {
	parts := strings.Split(s, ".")
	if len(parts) != 3 || len(parts[0]) != 32 || len(parts[1]) < 20 || len(parts[2]) != 64 {
		return token{}, errors.New("this is not a token from the console")
	}
	return token{parts[0], parts[1], parts[2]}, nil
}

// pinned trusts exactly one authority: the one whose fingerprint is in the token.
func pinned(pin string, found **x509.Certificate) *tls.Config {
	return &tls.Config{
		MinVersion: tls.VersionTLS13,
		// The chain is checked below against the pin, not against the system's authorities.
		InsecureSkipVerify: true,
		VerifyConnection: func(cs tls.ConnectionState) error {
			for _, cert := range cs.PeerCertificates {
				sum := sha256.Sum256(cert.Raw)
				if hex.EncodeToString(sum[:]) != pin {
					continue
				}
				roots := x509.NewCertPool()
				roots.AddCert(cert)
				_, err := cs.PeerCertificates[0].Verify(x509.VerifyOptions{
					Roots: roots, DNSName: controllerName,
					KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
				})
				if err == nil {
					*found = cert
				}
				return err
			}
			return errors.New("this is not the controller that made the token")
		},
	}
}

func newKey() (*ecdsa.PrivateKey, []byte, string, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, nil, "", err
	}
	der, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return nil, nil, "", err
	}
	template := &x509.CertificateRequest{Subject: pkix.Name{CommonName: "kesiv-agent"}}
	csr, err := x509.CreateCertificateRequest(rand.Reader, template, key)
	if err != nil {
		return nil, nil, "", err
	}
	request := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE REQUEST", Bytes: csr})
	return key, pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der}), string(request), nil
}

// enrol trades the one-time token for a certificate. The key is made here and never leaves.
func enrol(ctx context.Context, dir, address, text string) error {
	t, err := parseToken(text)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	_, key, csr, err := newKey()
	if err != nil {
		return err
	}
	var authority *x509.Certificate
	c := &client{address: address, http: &http.Client{
		Timeout:   20 * time.Second,
		Transport: &http.Transport{TLSClientConfig: pinned(t.pin, &authority), ForceAttemptHTTP2: false},
	}}
	ask := map[string]string{"id": t.id, "secret": t.secret, "csr": csr}
	cert, err := c.certificate(ctx, "enrol", ask)
	if err != nil {
		return err
	}
	ca := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: authority.Raw})
	if err := store(dir, "authority.pem", ca); err != nil {
		return err
	}
	if err := store(dir, "address", []byte(address+"\n")); err != nil {
		return err
	}
	return store(dir, "identity.pem", append(key, cert...))
}

// certificate asks until the console has signed, for at most a minute.
func (c *client) certificate(ctx context.Context, path string, ask any) ([]byte, error) {
	for range 30 {
		var answer struct {
			Certificate string `json:"certificate"`
		}
		if err := c.post(ctx, path, ask, &answer); err != nil {
			return nil, err
		}
		if answer.Certificate != "" {
			return []byte(answer.Certificate), nil
		}
		if !sleep(ctx, 2*time.Second) {
			return nil, ctx.Err()
		}
	}
	return nil, errors.New("the console did not sign in time; is it running?")
}

// store replaces a file in one step, so a crash leaves the old or the new one.
func store(dir, name string, data []byte) error {
	next := filepath.Join(dir, name+".new")
	if err := os.WriteFile(next, data, 0o600); err != nil {
		return err
	}
	return os.Rename(next, filepath.Join(dir, name))
}

func openClient(dir string) (*client, error) {
	address, err := os.ReadFile(filepath.Join(dir, "address"))
	if err != nil {
		return nil, fmt.Errorf("this server is not connected yet: %w", err)
	}
	ca, err := os.ReadFile(filepath.Join(dir, "authority.pem"))
	if err != nil {
		return nil, err
	}
	file := filepath.Join(dir, "identity.pem")
	identity, err := tls.LoadX509KeyPair(file, file)
	if err != nil {
		return nil, err
	}
	block, _ := pem.Decode(ca)
	if block == nil {
		return nil, errors.New("authority.pem holds no certificate")
	}
	authority, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		return nil, err
	}
	roots := x509.NewCertPool()
	roots.AddCert(authority)
	leaf, err := x509.ParseCertificate(identity.Certificate[0])
	if err != nil {
		return nil, err
	}
	config := &tls.Config{
		MinVersion: tls.VersionTLS13, RootCAs: roots, ServerName: controllerName,
		Certificates: []tls.Certificate{identity},
	}
	return &client{dir: dir, address: strings.TrimSpace(string(address)), leaf: leaf, authority: authority, http: &http.Client{
		Timeout: 30 * time.Second,
		// A few connections to this port are known to get lost: a new one each minute is cheap.
		Transport: &http.Transport{TLSClientConfig: config, DisableKeepAlives: true},
	}}, nil
}

func (c *client) post(ctx context.Context, path string, body, answer any) error {
	data, err := json.Marshal(body)
	if err != nil {
		return err
	}
	if len(data) > maxBody { // the controller would hang up in the middle of it
		return errTooLarge
	}
	url := "https://" + c.address + "/agent/v1/" + path
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := c.http.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	text, err := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	if err != nil {
		return err
	}
	if res.StatusCode == http.StatusUnauthorized || res.StatusCode == http.StatusForbidden {
		return fmt.Errorf("%w (%d)", errRefused, res.StatusCode)
	}
	if res.StatusCode == http.StatusRequestEntityTooLarge {
		return errTooLarge
	}
	if res.StatusCode >= 300 {
		return fmt.Errorf("the controller answered %d: %.300s", res.StatusCode, text)
	}
	if answer == nil {
		return nil
	}
	return json.Unmarshal(text, answer)
}

func (c *client) report(ctx context.Context, r *report) error {
	err := c.post(ctx, "report", r, nil)
	// One of ten new connections to the controller gets lost on the way. Try once more at once.
	if err != nil && !errors.Is(err, errRefused) && !errors.Is(err, errTooLarge) && ctx.Err() == nil {
		err = c.post(ctx, "report", r, nil)
	}
	return err
}

// renewInTime asks for a new certificate when a third of the old one's life is left.
func (c *client) renewInTime(ctx context.Context) error {
	left := time.Until(c.leaf.NotAfter)
	if left > c.leaf.NotAfter.Sub(c.leaf.NotBefore)/3 {
		return nil
	}
	_, key, csr, err := newKey()
	if err != nil {
		return err
	}
	cert, err := c.certificate(ctx, "renew", map[string]string{"csr": csr})
	if err != nil {
		return err
	}
	if err := store(c.dir, "identity.pem", append(key, cert...)); err != nil {
		return err
	}
	next, err := openClient(c.dir)
	if err != nil {
		return err
	}
	*c = *next
	return nil
}
