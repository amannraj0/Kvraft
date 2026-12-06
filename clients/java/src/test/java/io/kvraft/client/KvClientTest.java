package io.kvraft.client;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.grpc.Metadata;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.inprocess.InProcessChannelBuilder;
import io.grpc.inprocess.InProcessServerBuilder;
import io.grpc.stub.StreamObserver;
import io.kvraft.v1.KVGrpc;
import io.kvraft.v1.PutRequest;
import io.kvraft.v1.PutResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/** Exercises redirect, retry and error handling against in-process fake servers. */
class KvClientTest {
  private final List<Server> servers = new CopyOnWriteArrayList<>();

  /** A follower that always redirects to {@code leaderName}. */
  static final class Follower extends KVGrpc.KVImplBase {
    private final String leaderName;

    Follower(String leaderName) {
      this.leaderName = leaderName;
    }

    @Override
    public void put(PutRequest req, StreamObserver<PutResponse> out) {
      Metadata trailers = new Metadata();
      trailers.put(KvClient.LEADER_KEY, leaderName);
      out.onError(Status.FAILED_PRECONDITION.withDescription("not the leader").asRuntimeException(trailers));
    }
  }

  /** A leader that fails the first {@code failures} calls with UNAVAILABLE, then succeeds. */
  static final class Leader extends KVGrpc.KVImplBase {
    final List<PutRequest> seen = new CopyOnWriteArrayList<>();
    final AtomicInteger failures;

    Leader(int failures) {
      this.failures = new AtomicInteger(failures);
    }

    @Override
    public void put(PutRequest req, StreamObserver<PutResponse> out) {
      seen.add(req);
      if (failures.getAndDecrement() > 0) {
        out.onError(Status.UNAVAILABLE.asRuntimeException());
        return;
      }
      out.onNext(PutResponse.getDefaultInstance());
      out.onCompleted();
    }
  }

  private void serve(String name, KVGrpc.KVImplBase impl) throws Exception {
    servers.add(InProcessServerBuilder.forName(name).directExecutor().addService(impl).build().start());
  }

  private KvClient client(String... names) throws Exception {
    return KvClient.builder()
        .addresses(List.of(names))
        .identity("client-test")
        .timeout(Duration.ofSeconds(1))
        .maxAttempts(5)
        .channelFactory(n -> InProcessChannelBuilder.forName(n).directExecutor().build())
        .build();
  }

  @AfterEach
  void tearDown() {
    servers.forEach(Server::shutdownNow);
  }

  @Test
  void followsLeaderHint() throws Exception {
    Leader leader = new Leader(0);
    serve("follower", new Follower("leader"));
    serve("leader", leader);
    try (KvClient c = client("follower")) {
      c.put("k", "v".getBytes(StandardCharsets.UTF_8));
      assertEquals(1, leader.seen.size());
      assertTrue(c.addresses().contains("leader"), "hinted leader should be remembered");
    }
  }

  @Test
  void retriesReuseTheSameSequenceNumber() throws Exception {
    Leader leader = new Leader(2);
    serve("leader", leader);
    try (KvClient c = client("leader")) {
      c.put("k", new byte[] {1});
      assertEquals(3, leader.seen.size());
      long seq = leader.seen.get(0).getSequence();
      assertTrue(leader.seen.stream().allMatch(r -> r.getSequence() == seq), "retries must be idempotent");
      c.put("k", new byte[] {2});
      assertEquals(seq + 1, leader.seen.get(3).getSequence());
      assertTrue(leader.seen.get(0).getClientId().startsWith("client-test/"));
    }
  }

  @Test
  void permissionDeniedIsNotRetried() throws Exception {
    AtomicInteger calls = new AtomicInteger();
    serve(
        "leader",
        new KVGrpc.KVImplBase() {
          @Override
          public void put(PutRequest req, StreamObserver<PutResponse> out) {
            calls.incrementAndGet();
            out.onError(Status.PERMISSION_DENIED.asRuntimeException());
          }
        });
    try (KvClient c = client("leader")) {
      StatusRuntimeException e =
          assertThrows(StatusRuntimeException.class, () -> c.put("k", new byte[] {1}));
      assertEquals(Status.Code.PERMISSION_DENIED, e.getStatus().getCode());
      assertEquals(1, calls.get());
    }
  }

  @Test
  void givesUpAfterMaxAttempts() throws Exception {
    Leader leader = new Leader(Integer.MAX_VALUE);
    serve("leader", leader);
    try (KvClient c = client("leader")) {
      StatusRuntimeException e = assertThrows(StatusRuntimeException.class, () -> c.put("k", new byte[0]));
      assertEquals(Status.Code.UNAVAILABLE, e.getStatus().getCode());
      assertEquals(5, leader.seen.size());
    }
  }

  @Test
  void builderValidates() {
    assertThrows(IllegalArgumentException.class, () -> KvClient.builder().build());
    assertThrows(
        IllegalArgumentException.class,
        () -> KvClient.builder().addresses(List.of("a:1")).maxAttempts(0).build());
  }
}
