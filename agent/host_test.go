package main

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

func TestTheServerItself(t *testing.T) {
	routes := "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n" +
		"incusbr0\t002B000A\t00000000\t0001\t0\t0\t0\t00FFFFFF\neth0\t00000000\t0100A8C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
	if card := outside(routes); card != "eth0" {
		t.Errorf("the card to the internet is %q", card)
	}
	if card := outside("a header\n../../x\t00000000\t0\t0\t0\t0\t0\t00000000\n"); card != "" {
		t.Errorf("%q is not a card", card)
	}
	// user nice system idle iowait irq softirq steal guest guest_nice
	busy, all := processorTime("cpu  100 1 50 800 40 2 3 4 90 1\ncpu0 1 1 1 1")
	if busy != 160 || all != 1000 {
		t.Errorf("busy %d of %d", busy, all)
	}
	f := hostFacts()
	if f.Memory == 0 || f.Card != "" && len(f.Addresses) == 0 {
		t.Errorf("%+v", f)
	}
}

func TestAFileWithTwoNamesCountsOnce(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "a"), make([]byte, 1<<20), 0o600); err != nil {
		t.Fatal(err)
	}
	one := folderSize(context.Background(), dir)
	if err := os.Link(filepath.Join(dir, "a"), filepath.Join(dir, "b")); err != nil {
		t.Fatal(err)
	}
	if two := folderSize(context.Background(), dir); one < 1<<20 || two != one {
		t.Errorf("%d, then %d", one, two)
	}
}
