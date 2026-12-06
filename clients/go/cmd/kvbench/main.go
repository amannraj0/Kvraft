// kvbench is a closed-loop load generator for KVRaft.
//
// Each worker owns its own client (and therefore its own client_id), issues
// one request at a time, and records latency. At the end it prints
// throughput and latency percentiles, as text or JSON (-json) for CI and the
// README charts.
//
//	kvbench -ca ... -cert ... -key ... -workers 64 -duration 30s -read-ratio 0.9
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"math/rand/v2"
	"os"
	"slices"
	"strings"
	"sync"
	"time"

	"kvraft/clients/go/kvraft"
)

type result struct {
	Workers     int     `json:"workers"`
	DurationSec float64 `json:"duration_sec"`
	ReadRatio   float64 `json:"read_ratio"`
	Ops         int     `json:"ops"`
	Errors      int     `json:"errors"`
	OpsPerSec   float64 `json:"ops_per_sec"`
	P50Ms       float64 `json:"p50_ms"`
	P95Ms       float64 `json:"p95_ms"`
	P99Ms       float64 `json:"p99_ms"`
	MaxMs       float64 `json:"max_ms"`
}

func main() {
	servers := flag.String("servers", "localhost:7001,localhost:7002,localhost:7003", "server addresses")
	ca := flag.String("ca", "", "CA certificate")
	cert := flag.String("cert", "", "client certificate")
	key := flag.String("key", "", "client key")
	workers := flag.Int("workers", 16, "concurrent closed-loop workers")
	duration := flag.Duration("duration", 10*time.Second, "test duration")
	readRatio := flag.Float64("read-ratio", 0.5, "fraction of operations that are reads")
	keys := flag.Int("keys", 1000, "key space size")
	valueSize := flag.Int("value-size", 128, "value size in bytes")
	asJSON := flag.Bool("json", false, "print JSON")
	flag.Parse()

	value := make([]byte, *valueSize)
	for i := range value {
		value[i] = byte('a' + i%26)
	}

	ctx, cancel := context.WithTimeout(context.Background(), *duration)
	defer cancel()

	var (
		mu        sync.Mutex
		latencies []time.Duration
		errCount  int
		wg        sync.WaitGroup
	)
	start := time.Now()
	for w := 0; w < *workers; w++ {
		c, err := kvraft.New(kvraft.Config{
			Addrs: strings.Split(*servers, ","), CAFile: *ca, CertFile: *cert, KeyFile: *key,
			Timeout: 2 * time.Second, MaxAttempts: 5,
		})
		if err != nil {
			fmt.Fprintln(os.Stderr, "error:", err)
			os.Exit(1)
		}
		defer c.Close()
		wg.Add(1)
		go func() {
			defer wg.Done()
			local := make([]time.Duration, 0, 4096)
			errs := 0
			for ctx.Err() == nil {
				k := fmt.Sprintf("bench-%d", rand.IntN(*keys)) //nolint:gosec // load generation
				t0 := time.Now()
				var err error
				if rand.Float64() < *readRatio { //nolint:gosec
					_, _, err = c.Get(ctx, k)
				} else {
					_, _, err = c.Put(ctx, k, value)
				}
				if err != nil {
					if ctx.Err() == nil {
						errs++
					}
					continue
				}
				local = append(local, time.Since(t0))
			}
			mu.Lock()
			latencies = append(latencies, local...)
			errCount += errs
			mu.Unlock()
		}()
	}
	wg.Wait()
	elapsed := time.Since(start)

	slices.Sort(latencies)
	pct := func(p float64) float64 {
		if len(latencies) == 0 {
			return 0
		}
		i := int(p * float64(len(latencies)-1))
		return float64(latencies[i].Microseconds()) / 1000
	}
	r := result{
		Workers: *workers, DurationSec: elapsed.Seconds(), ReadRatio: *readRatio,
		Ops: len(latencies), Errors: errCount, OpsPerSec: float64(len(latencies)) / elapsed.Seconds(),
		P50Ms: pct(0.50), P95Ms: pct(0.95), P99Ms: pct(0.99), MaxMs: pct(1.0),
	}
	if *asJSON {
		_ = json.NewEncoder(os.Stdout).Encode(r)
		return
	}
	fmt.Printf("workers=%d duration=%.1fs read-ratio=%.2f\n", r.Workers, r.DurationSec, r.ReadRatio)
	fmt.Printf("ops=%d errors=%d throughput=%.0f ops/s\n", r.Ops, r.Errors, r.OpsPerSec)
	fmt.Printf("latency ms: p50=%.2f p95=%.2f p99=%.2f max=%.2f\n", r.P50Ms, r.P95Ms, r.P99Ms, r.MaxMs)
}
