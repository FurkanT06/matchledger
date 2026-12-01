package matchledger;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;

/** Launches exactly one journal-backed native child and its loopback HTTP gateway. */
public final class Main {
    private Main() { }
    private static final String USAGE = "Usage: matchledger.Main --engine PATH --journal PATH "
            + "[--port 8080] [--queue-capacity 32] [--max-in-flight 64] [--timeout-ms 2000]";

    public static void main(String[] args) {
        if (args.length == 1 && args[0].equals("--help")) { System.out.println(USAGE); return; }
        try {
            Map<String, String> options = options(args);
            Path engine = Path.of(required(options, "--engine")).toAbsolutePath();
            Path journal = Path.of(required(options, "--journal")).toAbsolutePath();
            if (!Files.isRegularFile(engine) || !Files.isExecutable(engine))
                throw new IllegalArgumentException("--engine must name an executable native binary.");
            if (!Files.isDirectory(journal.getParent()))
                throw new IllegalArgumentException("Journal parent directory must already exist; scripts/serve.py creates and synchronizes it.");
            int port = number(options, "--port", 8080, 65535);
            int queue = number(options, "--queue-capacity", 32, 4096);
            int inFlight = number(options, "--max-in-flight", 64, 256);
            int timeout = number(options, "--timeout-ms", 2000, 30000);
            run(engine, journal, port, queue, inFlight, timeout);
        } catch (IllegalArgumentException | IOException error) {
            System.err.println(Json.stringify(Map.of("gateway_ready", false, "error", error.getMessage())));
            System.err.println(USAGE);
            System.exit(2);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private static void run(Path engine, Path journal, int port, int queue, int inFlight, int timeout)
            throws IOException, InterruptedException {
        try (NativeProcess child = new NativeProcess(engine, journal); Broker broker = new Broker(child, queue);
                Gateway gateway = new Gateway(broker, port, inFlight, timeout)) {
            Thread shutdown = new Thread(gateway::close, "matchledger-shutdown");
            Runtime.getRuntime().addShutdownHook(shutdown);
            try {
                gateway.start();
                System.err.println(Json.stringify(Map.of("gateway_ready", true, "port", gateway.port(), "durable", true)));
                new CountDownLatch(1).await();
            } finally {
                try { Runtime.getRuntime().removeShutdownHook(shutdown); }
                catch (IllegalStateException shutdownInProgress) { }
            }
        }
    }

    private static Map<String, String> options(String[] args) {
        Set<String> names = Set.of("--engine", "--journal", "--port", "--queue-capacity", "--max-in-flight", "--timeout-ms");
        Map<String, String> result = new HashMap<>();
        for (int index = 0; index < args.length; index += 2) {
            if (!names.contains(args[index]) || index + 1 >= args.length || args[index + 1].startsWith("--"))
                throw new IllegalArgumentException("Unknown option or missing option value.");
            if (result.putIfAbsent(args[index], args[index + 1]) != null)
                throw new IllegalArgumentException("Duplicate option " + args[index] + ".");
        }
        return result;
    }

    private static String required(Map<String, String> options, String name) {
        String value = options.get(name);
        if (value == null || value.isBlank()) throw new IllegalArgumentException("Missing required " + name + ".");
        return value;
    }

    private static int number(Map<String, String> options, String name, int fallback, int maximum) {
        String text = options.get(name);
        if (text == null) return fallback;
        if (!text.matches("[1-9][0-9]{0,4}")) throw new IllegalArgumentException(name + " must be a positive decimal integer.");
        int value = Integer.parseInt(text);
        if (value > maximum) throw new IllegalArgumentException(name + " must be at most " + maximum + ".");
        return value;
    }
}
