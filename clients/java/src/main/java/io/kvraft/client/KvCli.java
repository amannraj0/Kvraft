package io.kvraft.client;

import io.grpc.StatusRuntimeException;
import io.kvraft.v1.StatusResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Optional;

/**
 * Command-line client.
 *
 * <pre>
 * java -jar kvraft-client-1.0.0-all.jar --ca ca.pem --cert client-admin.pem --key client-admin.key \
 *      put greeting hello
 * </pre>
 */
public final class KvCli {
  private KvCli() {}

  public static void main(String[] argv) throws Exception {
    String servers = "localhost:7001,localhost:7002,localhost:7003";
    String ca = null;
    String cert = null;
    String key = null;
    List<String> args = new ArrayList<>();
    for (int i = 0; i < argv.length; i++) {
      switch (argv[i]) {
        case "--servers" -> servers = argv[++i];
        case "--ca" -> ca = argv[++i];
        case "--cert" -> cert = argv[++i];
        case "--key" -> key = argv[++i];
        default -> args.add(argv[i]);
      }
    }
    if (args.isEmpty()) {
      usage();
    }
    KvClient.Builder b = KvClient.builder().addresses(Arrays.asList(servers.split(",")));
    if (ca != null) {
      if (cert == null || key == null) {
        usage();
      }
      b.tls(Path.of(ca), Path.of(cert), Path.of(key));
    }
    int code;
    try (KvClient client = b.build()) {
      code = run(client, args);
    } catch (StatusRuntimeException e) {
      System.err.println("error: " + e.getStatus().getCode() + ": " + e.getStatus().getDescription());
      code = 3;
    }
    System.exit(code);
  }

  private static int run(KvClient client, List<String> a) {
    switch (a.get(0)) {
      case "get" -> {
        need(a, 2);
        Optional<byte[]> v = client.get(a.get(1));
        if (v.isEmpty()) {
          System.err.println("(not found)");
          return 1;
        }
        System.out.println(new String(v.get(), StandardCharsets.UTF_8));
      }
      case "put" -> {
        need(a, 3);
        client.put(a.get(1), a.get(2).getBytes(StandardCharsets.UTF_8));
        System.out.println("OK");
      }
      case "delete" -> {
        need(a, 2);
        System.out.println(client.delete(a.get(1)) ? "deleted" : "(not found)");
      }
      case "cas" -> {
        need(a, 4);
        byte[] expected = "-".equals(a.get(2)) ? null : a.get(2).getBytes(StandardCharsets.UTF_8);
        boolean ok = client.compareAndSwap(a.get(1), expected, a.get(3).getBytes(StandardCharsets.UTF_8));
        System.out.println(ok ? "swapped" : "not swapped");
        return ok ? 0 : 2;
      }
      case "status" -> {
        for (String addr : client.addresses()) {
          try {
            StatusResponse s = client.status(addr);
            System.out.printf(
                "%s  %-9s term=%d leader=%s commit=%d applied=%d keys=%d%n",
                s.getNodeId(), s.getRole(), s.getTerm(), s.getLeaderId(),
                s.getCommitIndex(), s.getLastApplied(), s.getKeyCount());
          } catch (StatusRuntimeException e) {
            System.out.printf("%s  unreachable (%s)%n", addr, e.getStatus().getCode());
          }
        }
      }
      default -> usage();
    }
    return 0;
  }

  private static void need(List<String> a, int n) {
    if (a.size() != n) {
      usage();
    }
  }

  private static void usage() {
    System.err.println(
        "usage: kvcli [--servers h:p,...] [--ca F --cert F --key F] "
            + "get K | put K V | delete K | cas K EXPECTED NEW | status");
    System.exit(2);
  }
}
