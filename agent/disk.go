package main

import (
	"context"
	"io/fs"
	"path/filepath"
	"sync"
	"syscall"
	"time"
)

// Where the runtimes keep containers on storage that is a plain folder. Such storage has no limit
// and does not know how much a container takes, so it is counted here, now and then.
var folders = []string{"/var/lib/incus/storage-pools/*/containers", "/var/snap/lxd/common/lxd/storage-pools/*/containers", "/var/lib/lxd/storage-pools/*/containers"}

const countEvery = 6 * time.Hour

type diskCounter struct {
	mu      sync.Mutex
	size    map[string]int64
	counted map[string]time.Time
}

func newDiskCounter() *diskCounter {
	return &diskCounter{size: map[string]int64{}, counted: map[string]time.Time{}}
}

func (d *diskCounter) of(name string) int64 {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.size[name]
}

func (d *diskCounter) run(ctx context.Context) {
	for sleep(ctx, 30*time.Second) { // new containers are counted soon, the others every few hours
		for _, pattern := range folders {
			found, _ := filepath.Glob(pattern + "/*/rootfs")
			for _, root := range found {
				name := filepath.Base(filepath.Dir(root))
				if time.Since(d.counted[name]) < countEvery {
					continue
				}
				size := folderSize(ctx, root)
				d.mu.Lock()
				d.size[name] = size
				d.mu.Unlock()
				d.counted[name] = time.Now()
			}
		}
	}
}

// folderSize is what the files take on the disk. It rests after every few thousand files, so that
// the containers do not feel it.
func folderSize(ctx context.Context, root string) int64 {
	var total int64
	var files int
	linked := map[uint64]bool{}
	_ = filepath.WalkDir(root, func(_ string, entry fs.DirEntry, err error) error {
		if ctx.Err() != nil {
			return fs.SkipAll
		}
		if files++; files%2000 == 0 {
			sleep(ctx, 50*time.Millisecond)
		}
		if err != nil {
			return nil
		}
		info, err := entry.Info()
		if err != nil {
			return nil
		}
		if s, ok := info.Sys().(*syscall.Stat_t); ok {
			if s.Nlink > 1 && !entry.IsDir() {
				if linked[s.Ino] {
					return nil
				}
				linked[s.Ino] = true
			}
			total += s.Blocks * 512
		}
		return nil
	})
	return total
}
