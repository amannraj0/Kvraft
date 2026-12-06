// Package kvraft is a Go client for a KVRaft cluster.
//
// The client discovers the leader (following the server's leader hint),
// retries transient failures with exponential backoff and jitter, and reuses
// the same (client_id, sequence) on retries so each write is applied exactly
// once.
//
// A Client is safe for concurrent use. Writes from one Client are serialized
// because the server's duplicate detection expects one outstanding write per
// client_id; create several Clients for parallel writes (kvbench does).
package kvraft

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
	mrand "math/rand/v2"
	"net"
	"os"
	"sync"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"

	pb "kvraft/clients/go/gen/kvraftv1"
)

const leaderKey = "x-kvraft-leader"

// Config configures a Client. CAFile, CertFile and KeyFile enable mutual TLS;
// leave all three empty only for an insecure local development cluster.
type Config struct {
	Addrs       []string
	CAFile      string
	CertFile    string
	KeyFile     string
	Timeout     time.Duration // per attempt; default 3s
	MaxAttempts int           // default 10
}

// Client talks to a KVRaft cluster.
type Client struct {
	cfg      Config
	tlsCfg   *tls.Config // nil = insecure
	ClientID string

	mu     sync.Mutex
	conns  map[string]*grpc.ClientConn
	addrs  []string
	leader string

	writeMu sync.Mutex
	seq     uint64
}

// New creates a client. It does not dial until the first request.
func New(cfg Config) (*Client, error) {
	if len(cfg.Addrs) == 0 {
		return nil, errors.New("kvraft: at least one address is required")
	}
	if cfg.Timeout == 0 {
		cfg.Timeout = 3 * time.Second
	}
	if cfg.MaxAttempts == 0 {
		cfg.MaxAttempts = 10
	}
	c := &Client{cfg: cfg, conns: map[string]*grpc.ClientConn{}, addrs: append([]string(nil), cfg.Addrs...)}

	identity := "insecure-dev"
	if cfg.CAFile != "" {
		tlsCfg, cn, err := loadTLS(cfg)
		if err != nil {
			return nil, err
		}
		c.tlsCfg = tlsCfg
		identity = cn
	}
	var b [6]byte
	if _, err := rand.Read(b[:]); err != nil {
		return nil, err
	}
	// Server requires client_id to be "<certificate CN>/<anything>".
	c.ClientID = identity + "/" + hex.EncodeToString(b[:])
	return c, nil
}

func loadTLS(cfg Config) (*tls.Config, string, error) {
	pair, err := tls.LoadX509KeyPair(cfg.CertFile, cfg.KeyFile)
	if err != nil {
		return nil, "", fmt.Errorf("kvraft: load client certificate: %w", err)
	}
	leaf, err := x509.ParseCertificate(pair.Certificate[0])
	if err != nil {
		return nil, "", fmt.Errorf("kvraft: parse client certificate: %w", err)
	}
	caPEM, err := os.ReadFile(cfg.CAFile)
	if err != nil {
		return nil, "", fmt.Errorf("kvraft: read CA: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caPEM) {
		return nil, "", errors.New("kvraft: no certificates found in CA file")
	}
	return &tls.Config{
		Certificates: []tls.Certificate{pair},
		RootCAs:      pool,
		MinVersion:   tls.VersionTLS12,
	}, leaf.Subject.CommonName, nil
}

// Close releases all connections.
func (c *Client) Close() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	var errs []error
	for _, cc := range c.conns {
		errs = append(errs, cc.Close())
	}
	c.conns = map[string]*grpc.ClientConn{}
	return errors.Join(errs...)
}

func (c *Client) stub(addr string) (pb.KVClient, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if cc, ok := c.conns[addr]; ok {
		return pb.NewKVClient(cc), nil
	}
	var opt grpc.DialOption
	if c.tlsCfg != nil {
		host, _, err := net.SplitHostPort(addr)
		if err != nil {
			return nil, err
		}
		t := c.tlsCfg.Clone()
		t.ServerName = host // verify the server certificate against the host we dial
		opt = grpc.WithTransportCredentials(credentials.NewTLS(t))
	} else {
		opt = grpc.WithTransportCredentials(insecure.NewCredentials())
	}
	cc, err := grpc.NewClient(addr, opt)
	if err != nil {
		return nil, err
	}
	c.conns[addr] = cc
	return pb.NewKVClient(cc), nil
}

func retryable(code codes.Code) bool {
	switch code {
	case codes.Unavailable, codes.FailedPrecondition, codes.DeadlineExceeded, codes.ResourceExhausted:
		return true
	}
	return false
}

func (c *Client) target(attempt int) string {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.leader != "" {
		return c.leader
	}
	return c.addrs[attempt%len(c.addrs)]
}

func (c *Client) setLeader(addr string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.leader = addr
	if addr == "" {
		return
	}
	for _, a := range c.addrs {
		if a == addr {
			return
		}
	}
	c.addrs = append(c.addrs, addr)
}

