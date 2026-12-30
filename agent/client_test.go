package main

import (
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
	"math/big"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type authority struct {
	key  *ecdsa.PrivateKey
	cert *x509.Certificate
}

func newAuthority(t *testing.T) authority {
	t.Helper()
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "test"}, IsCA: true, BasicConstraintsValid: true,
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), KeyUsage: x509.KeyUsageCertSign,
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, key.Public(), key)
	if err != nil {
		t.Fatal(err)
	}
	cert, _ := x509.ParseCertificate(der)
	return authority{key, cert}
}

func (a authority) pin() string {
	sum := sha256.Sum256(a.cert.Raw)
	return hex.EncodeToString(sum[:])
}

func (a authority) sign(public any, name string, usage x509.ExtKeyUsage, days int) []byte {
	template := &x509.Certificate{
		SerialNumber: big.NewInt(time.Now().UnixNano()), Subject: pkix.Name{CommonName: name}, DNSNames: []string{name},
		NotBefore: time.Now().Add(-24 * time.Hour), NotAfter: time.Now().AddDate(0, 0, days),
		ExtKeyUsage: []x509.ExtKeyUsage{usage},
	}
	der, _ := x509.CreateCertificate(rand.Reader, template, a.cert, public, a.key)
	return der
}

type fakeController struct {
	authority
	address string
	calls   []string
	status  int // of a report
	reports int
	days    int // life of a node's certificate
}

func newController(t *testing.T, name string) *fakeController {
	t.Helper()
	f := &fakeController{authority: newAuthority(t), status: 200, days: 30}
	waited := false
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.calls = append(f.calls, r.URL.Path)
		if strings.HasSuffix(r.URL.Path, "/report") {
			f.reports++
			if len(r.TLS.PeerCertificates) == 0 {
				w.WriteHeader(401)
				return
			}
			w.WriteHeader(f.status)
			_, _ = w.Write([]byte("{}"))
			return
		}
		var ask struct{ CSR string }
		_ = json.NewDecoder(r.Body).Decode(&ask)
		if !waited { // the console signs a moment later
			waited = true
			w.WriteHeader(202)
			_, _ = w.Write([]byte(`{"wait":true}`))
			return
		}
		block, _ := pem.Decode([]byte(ask.CSR))
		csr, _ := x509.ParseCertificateRequest(block.Bytes)
		der := f.sign(csr.PublicKey, "node", x509.ExtKeyUsageClientAuth, f.days)
		cert := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
		_ = json.NewEncoder(w).Encode(map[string]string{"certificate": string(cert)})
	}))
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	leaf := f.sign(key.Public(), name, x509.ExtKeyUsageServerAuth, 1)
	pool := x509.NewCertPool()
	pool.AddCert(f.cert)
	server.TLS = &tls.Config{
		Certificates: []tls.Certificate{{Certificate: [][]byte{leaf, f.cert.Raw}, PrivateKey: key}},
		ClientAuth:   tls.VerifyClientCertIfGiven, ClientCAs: pool, MinVersion: tls.VersionTLS13,
	}
	server.StartTLS()
	t.Cleanup(server.Close)
	f.address = strings.TrimPrefix(server.URL, "https://")
	return f
}

func tokenFor(pin string) string {
	return strings.Repeat("a", 32) + "." + strings.Repeat("s", 43) + "." + pin
}

func TestEnrolReportAndRenew(t *testing.T) {
	f, dir := newController(t, controllerName), filepath.Join(t.TempDir(), "agent")
	if err := enrol(context.Background(), dir, f.address, tokenFor(f.pin())); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"identity.pem", "authority.pem", "address"} {
		info, err := os.Stat(filepath.Join(dir, name))
		if err != nil || info.Mode().Perm() != 0o600 {
			t.Errorf("%s: %v, %v", name, info, err)
		}
	}
	c, err := openClient(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := c.report(context.Background(), &report{}); err != nil {
		t.Fatal(err)
	}
	before := c.leaf.SerialNumber
	if err := c.renewInTime(context.Background()); err != nil || c.leaf.SerialNumber.Cmp(before) != 0 {
		t.Errorf("renewed too early: %v", err)
	}
	c.leaf.NotAfter = time.Now().Add(time.Hour)
	if err := c.renewInTime(context.Background()); err != nil || c.leaf.SerialNumber.Cmp(before) == 0 {
		t.Errorf("not renewed: %v", err)
	}
	if err := c.report(context.Background(), &report{}); err != nil {
		t.Fatal(err)
	}
}

func TestAnotherControllerIsRefused(t *testing.T) {
	f := newController(t, controllerName)
	wrong := newController(t, "somebody-else") // right authority, wrong name
	for what, pin := range map[string]string{"another authority": newAuthority(t).pin()} {
		if err := enrol(context.Background(), t.TempDir(), f.address, tokenFor(pin)); err == nil {
			t.Errorf("%s was accepted", what)
		}
	}
	if err := enrol(context.Background(), t.TempDir(), wrong.address, tokenFor(wrong.pin())); err == nil {
		t.Error("a certificate for another name was accepted")
	}
	if len(f.calls)+len(wrong.calls) != 0 {
		t.Error("the token was sent to a machine that is not the controller")
	}
}

func TestALostReportIsSentAgainButNotARefusedOne(t *testing.T) {
	f, dir := newController(t, controllerName), t.TempDir()
	if err := enrol(context.Background(), dir, f.address, tokenFor(f.pin())); err != nil {
		t.Fatal(err)
	}
	c, _ := openClient(dir)
	for _, x := range []struct{ status, tries int }{{500, 2}, {401, 1}} {
		f.status, f.reports = x.status, 0
		if err := c.report(context.Background(), &report{}); err == nil || f.reports != x.tries {
			t.Errorf("%d: %d tries, %v", x.status, f.reports, err)
		}
	}
}

func TestTokens(t *testing.T) {
	for _, bad := range []string{"", "a.b.c", strings.Repeat("x", 141), tokenFor("ab")} {
		if _, err := parseToken(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}
