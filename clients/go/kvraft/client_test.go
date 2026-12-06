package kvraft

import (
	"testing"

	"google.golang.org/grpc/codes"
)

func TestRetryableCodes(t *testing.T) {
	for _, c := range []codes.Code{codes.Unavailable, codes.FailedPrecondition, codes.DeadlineExceeded, codes.ResourceExhausted} {
		if !retryable(c) {
			t.Errorf("%v should be retryable", c)
		}
	}
	for _, c := range []codes.Code{codes.PermissionDenied, codes.InvalidArgument, codes.Unauthenticated} {
		if retryable(c) {
			t.Errorf("%v must not be retried", c)
		}
	}
}

func TestNewRequiresAddress(t *testing.T) {
	if _, err := New(Config{}); err == nil {
		t.Fatal("expected error for empty address list")
	}
}

func TestInsecureClientID(t *testing.T) {
	c, err := New(Config{Addrs: []string{"127.0.0.1:7001"}})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	if len(c.ClientID) < len("insecure-dev/")+12 {
		t.Fatalf("unexpected client id %q", c.ClientID)
	}
}

func TestLeaderHintIsLearned(t *testing.T) {
	c, _ := New(Config{Addrs: []string{"a:1"}})
	c.setLeader("b:2")
	if c.target(0) != "b:2" {
		t.Fatal("leader hint not used")
	}
	if got := c.Addrs(); len(got) != 2 {
		t.Fatalf("hinted address not remembered: %v", got)
	}
	c.setLeader("")
	if c.target(1) != "b:2" || c.target(0) != "a:1" {
		t.Fatal("round-robin over known addresses expected")
	}
}
