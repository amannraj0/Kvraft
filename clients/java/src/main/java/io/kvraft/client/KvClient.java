package io.kvraft.client;

import com.google.protobuf.ByteString;
import io.grpc.ChannelCredentials;
import io.grpc.Grpc;
import io.grpc.InsecureChannelCredentials;
import io.grpc.ManagedChannel;
import io.grpc.Metadata;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.TlsChannelCredentials;
import io.kvraft.v1.CompareAndSwapRequest;
import io.kvraft.v1.DeleteRequest;
import io.kvraft.v1.GetRequest;
import io.kvraft.v1.GetResponse;
import io.kvraft.v1.KVGrpc;
import io.kvraft.v1.PutRequest;
import io.kvraft.v1.PutResponse;
import io.kvraft.v1.ScanRequest;
import io.kvraft.v1.ScanResponse;
import io.kvraft.v1.StatusRequest;
import io.kvraft.v1.StatusResponse;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.time.Duration;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Function;
import javax.naming.InvalidNameException;
import javax.naming.ldap.LdapName;
import javax.naming.ldap.Rdn;

/**
 * Thread-safe client for a KVRaft cluster.
 *
 * <p>Finds the leader (following the server's {@code x-kvraft-leader} hint), retries transient
 * failures with exponential backoff and jitter, and reuses the same (clientId, sequence) for
 * retries so every write is applied exactly once. Writes from one client are serialized because
 * the server's duplicate detection expects one outstanding write per client id; use several
 * clients for parallel writes.
 */
public final class KvClient implements AutoCloseable {
  static final Metadata.Key<String> LEADER_KEY =
      Metadata.Key.of("x-kvraft-leader", Metadata.ASCII_STRING_MARSHALLER);
  private static final Set<Status.Code> RETRYABLE =
      Set.of(
          Status.Code.UNAVAILABLE,
          Status.Code.FAILED_PRECONDITION,
          Status.Code.DEADLINE_EXCEEDED,
          Status.Code.RESOURCE_EXHAUSTED);

  private final List<String> addresses;
  private final Function<String, ManagedChannel> channelFactory;
  private final Map<String, ManagedChannel> channels = new ConcurrentHashMap<>();
  private final Duration timeout;
  private final int maxAttempts;
  private final String clientId;
  private final ReentrantLock writeLock = new ReentrantLock();
  private long sequence; // guarded by writeLock
  private volatile String leader;

  private KvClient(Builder b, String identity) {
    this.addresses = new CopyOnWriteArrayList<>(b.addresses);
    this.channelFactory = b.channelFactory;
    this.timeout = b.timeout;
    this.maxAttempts = b.maxAttempts;
    byte[] suffix = new byte[6];
    new SecureRandom().nextBytes(suffix);
    this.clientId = identity + "/" + HexFormat.of().formatHex(suffix);
  }

  public static Builder builder() {
    return new Builder();
  }

  public String clientId() {
    return clientId;
  }

  public List<String> addresses() {
    return List.copyOf(addresses);
  }

  // ------------------------------------------------------------------ API

  /** Linearizable read. Empty if the key does not exist. */
  public Optional<byte[]> get(String key) {
    GetResponse r = call(s -> s.get(GetRequest.newBuilder().setKey(key).build()));
    return r.getFound() ? Optional.of(r.getValue().toByteArray()) : Optional.empty();
  }

  /** Stores value under key. Returns the previous value, if there was one. */
  public Optional<byte[]> put(String key, byte[] value) {
    writeLock.lock();
    try {
      PutRequest req =
          PutRequest.newBuilder()
              .setClientId(clientId)
              .setSequence(++sequence)
              .setKey(key)
              .setValue(ByteString.copyFrom(value))
              .build();
      PutResponse r = call(s -> s.put(req));
      return r.getHadPrevious() ? Optional.of(r.getPrevious().toByteArray()) : Optional.empty();
    } finally {
      writeLock.unlock();
    }
  }

  /** Deletes key. Returns true if it existed. */
  public boolean delete(String key) {
    writeLock.lock();
    try {
      DeleteRequest req =
          DeleteRequest.newBuilder().setClientId(clientId).setSequence(++sequence).setKey(key).build();
      return call(s -> s.delete(req)).getDeleted();
    } finally {
      writeLock.unlock();
    }
  }

  /**
   * Atomically sets key to newValue if its current value equals expected. A null expected means
   * "only if the key is absent".
   */
  public boolean compareAndSwap(String key, byte[] expected, byte[] newValue) {
    writeLock.lock();
    try {
      CompareAndSwapRequest.Builder b =
          CompareAndSwapRequest.newBuilder()
              .setClientId(clientId)
              .setSequence(++sequence)
              .setKey(key)
              .setNewValue(ByteString.copyFrom(newValue))
              .setExpectedPresent(expected != null);
      if (expected != null) {
        b.setExpected(ByteString.copyFrom(expected));
      }
      CompareAndSwapRequest req = b.build();
      return call(s -> s.compareAndSwap(req)).getSwapped();
    } finally {
      writeLock.unlock();
    }
  }

  /** Lists keys with {@code prefix} in sorted order, after {@code startAfter} (exclusive). */
  public ScanResponse scan(String prefix, String startAfter, int limit) {
    ScanRequest req =
        ScanRequest.newBuilder().setPrefix(prefix).setStartAfter(startAfter).setLimit(limit).build();
    return call(s -> s.scan(req));
  }

