package matchledger;

import com.sun.net.httpserver.Headers;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/** Loopback-only HTTP boundary. The broker alone owns authoritative native execution. */
final class Gateway implements AutoCloseable {
    private static final int MAX_BODY_BYTES = 8192;
    private final Broker broker;
    private final HttpServer server;
    private final ThreadPoolExecutor executor;
    private final Semaphore admission;
    private final int maxInFlight;
    private final int timeoutMs;
    private final long started = System.nanoTime();
    private final AtomicBoolean closed = new AtomicBoolean();

    Gateway(Broker broker, int port, int maxInFlight, int timeoutMs) throws IOException {
        if (port < 0 || port > 65535) throw new IllegalArgumentException("port must be 0..65535");
        if (maxInFlight < 1 || maxInFlight > 256) throw new IllegalArgumentException("max-in-flight must be 1..256");
        if (timeoutMs < 1 || timeoutMs > 30000) throw new IllegalArgumentException("timeout-ms must be 1..30000");
        this.broker = broker; this.maxInFlight = maxInFlight; this.timeoutMs = timeoutMs;
        admission = new Semaphore(maxInFlight);
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 128);
        // Two extra workers can answer health/metrics and refuse admission during native overload.
        // CallerRunsPolicy bounds executor growth. This local server is not a slow-client DoS defense.
        executor = new ThreadPoolExecutor(maxInFlight + 2, maxInFlight + 2, 0, TimeUnit.SECONDS,
                new ArrayBlockingQueue<>(maxInFlight), Thread.ofPlatform().daemon(true)
                    .name("matchledger-http-", 0).factory(), new ThreadPoolExecutor.CallerRunsPolicy());
        server.setExecutor(executor);
        server.createContext("/", this::handle);
    }

    void start() { server.start(); }
    int port() { return server.getAddress().getPort(); }

    private void handle(HttpExchange exchange) {
        long processingStarted = System.nanoTime();
        boolean admitted = false;
        try {
            localBoundary(exchange);
            String path = exchange.getRequestURI().getPath();
            String method = exchange.getRequestMethod();
            String expected = expectedMethod(path);
            if (expected == null) throw new ApiException(404, "NOT_FOUND", "Unknown endpoint.");
            if (!expected.equals(method)) {
                exchange.getResponseHeaders().set("Allow", expected);
                throw new ApiException(405, "METHOD_NOT_ALLOWED", "This endpoint requires " + expected + ".");
            }
            if (!path.equals("/v1/book") && exchange.getRequestURI().getRawQuery() != null)
                throw Command.invalid("This endpoint does not accept query parameters.");
            int budgetMs = timeout(exchange.getRequestHeaders());
            if (method.equals("GET")) rejectReadBody(exchange.getRequestHeaders());
            if (path.equals("/health")) {
                boolean ready = broker.available();
                send(exchange, new Reply(ready ? 200 : 503, health(ready))); return;
            }
            if (path.equals("/metrics")) {
                send(exchange, new Reply(200, metrics())); return;
            }
            if (!admission.tryAcquire()) {
                broker.noteAdmissionRejection();
                send(exchange, Reply.error(429, "OVERLOADED", "HTTP admission is full; retry later.", "not_submitted", null)); return;
            }
            admitted = true;
            Command command = switch (path) {
                case "/v1/orders" -> Command.add(body(exchange));
                case "/v1/cancels" -> Command.cancel(body(exchange));
                case "/v1/book" -> Command.book(depth(exchange.getRequestURI().getRawQuery()));
                case "/v1/stats" -> Command.stats();
                default -> Command.order(path.substring("/v1/orders/".length()));
            };
            long deadline = processingStarted + TimeUnit.MILLISECONDS.toNanos(budgetMs);
            send(exchange, broker.await(broker.submit(command, deadline)));
        } catch (ApiException error) {
            trySend(exchange, Reply.error(error.status, error.code, error.getMessage(), "not_submitted", null));
        } catch (Json.Invalid error) {
            trySend(exchange, Reply.error(400, "INVALID_JSON", error.getMessage(), "not_submitted", null));
        } catch (IOException disconnected) {
            // A disconnected HTTP client does not cancel an admitted native operation.
        } catch (RuntimeException error) {
            System.err.println("matchledger: HTTP handler failed (" + error.getClass().getSimpleName() + ").");
            trySend(exchange, Reply.error(500, "INTERNAL_ERROR", "The HTTP handler could not complete this response.", null, null));
        } finally {
            if (admitted) admission.release();
            exchange.close();
        }
    }

    private static String expectedMethod(String path) {
        if (path.equals("/v1/orders") || path.equals("/v1/cancels")) return "POST";
        if (path.equals("/v1/book") || path.equals("/v1/stats") || path.equals("/health")
                || path.equals("/metrics") || path.startsWith("/v1/orders/")) return "GET";
        return null;
    }

    private void localBoundary(HttpExchange exchange) {
        String host = singleHeader(exchange.getRequestHeaders(), "Host", true);
        if (!localUri("http://" + host, false))
            throw new ApiException(403, "LOCAL_ONLY", "Host must address this loopback service.");
        String origin = singleHeader(exchange.getRequestHeaders(), "Origin", false);
        if (origin != null && !localUri(origin, true))
            throw new ApiException(403, "LOCAL_ONLY", "Origin must match this loopback service.");
    }

    private boolean localUri(String value, boolean origin) {
        try {
            URI uri = new URI(value);
            String host = uri.getHost();
            int candidatePort = uri.getPort() < 0 ? 80 : uri.getPort();
            return "http".equals(uri.getScheme()) && host != null
                    && (host.equalsIgnoreCase("localhost") || host.equals("127.0.0.1"))
                    && candidatePort == port() && uri.getRawUserInfo() == null
                    && (uri.getRawPath() == null || uri.getRawPath().isEmpty())
                    && uri.getRawQuery() == null && uri.getRawFragment() == null
                    && (!origin || uri.getRawAuthority() != null);
        } catch (URISyntaxException invalid) { return false; }
    }

    private int timeout(Headers headers) {
        String value = singleHeader(headers, "X-Request-Timeout-Ms", false);
        return value == null ? timeoutMs : positive(value, 30000, "X-Request-Timeout-Ms");
    }

    private static int depth(String query) {
        if (query == null) return 10;
        if (!query.startsWith("depth=") || query.indexOf('&') >= 0)
            throw Command.invalid("Only one depth query parameter is accepted.");
        return positive(query.substring("depth=".length()), 100, "depth");
    }

    private static int positive(String text, int maximum, String field) {
        if (!text.matches("[1-9][0-9]{0,4}")) throw Command.invalid(field + " must be a positive decimal integer.");
        int value = Integer.parseInt(text);
        if (value > maximum) throw Command.invalid(field + " must be at most " + maximum + ".");
        return value;
    }

    private static String singleHeader(Headers headers, String name, boolean required) {
        List<String> values = headers.get(name);
        if (values == null || values.isEmpty()) {
            if (required) throw Command.invalid("Missing " + name + " header.");
            return null;
        }
        if (values.size() != 1) throw Command.invalid("Duplicate " + name + " header.");
        return values.getFirst();
    }

    private static long contentLength(Headers headers) {
        String value = singleHeader(headers, "Content-Length", false);
        if (value == null) return -1;
        if (!value.matches("[0-9]{1,19}")) throw Command.invalid("Invalid Content-Length.");
        try { return Long.parseLong(value); }
        catch (NumberFormatException error) { throw Command.invalid("Invalid Content-Length."); }
    }

    private static void rejectReadBody(Headers headers) {
        if (contentLength(headers) > 0 || headers.containsKey("Transfer-Encoding"))
            throw Command.invalid("GET endpoints do not accept a request body.");
    }

    private static Map<String, Object> body(HttpExchange exchange) throws IOException {
        String type = singleHeader(exchange.getRequestHeaders(), "Content-Type", false);
        if (type == null || !type.toLowerCase(Locale.ROOT).matches("application/json(?:\\s*;\\s*charset=(?:utf-8|\"utf-8\"))?"))
            throw new ApiException(415, "UNSUPPORTED_MEDIA_TYPE", "Use application/json with optional charset=utf-8.");
        if (contentLength(exchange.getRequestHeaders()) > MAX_BODY_BYTES)
            throw new ApiException(413, "BODY_TOO_LARGE", "JSON body exceeds 8192 bytes.");
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        InputStream input = exchange.getRequestBody();
        byte[] buffer = new byte[1024];
        int count;
        while ((count = input.read(buffer, 0, Math.min(buffer.length, MAX_BODY_BYTES + 1 - output.size()))) != -1) {
            output.write(buffer, 0, count);
            if (output.size() > MAX_BODY_BYTES)
                throw new ApiException(413, "BODY_TOO_LARGE", "JSON body exceeds 8192 bytes.");
        }
        return Json.object(Json.utf8(output.toByteArray()));
    }

    private Map<String, Object> health(boolean ready) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("ready", ready); result.put("status", ready ? "ready" : "unavailable");
        result.put("protocol", broker.startup().get("protocol")); result.put("durable", broker.startup().get("durable"));
        result.put("native", broker.startup());
        Map<String, Object> counters = broker.metrics();
        for (String key : List.of("queue_size", "queue_capacity", "native_running", "sequence")) result.put(key, counters.get(key));
        result.put("in_flight", maxInFlight - admission.availablePermits()); result.put("max_in_flight", maxInFlight);
        result.put("uptime_ms", TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started));
        return result;
    }

    private Map<String, Object> metrics() {
        boolean ready = broker.available();
        Map<String, Object> result = broker.metrics();
        result.put("ready", ready); result.put("in_flight", maxInFlight - admission.availablePermits());
        result.put("max_in_flight", maxInFlight);
        result.put("uptime_ms", TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started));
        return result;
    }

    private static void trySend(HttpExchange exchange, Reply reply) {
        try { send(exchange, reply); } catch (IOException disconnected) { }
    }

    private static void send(HttpExchange exchange, Reply reply) throws IOException {
        byte[] bytes = Json.stringify(reply.body()).getBytes(StandardCharsets.UTF_8);
        Headers headers = exchange.getResponseHeaders();
        headers.set("Content-Type", "application/json; charset=utf-8");
        headers.set("Cache-Control", "no-store"); headers.set("X-Content-Type-Options", "nosniff");
        if (reply.status() == 429) headers.set("Retry-After", "1");
        if (exchange.getRequestMethod().equals("HEAD")) exchange.sendResponseHeaders(reply.status(), -1);
        else {
            exchange.sendResponseHeaders(reply.status(), bytes.length);
            exchange.getResponseBody().write(bytes);
        }
    }

    @Override public void close() {
        if (!closed.compareAndSet(false, true)) return;
        broker.close();
        server.stop(1);
        executor.shutdown();
        try {
            if (!executor.awaitTermination(2, TimeUnit.SECONDS)) executor.shutdownNow();
        } catch (InterruptedException interrupted) {
            executor.shutdownNow(); Thread.currentThread().interrupt();
        }
    }
}