// call runs fn against the leader, following redirects and retrying.
func call[T any](ctx context.Context, c *Client, fn func(context.Context, pb.KVClient, ...grpc.CallOption) (T, error)) (T, error) {
	var zero T
	var lastErr error
	backoff := 50 * time.Millisecond
	for attempt := 0; attempt < c.cfg.MaxAttempts; attempt++ {
		addr := c.target(attempt)
		stub, err := c.stub(addr)
		if err != nil {
			return zero, err
		}
		var trailer metadata.MD
		actx, cancel := context.WithTimeout(ctx, c.cfg.Timeout)
		resp, err := fn(actx, stub, grpc.Trailer(&trailer))
		cancel()
		if err == nil {
			c.setLeader(addr)
			return resp, nil
		}
		lastErr = err
		if !retryable(status.Code(err)) {
			return zero, err
		}
		if hints := trailer.Get(leaderKey); len(hints) > 0 && hints[0] != "" {
			c.setLeader(hints[0])
			continue
		}
		c.setLeader("")
		jitter := time.Duration(float64(backoff) * (0.5 + mrand.Float64())) //nolint:gosec // jitter, not crypto
		select {
		case <-time.After(jitter):
		case <-ctx.Done():
			return zero, ctx.Err()
		}
		backoff = min(backoff*2, time.Second)
	}
	return zero, fmt.Errorf("kvraft: giving up after %d attempts: %w", c.cfg.MaxAttempts, lastErr)
}

// Get performs a linearizable read. found is false if the key is absent.
func (c *Client) Get(ctx context.Context, key string) (value []byte, found bool, err error) {
	req := &pb.GetRequest{Key: key}
	resp, err := call(ctx, c, func(ctx context.Context, s pb.KVClient, o ...grpc.CallOption) (*pb.GetResponse, error) {
		return s.Get(ctx, req, o...)
	})
	if err != nil {
		return nil, false, err
	}
	return resp.GetValue(), resp.GetFound(), nil
}

// Put stores value under key and returns the previous value, if any.
func (c *Client) Put(ctx context.Context, key string, value []byte) (prev []byte, hadPrev bool, err error) {
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	c.seq++
	req := &pb.PutRequest{ClientId: c.ClientID, Sequence: c.seq, Key: key, Value: value}
	resp, err := call(ctx, c, func(ctx context.Context, s pb.KVClient, o ...grpc.CallOption) (*pb.PutResponse, error) {
		return s.Put(ctx, req, o...)
	})
	if err != nil {
		return nil, false, err
	}
	return resp.GetPrevious(), resp.GetHadPrevious(), nil
}

// Delete removes key and reports whether it existed.
func (c *Client) Delete(ctx context.Context, key string) (bool, error) {
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	c.seq++
	req := &pb.DeleteRequest{ClientId: c.ClientID, Sequence: c.seq, Key: key}
	resp, err := call(ctx, c, func(ctx context.Context, s pb.KVClient, o ...grpc.CallOption) (*pb.DeleteResponse, error) {
		return s.Delete(ctx, req, o...)
	})
	if err != nil {
		return false, err
	}
	return resp.GetDeleted(), nil
}

// CompareAndSwap sets key to newValue only if its current value equals
// expected. A nil expected means "only if the key is absent".
func (c *Client) CompareAndSwap(ctx context.Context, key string, expected, newValue []byte) (bool, error) {
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	c.seq++
	req := &pb.CompareAndSwapRequest{
		ClientId: c.ClientID, Sequence: c.seq, Key: key,
		ExpectedPresent: expected != nil, Expected: expected, NewValue: newValue,
	}
	resp, err := call(ctx, c, func(ctx context.Context, s pb.KVClient, o ...grpc.CallOption) (*pb.CompareAndSwapResponse, error) {
		return s.CompareAndSwap(ctx, req, o...)
	})
	if err != nil {
		return false, err
	}
	return resp.GetSwapped(), nil
}

// KeyInfo is one entry returned by Scan.
type KeyInfo struct {
	Key       string
	ValueSize uint64
}

// Scan lists keys with the given prefix in sorted order, starting after
// startAfter (exclusive). more reports whether another page exists.
func (c *Client) Scan(ctx context.Context, prefix, startAfter string, limit uint32) (keys []KeyInfo, more bool, err error) {
	req := &pb.ScanRequest{Prefix: prefix, StartAfter: startAfter, Limit: limit}
	resp, err := call(ctx, c, func(ctx context.Context, s pb.KVClient, o ...grpc.CallOption) (*pb.ScanResponse, error) {
		return s.Scan(ctx, req, o...)
	})
	if err != nil {
		return nil, false, err
	}
	for _, k := range resp.GetKeys() {
		keys = append(keys, KeyInfo{Key: k.GetKey(), ValueSize: k.GetValueSize()})
	}
	return keys, resp.GetMore(), nil
}

// Status returns one node's view of the cluster (no redirect).
func (c *Client) Status(ctx context.Context, addr string) (*pb.StatusResponse, error) {
	stub, err := c.stub(addr)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, c.cfg.Timeout)
	defer cancel()
	return stub.Status(ctx, &pb.StatusRequest{})
}

// Addrs returns the currently known server addresses.
func (c *Client) Addrs() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]string(nil), c.addrs...)
}