  /** One node's view of the cluster (not redirected). */
  public StatusResponse status(String address) {
    return KVGrpc.newBlockingStub(channel(address))
        .withDeadlineAfter(timeout.toMillis(), TimeUnit.MILLISECONDS)
        .status(StatusRequest.getDefaultInstance());
  }

  // ------------------------------------------------------------------ internals

  private ManagedChannel channel(String address) {
    return channels.computeIfAbsent(address, channelFactory);
  }

  <T> T call(Function<KVGrpc.KVBlockingStub, T> rpc) {
    StatusRuntimeException last = null;
    long backoffMs = 50;
    for (int attempt = 0; attempt < maxAttempts; attempt++) {
      String target = leader != null ? leader : addresses.get(attempt % addresses.size());
      KVGrpc.KVBlockingStub stub =
          KVGrpc.newBlockingStub(channel(target))
              .withDeadlineAfter(timeout.toMillis(), TimeUnit.MILLISECONDS);
      try {
        T result = rpc.apply(stub);
        leader = target;
        return result;
      } catch (StatusRuntimeException e) {
        if (!RETRYABLE.contains(e.getStatus().getCode())) {
          throw e;
        }
        last = e;
        Metadata trailers = e.getTrailers();
        String hint = trailers == null ? null : trailers.get(LEADER_KEY);
        if (hint != null && !hint.isEmpty()) {
          if (!addresses.contains(hint)) {
            addresses.add(hint);
          }
          leader = hint;
          continue; // follow the redirect immediately
        }
        leader = null;
        sleepQuietly((long) (backoffMs * (0.5 + ThreadLocalRandom.current().nextDouble())));
        backoffMs = Math.min(backoffMs * 2, 1000);
      }
    }
    throw Objects.requireNonNull(last);
  }

  private static void sleepQuietly(long ms) {
    try {
      Thread.sleep(ms);
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      throw new IllegalStateException("interrupted while retrying", e);
    }
  }

  @Override
  public void close() {
    for (ManagedChannel ch : channels.values()) {
      ch.shutdown();
    }
    for (ManagedChannel ch : channels.values()) {
      try {
        if (!ch.awaitTermination(2, TimeUnit.SECONDS)) {
          ch.shutdownNow();
        }
      } catch (InterruptedException e) {
        ch.shutdownNow();
        Thread.currentThread().interrupt();
      }
    }
    channels.clear();
  }

  static String commonName(Path certPem) throws IOException {
    try (InputStream in = Files.newInputStream(certPem)) {
      X509Certificate cert =
          (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(in);
      for (Rdn rdn : new LdapName(cert.getSubjectX500Principal().getName()).getRdns()) {
        if ("CN".equalsIgnoreCase(rdn.getType())) {
          return rdn.getValue().toString();
        }
      }
      throw new IOException("certificate has no CN: " + certPem);
    } catch (CertificateException | InvalidNameException e) {
      throw new IOException("cannot read certificate " + certPem, e);
    }
  }

  // ------------------------------------------------------------------ builder

  public static final class Builder {
    private List<String> addresses = List.of();
    private Path caFile;
    private Path certFile;
    private Path keyFile;
    private String identity;
    private Duration timeout = Duration.ofSeconds(3);
    private int maxAttempts = 10;
    private Function<String, ManagedChannel> channelFactory;

    private Builder() {}

    public Builder addresses(List<String> addresses) {
      this.addresses = List.copyOf(addresses);
      return this;
    }

    /** Enables mutual TLS. The key must be PEM-encoded PKCS#8. */
    public Builder tls(Path caFile, Path certFile, Path keyFile) {
      this.caFile = caFile;
      this.certFile = certFile;
      this.keyFile = keyFile;
      return this;
    }

    /** Overrides the identity prefix of the client id (defaults to the certificate CN). */
    public Builder identity(String identity) {
      this.identity = identity;
      return this;
    }

    public Builder timeout(Duration timeout) {
      this.timeout = timeout;
      return this;
    }

    public Builder maxAttempts(int maxAttempts) {
      this.maxAttempts = maxAttempts;
      return this;
    }

    /** For tests: supply channels directly (e.g. in-process transport). */
    Builder channelFactory(Function<String, ManagedChannel> factory) {
      this.channelFactory = factory;
      return this;
    }

    public KvClient build() throws IOException {
      if (addresses.isEmpty()) {
        throw new IllegalArgumentException("at least one address is required");
      }
      if (maxAttempts < 1) {
        throw new IllegalArgumentException("maxAttempts must be >= 1");
      }
      String id = identity;
      if (channelFactory == null) {
        ChannelCredentials creds;
        if (caFile != null) {
          creds =
              TlsChannelCredentials.newBuilder()
                  .keyManager(certFile.toFile(), keyFile.toFile())
                  .trustManager(caFile.toFile())
                  .build();
          if (id == null) {
            id = commonName(certFile);
          }
        } else {
          creds = InsecureChannelCredentials.create();
        }
        final ChannelCredentials c = creds;
        channelFactory = addr -> Grpc.newChannelBuilder(addr, c).build();
      }
      return new KvClient(this, id != null ? id : "insecure-dev");
    }
  }
}
