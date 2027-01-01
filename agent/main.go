// Command kesiv-agent reports what runs on one server to the Kesiv Fleet controller.
//
// It dials out and opens no port. It reads. It changes only containers that root on the server has
// named with "manage", and only when the console has signed the order. Standard library only.
package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"math/rand/v2"
	"os"
	"os/signal"
	"runtime/debug"
	"syscall"
	"time"
)

// Set by deploy/build.sh.
var version = "dev"

const usage = `kesiv-agent install <address:port> <token>   connect this server and start the service
kesiv-agent enrol <address:port> <token>     connect only
kesiv-agent run                              report until stopped (used by systemd)
kesiv-agent look                             print once what would be reported
kesiv-agent manage <container>               allow the console to change this container
kesiv-agent unmanage <container>             take that back; a deletion on its way is refused then
kesiv-agent remove                           stop the service and delete the agent's files
kesiv-agent version`

func main() {
	log.SetFlags(0) // the journal has the time
	if err := command(os.Args[1:]); err != nil {
		log.Fatalf("kesiv-agent: %v", err)
	}
}

func command(args []string) error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	dir := os.Getenv("KESIV_AGENT_DIR")
	if dir == "" {
		dir = "/var/lib/kesiv-agent"
	}
	switch {
	case len(args) == 3 && args[0] == "enrol":
		return enrol(ctx, dir, args[1], args[2])
	case len(args) == 3 && args[0] == "install":
		if err := enrol(ctx, dir, args[1], args[2]); err != nil {
			return err
		}
		return install()
	case len(args) == 1 && args[0] == "run":
		return run(ctx, dir)
	case len(args) == 1 && args[0] == "look":
		return look(ctx)
	case len(args) == 2 && (args[0] == "manage" || args[0] == "unmanage"):
		return manage(ctx, dir, args[1], args[0] == "manage")
	case len(args) == 1 && args[0] == "remove":
		return remove(dir)
	case len(args) == 1 && args[0] == "version":
		fmt.Println(version)
		return nil
	}
	fmt.Fprintln(os.Stderr, usage)
	return errors.New("unknown command")
}

const longest = 5 * time.Minute

// run measures every minute and reports. When the controller does not answer, it measures on, keeps
// an hour of samples and asks less often.
func run(ctx context.Context, dir string) error {
	debug.SetGCPercent(50) // small is more important than fast here
	c, err := openClient(dir)
	if err != nil {
		return err
	}
	log.Printf("version %s reports to %s", version, c.address)
	w := newWatcher()
	go w.listen(ctx)
	s := newSampler(w, time.Now())
	go s.disk.run(ctx)
	wake := make(chan struct{}, 1)
	go newExecutor(dir, wake).listen(ctx)
	// Not all servers in the same second.
	offset := settle + time.Second + time.Duration(rand.Int64N(int64(8*time.Second)))
	var wait time.Duration
	var next time.Time
	var known []container
	for {
		r := gather(ctx, findRuntimes())
		if r.Missed { // measure on with the containers of the last good answer
			r.Containers = known
		} else {
			known = r.Containers
		}
		allowed := managed(dir)
		for i := range r.Containers {
			r.Containers[i].Managed = allowed[r.Containers[i].Name] && r.Containers[i].Runtime == "incus"
		}
		s.collect(r, time.Now())
		if !time.Now().Before(next) {
			err := c.report(ctx, r)
			switch {
			case err == nil:
				if wait > 0 {
					log.Print("the controller answers again")
				}
				wait = 0
				s.confirmed()
				if err := c.renewInTime(ctx); err != nil {
					log.Printf("renewal of the certificate failed: %v", err)
				}
			case errors.Is(err, errRefused):
				// Cut off by the owner. Keep trying slowly: a new token replaces the identity.
				log.Printf("the controller refuses this server: %v", err)
				wait = longest
			case errors.Is(err, errTooLarge):
				s.shorten(len(r.Containers)) // the newest minute of each container
			case ctx.Err() == nil:
				log.Printf("report failed: %v", err)
				wait = min(max(wait*2, 30*time.Second), longest)
			}
			next = time.Now().Add(wait)
		}
		now := time.Now()
		select {
		case <-ctx.Done():
			return nil
		case <-wake: // an order has changed something
		case <-time.After(now.Truncate(time.Minute).Add(time.Minute + offset).Sub(now)):
		}
	}
}

func sleep(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}
