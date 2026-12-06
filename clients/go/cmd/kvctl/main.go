// kvctl is a command-line client for KVRaft.
//
//	kvctl -ca ca.pem -cert client-admin.pem -key client-admin.key put greeting hello
//	kvctl ... get greeting
//	kvctl ... cas greeting hello hi       (use "-" as expected for "must be absent")
//	kvctl ... status
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"strings"
	"time"

	"kvraft/clients/go/kvraft"
)

func main() {
	servers := flag.String("servers", "localhost:7001,localhost:7002,localhost:7003", "comma-separated server addresses")
	ca := flag.String("ca", "", "CA certificate (PEM)")
	cert := flag.String("cert", "", "client certificate (PEM)")
	key := flag.String("key", "", "client private key (PEM, PKCS#8)")
	timeout := flag.Duration("timeout", 3*time.Second, "per-attempt timeout")
	flag.Usage = func() {
		fmt.Fprintf(os.Stderr, "usage: kvctl [flags] get KEY | put KEY VALUE | delete KEY | cas KEY EXPECTED NEW | status\n")
		flag.PrintDefaults()
	}
	flag.Parse()
	args := flag.Args()
	if len(args) == 0 {
		flag.Usage()
		os.Exit(2)
	}

	c, err := kvraft.New(kvraft.Config{
		Addrs: strings.Split(*servers, ","), CAFile: *ca, CertFile: *cert, KeyFile: *key, Timeout: *timeout,
	})
	if err != nil {
		fatal(err)
	}
	defer c.Close()
	ctx := context.Background()

	need := func(n int) {
		if len(args) != n {
			flag.Usage()
			os.Exit(2)
		}
	}
	switch args[0] {
	case "get":
		need(2)
		v, found, err := c.Get(ctx, args[1])
		if err != nil {
			fatal(err)
		}
		if !found {
			fmt.Fprintln(os.Stderr, "(not found)")
			os.Exit(1)
		}
		fmt.Println(string(v))
	case "put":
		need(3)
		if _, _, err := c.Put(ctx, args[1], []byte(args[2])); err != nil {
			fatal(err)
		}
		fmt.Println("OK")
	case "delete":
		need(2)
		ok, err := c.Delete(ctx, args[1])
		if err != nil {
			fatal(err)
		}
		fmt.Println(map[bool]string{true: "deleted", false: "(not found)"}[ok])
	case "cas":
		need(4)
		var expected []byte
		if args[2] != "-" {
			expected = []byte(args[2])
		}
		ok, err := c.CompareAndSwap(ctx, args[1], expected, []byte(args[3]))
		if err != nil {
			fatal(err)
		}
		if !ok {
			fmt.Println("not swapped")
			os.Exit(2)
		}
		fmt.Println("swapped")
	case "status":
		need(1)
		var out []any
		for _, addr := range c.Addrs() {
			st, err := c.Status(ctx, addr)
			if err != nil {
				out = append(out, map[string]string{"address": addr, "error": err.Error()})
				continue
			}
			out = append(out, st)
		}
		enc := json.NewEncoder(os.Stdout)
		enc.SetIndent("", "  ")
		_ = enc.Encode(out)
	default:
		flag.Usage()
		os.Exit(2)
	}
}

func fatal(err error) {
	fmt.Fprintln(os.Stderr, "error:", err)
	os.Exit(3)
}
