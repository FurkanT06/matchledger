package matchledger;

import java.io.IOException;
import java.math.BigDecimal;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;

/** Dependency-free Java contract tests. Fake transport races are separate from real native integration. */
public final class GatewayTests {
    private static int checks;
    private static int groups;
    private GatewayTests() { }

    @FunctionalInterface private interface Checked { void run() throws Exception; }
    @FunctionalInterface private interface Responder { String reply(String command, int call) throws Exception; }

    public static void main(String[] args) throws Exception {
        group("strict JSON and UTF-8", GatewayTests::json);
        group("DTO validation and canonical protocol", GatewayTests::dto);
        group("native startup contract", GatewayTests::startup);
        group("bounded queue admission", GatewayTests::boundedQueue);
        group("expiry before native dispatch", GatewayTests::queuedExpiry);
        group("timeout retains native execution ownership", GatewayTests::dispatchedTimeout);
        group("read timeout has no mutation uncertainty", GatewayTests::readTimeout);
        group("native EOF drains pending work", GatewayTests::nativeFailure);
        group("native response correlation fails closed", GatewayTests::correlationFailure);
        group("shutdown resolves queued and running outcomes", GatewayTests::shutdown);
        group("sequence metrics do not regress on replay", GatewayTests::replaySequence);
        group("real HTTP boundary with injected transport", GatewayTests::httpBoundary);
        group("HTTP admission permits restored after timeout", GatewayTests::httpAdmission);
        System.out.println("Java gateway tests passed: " + groups + " groups, " + checks + " explicit checks.");
    }

    private static void group(String name, Checked test) throws Exception {
        test.run(); groups++; System.out.println("PASS " + name);
    }

    private static void check(boolean condition, String message) {
        checks++; if (!condition) throw new AssertionError(message);
    }

    private static void equal(Object actual, Object expected, String message) {
        check(java.util.Objects.equals(actual, expected), message + ": expected=" + expected + ", actual=" + actual);
    }

    private static void rejects(Class<? extends Throwable> type, Checked operation, String message) throws Exception {
        try { operation.run(); }
        catch (Throwable failure) {
            check(type.isInstance(failure), message + ": wrong failure " + failure); return;
        }
        check(false, message + ": no failure");
    }

    private static void eventually(BooleanSupplier condition, String message) throws Exception {
        long limit = deadline(3000);
        while (!condition.getAsBoolean() && System.nanoTime() - limit < 0) Thread.sleep(1);
        check(condition.getAsBoolean(), message);
    }

    private static long deadline(int milliseconds) { return System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(milliseconds); }
    private static Command add(String id) { return Command.add(addBody(id)); }
    private static Map<String, Object> addBody(String id) {
        return new LinkedHashMap<>(Map.of("request_id", id, "order_id", "order-" + id, "side", "BUY",
                "price", 100L, "quantity", 10L, "time_in_force", "GTC"));
    }

    private static void json() throws Exception {
        Map<String, Object> parsed = Json.object("{\"text\":\"a\\n\\t\\uD83D\\uDE80\\/\\\\\\\"\",\"n\":null,\"list\":[true,false,-5,1.5,2e3]}");
        equal(Json.object(Json.stringify(parsed)), parsed, "JSON round trip preserves data");
        equal(Json.parse("9223372036854775807"), Long.MAX_VALUE, "maximum integer");
        equal(Json.parse("-9223372036854775808"), Long.MIN_VALUE, "minimum integer");
        check(Json.parse("1.0") instanceof BigDecimal, "fraction is distinguishable from integer token");
        String[] invalid = {"", " ", "{}x", "{\"x\":1,\"x\":2}", "{\"x\":null,\"\\u0078\":1}",
                "[1,]", "{\"a\":1,}", "{\"a\" 1}", "[truefalse]", "01", "-01", "+1", "1.", "1e", "1e+",
                "NaN", "Infinity", "9223372036854775808", "-9223372036854775809", "1e99999999999",
                "\"\\x\"", "\"\\uD800\"", "\"\\uDC00\"", "\"\\uD800\\u0041\"", "\"\\u00xz\"", "\"raw\nline\"",
                "\"" + (char) 0xd800 + "\"", "\"" + (char) 0xdc00 + "\"", "\u00a0{}"};
        for (String value : invalid) rejects(Json.Invalid.class, () -> Json.parse(value), "reject malformed JSON");
        Json.parse("[".repeat(32) + "]".repeat(32));
        rejects(Json.Invalid.class, () -> Json.parse("[".repeat(33) + "]".repeat(33)), "empty nested array depth bound");
        rejects(Json.Invalid.class, () -> Json.parse("{\"x\":".repeat(33) + "0" + "}".repeat(33)), "nested object depth bound");
        rejects(Json.Invalid.class, () -> Json.object("[]"), "DTO root must be object");
        rejects(Json.Invalid.class, () -> Json.utf8(new byte[]{(byte) 0xc3, 0x28}), "invalid UTF-8 continuation");
        rejects(Json.Invalid.class, () -> Json.utf8(new byte[]{(byte) 0xc0, (byte) 0xaf}), "overlong UTF-8");
        rejects(Json.Invalid.class, () -> Json.utf8(new byte[]{(byte) 0xed, (byte) 0xa0, (byte) 0x80}), "UTF-8 surrogate");
        rejects(Json.Invalid.class, () -> Json.stringify(String.valueOf((char) 0xd800)), "writer rejects unpaired surrogate");
        Object nested = List.of();
        for (int index = 0; index < 32; index++) nested = List.of(nested);
        Object excessiveDepth = nested;
        rejects(Json.Invalid.class, () -> Json.stringify(excessiveDepth), "writer applies same container depth bound");
        equal(Json.utf8("π🚀".getBytes(StandardCharsets.UTF_8)), "π🚀", "valid multi-byte UTF-8");
    }

    private static void dto() throws Exception {
        equal(add("r1").line(), "ADD\tr1\torder-r1\tBUY\t100\t10\tGTC", "canonical add command");
        equal(Command.cancel(Map.of("request_id", "cancel1", "order_id", "x")).line(), "CANCEL\tcancel1\tx", "canonical cancel command");
        equal(Command.book(100).line(), "BOOK\t100", "depth upper bound");
        for (Object value : List.of(0L, -1L, 1_000_000_001L, true, "100", new BigDecimal("100.0"))) {
            Map<String, Object> body = addBody("r"); body.put("price", value);
            rejects(ApiException.class, () -> Command.add(body), "invalid price type/range");
        }
        for (String key : List.of("request_id", "order_id", "side", "price", "quantity", "time_in_force")) {
            Map<String, Object> body = addBody("r"); body.remove(key);
            rejects(ApiException.class, () -> Command.add(body), "missing DTO field");
        }
        Map<String, Object> extra = addBody("r"); extra.put("admin", true);
        rejects(ApiException.class, () -> Command.add(extra), "unknown DTO field");
        Map<String, Object> nested = addBody("r"); nested.put("side", Map.of("value", "BUY"));
        rejects(ApiException.class, () -> Command.add(nested), "nested DTO value");
        for (String id : List.of("", "a".repeat(65), "x\tCANCEL", "x\ny", "é", "_first", "x/y"))
            rejects(ApiException.class, () -> Command.order(id), "unsafe identifier");
        equal(Command.id("a".repeat(64), "id").length(), 64, "maximum identifier length");
        rejects(ApiException.class, () -> Command.book(0), "zero depth");
        rejects(ApiException.class, () -> Command.book(101), "excess depth");
        Map<String, Object> exponent = Json.object("{\"request_id\":\"r\",\"order_id\":\"o\",\"side\":\"BUY\",\"price\":1e2,\"quantity\":1,\"time_in_force\":\"GTC\"}");
        rejects(ApiException.class, () -> Command.add(exponent), "exponent is not an integer token");
    }

    private static void startup() throws Exception {
        Broker.validateStartup(ready());
        for (Map.Entry<String, Object> invalid : Map.<String, Object>of("ready", false, "protocol", 2L,
                "durable", false, "sequence", -1L, "recovered_records", 0, "truncated_tail_bytes", "0").entrySet()) {
            Map<String, Object> value = ready(); value.put(invalid.getKey(), invalid.getValue());
            rejects(IllegalArgumentException.class, () -> Broker.validateStartup(value), "invalid native startup");
        }
    }

    private static void boundedQueue() throws Exception {
        Fake transport = new Fake(true);
        try (Broker broker = new Broker(transport, 1)) {
            Broker.Ticket first = broker.submit(add("one"), deadline(3000)); transport.entered();
            Broker.Ticket second = broker.submit(add("two"), deadline(3000));
            Reply rejected = broker.await(broker.submit(add("three"), deadline(3000)));
            equal(rejected.status(), 429, "full native queue rejected");
            equal(rejected.body().get("outcome"), "not_submitted", "overload cannot imply dispatch");
            equal(broker.metrics().get("queue_size"), 1, "queue remains bounded");
            transport.release.countDown();
            equal(broker.await(first).body().get("request_id"), "one", "first response correlation");
            equal(broker.await(second).body().get("request_id"), "two", "second response correlation");
            equal(transport.commands.size(), 2, "rejected command never executed");
            equal(broker.metrics().get("rejected"), 1L, "rejection counter");
        }
    }

    private static void queuedExpiry() throws Exception {
        Fake transport = new Fake(true);
        try (Broker broker = new Broker(transport, 1)) {
            Broker.Ticket first = broker.submit(add("block"), deadline(3000)); transport.entered();
            Broker.Ticket queued = broker.submit(add("expires"), deadline(35));
            Reply expired = broker.await(queued);
            equal(expired.status(), 504, "queued deadline status");
            equal(expired.body().get("code"), "EXPIRED_BEFORE_DISPATCH", "queued deadline code");
            equal(expired.body().get("outcome"), "not_submitted", "queued deadline outcome");
            equal(broker.metrics().get("queue_size"), 0, "expired ticket releases queue capacity once");
            Broker.Ticket replacement = broker.submit(add("replacement"), deadline(3000));
            transport.release.countDown(); broker.await(first); broker.await(replacement);
            check(transport.commands.stream().noneMatch(line -> line.contains("expires")), "expired command never reached transport");
            equal(broker.metrics().get("expired_before_dispatch"), 1L, "expiry counted once");
        }
    }

    private static void dispatchedTimeout() throws Exception {
        Fake transport = new Fake(true);
        try (Broker broker = new Broker(transport, 1)) {
            Broker.Ticket first = broker.submit(add("unknown"), deadline(500)); transport.entered();
            Reply timeout = broker.await(first);
            equal(timeout.status(), 504, "dispatched timeout status");
            equal(timeout.body().get("code"), "OUTCOME_UNKNOWN", "dispatched timeout code");
            equal(timeout.body().get("retry_same_request"), true, "same identity retry instruction");
            equal(first.state.get(), Broker.State.DISPATCHED, "timed-out work keeps native ownership");
            Broker.Ticket second = broker.submit(add("next"), deadline(3000));
            equal(broker.await(broker.submit(add("extra"), deadline(3000))).status(), 429, "timeout creates no execution slot");
            equal(transport.commands.size(), 1, "second command waits for native response");
            transport.release.countDown();
            equal(broker.await(second).body().get("request_id"), "next", "late response cannot be assigned to next request");
            eventually(() -> first.result.isDone(), "late response is consumed");
            equal(first.result.join().status(), 200, "native result survives client timeout internally");
            equal(broker.metrics().get("unknown_after_dispatch"), 1L, "uncertainty counted once");
            equal(broker.metrics().get("completed"), 2L, "both native responses completed");
        }
    }

    private static void readTimeout() throws Exception {
        Fake transport = new Fake(true);
        try (Broker broker = new Broker(transport, 1)) {
            Broker.Ticket read = broker.submit(Command.stats(), deadline(500)); transport.entered();
            Reply response = broker.await(read);
            equal(response.body().get("code"), "READ_TIMEOUT", "read timeout code");
            equal(response.body().get("outcome"), "read_not_completed", "read outcome");
            check(!response.body().containsKey("retry_same_request"), "read has no mutation retry identity");
            equal(broker.metrics().get("unknown_after_dispatch"), 0L, "read does not count as unknown mutation");
            transport.release.countDown(); eventually(() -> read.result.isDone(), "late read response consumed");
        }
    }

    private static void nativeFailure() throws Exception {
        Fake transport = new Fake(true);
        transport.responder = (line, count) -> { throw new IOException("injected EOF"); };
        try (Broker broker = new Broker(transport, 2)) {
            Broker.Ticket first = broker.submit(add("running"), deadline(3000)); transport.entered();
            Broker.Ticket second = broker.submit(add("queued"), deadline(3000));
            transport.release.countDown();
            Reply uncertain = broker.await(first); Reply unsent = broker.await(second);
            equal(uncertain.status(), 503, "native EOF status");
            equal(uncertain.body().get("outcome"), "unknown", "native EOF after dispatch is unknown");
            equal(uncertain.body().get("retry_same_request"), true, "native EOF safe retry hint");
            equal(unsent.body().get("outcome"), "not_submitted", "pending work explicitly rejected");
            check(!broker.available(), "failed child makes gateway unavailable");
            equal(broker.await(broker.submit(add("late"), deadline(1000))).status(), 503, "new work rejected while unavailable");
            equal(transport.commands.size(), 1, "no execution after native failure");
        }
    }

    private static void correlationFailure() throws Exception {
        Fake transport = new Fake(false);
        transport.responder = (line, call) -> response("ADD\twrong\twrong-order\tBUY\t100\t10\tGTC", call);
        try (Broker broker = new Broker(transport, 1)) {
            Reply response = broker.await(broker.submit(add("correct"), deadline(3000)));
            equal(response.status(), 503, "wrong native correlation fails closed");
            equal(response.body().get("request_id"), "correct", "failure still identifies caller request");
            check(!broker.available(), "corrupt native response disables gateway");
        }
    }

    private static void shutdown() throws Exception {
        Fake transport = new Fake(true);
        Broker broker = new Broker(transport, 1);
        Broker.Ticket first = broker.submit(add("running-close"), deadline(3000)); transport.entered();
        Broker.Ticket second = broker.submit(add("pending-close"), deadline(3000));
        broker.close(); broker.close();
        equal(broker.await(first).body().get("outcome"), "unknown", "shutdown running outcome");
        equal(broker.await(second).body().get("outcome"), "not_submitted", "shutdown queued outcome");
        check(!transport.isAlive(), "shutdown closes transport");
        equal(broker.metrics().get("queue_size"), 0, "shutdown drains native queue");
        equal(broker.metrics().get("native_running"), false, "shutdown releases running gauge");
    }

    private static void replaySequence() throws Exception {
        Fake transport = new Fake(false);
        transport.responder = (line, call) -> {
            Map<String, Object> reply = Json.object(response(line, call));
            reply.put("sequence", call == 1 ? 12L : 3L); reply.put("replayed", call > 1);
            return Json.stringify(reply);
        };
        try (Broker broker = new Broker(transport, 1)) {
            broker.await(broker.submit(add("newer"), deadline(2000)));
            Reply replay = broker.await(broker.submit(add("older"), deadline(2000)));
            equal(replay.body().get("sequence"), 3L, "replay retains original sequence");
            equal(broker.metrics().get("sequence"), 12L, "health sequence never regresses");
        }
    }

    private static void httpBoundary() throws Exception {
        Fake transport = new Fake(false);
        try (Broker broker = new Broker(transport, 4); Gateway gateway = new Gateway(broker, 0, 2, 1000);
                HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build()) {
            gateway.start(); String base = "http://127.0.0.1:" + gateway.port();
            HttpResponse<String> health = send(client, request(base, "/health").GET().build());
            equal(health.statusCode(), 200, "health status");
            equal(Json.object(health.body()).get("ready"), true, "health ready flag");
            equal(Json.object(health.body()).get("durable"), true, "health durable flag");
            equal(health.headers().firstValue("Cache-Control").orElse(""), "no-store", "no-store response header");
            equal(health.headers().firstValue("X-Content-Type-Options").orElse(""), "nosniff", "nosniff response header");
            HttpResponse<String> valid = send(client, jsonRequest(base, "/v1/orders", Json.stringify(addBody("http"))).build());
            equal(valid.statusCode(), 200, "valid HTTP mutation");
            equal(Json.object(valid.body()).get("request_id"), "http", "HTTP mutation correlation");
            int nativeBeforeInvalid = transport.commands.size();
            equal(send(client, request(base, "/v1/orders").GET().build()).statusCode(), 405, "wrong method");
            equal(send(client, request(base, "/missing").GET().build()).statusCode(), 404, "unknown route");
            equal(send(client, request(base, "/v1/stats?extra=1").GET().build()).statusCode(), 400, "unknown query");
            for (String query : List.of("depth=1&depth=2", "depth=0", "depth=101", "depth=01", "other=2", "depth=1e1"))
                equal(send(client, request(base, "/v1/book?" + query).GET().build()).statusCode(), 400, "invalid book query");
            equal(send(client, request(base, "/v1/orders").POST(HttpRequest.BodyPublishers.ofString("{}"))
                    .header("Content-Type", "text/plain").build()).statusCode(), 415, "media type required");
            equal(send(client, jsonRequest(base, "/v1/orders", "{\"x\":1,\"x\":2}").build()).statusCode(), 400, "duplicate JSON key");
            equal(send(client, jsonRequest(base, "/v1/orders", "[]").build()).statusCode(), 400, "object DTO root required");
            equal(send(client, jsonRequest(base, "/v1/orders", "{}" + " ".repeat(8191)).build()).statusCode(), 413, "byte body limit");
            equal(send(client, request(base, "/v1/orders").header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofByteArray(new byte[]{(byte) 0xc3, 0x28})).build()).statusCode(), 400, "HTTP strict UTF-8");
            equal(send(client, request(base, "/health").header("Origin", "https://example.com").GET().build()).statusCode(), 403, "foreign browser origin rejected");
            equal(send(client, request(base, "/health").header("X-Request-Timeout-Ms", "30001").GET().build()).statusCode(), 400, "deadline override bound");
            equal(transport.commands.size(), nativeBeforeInvalid, "invalid HTTP requests never reach native transport");
            HttpResponse<String> metrics = send(client, request(base, "/metrics").GET().build());
            equal(Json.object(metrics.body()).get("in_flight"), 0L, "validation failures restore HTTP permits");
            equal(send(client, request(base, "/v1/book?depth=5").GET().build()).statusCode(), 200, "valid book read");
            equal(transport.commands.getLast(), "BOOK\t5", "book command normalization");
        }
    }

    private static void httpAdmission() throws Exception {
        Fake transport = new Fake(true);
        try (Broker broker = new Broker(transport, 2); Gateway gateway = new Gateway(broker, 0, 1, 1000);
                HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build()) {
            gateway.start(); String base = "http://127.0.0.1:" + gateway.port();
            var pending = client.sendAsync(jsonRequest(base, "/v1/orders", Json.stringify(addBody("http-timeout")))
                    .header("X-Request-Timeout-Ms", "1000").build(), HttpResponse.BodyHandlers.ofString());
            transport.entered();
            HttpResponse<String> refused = send(client, jsonRequest(base, "/v1/orders", Json.stringify(addBody("overload"))).build());
            equal(refused.statusCode(), 429, "HTTP admission refusal");
            equal(refused.headers().firstValue("Retry-After").orElse(""), "1", "overload retry hint");
            equal(send(client, request(base, "/health").GET().build()).statusCode(), 200, "health remains reachable during native blocking");
            HttpResponse<String> timedOut = pending.get(3, TimeUnit.SECONDS);
            equal(timedOut.statusCode(), 504, "real HTTP wait timeout");
            equal(Json.object(timedOut.body()).get("code"), "OUTCOME_UNKNOWN", "real HTTP timeout classification");
            eventually(() -> {
                try { return Long.valueOf(0).equals(Json.object(send(client, request(base, "/metrics").GET().build()).body()).get("in_flight")); }
                catch (Exception failure) { return false; }
            }, "timeout restores HTTP admission permit");
            equal(transport.commands.size(), 1, "rejected HTTP request did not execute");
            transport.release.countDown();
            HttpResponse<String> next = send(client, jsonRequest(base, "/v1/orders", Json.stringify(addBody("after-timeout"))).build());
            equal(next.statusCode(), 200, "subsequent HTTP work completes after late native response");
            equal(Json.object(next.body()).get("request_id"), "after-timeout", "late response cannot corrupt HTTP correlation");
        }
    }

    private static HttpRequest.Builder request(String base, String path) {
        return HttpRequest.newBuilder(URI.create(base + path)).timeout(Duration.ofSeconds(4));
    }
    private static HttpRequest.Builder jsonRequest(String base, String path, String json) {
        return request(base, path).header("Content-Type", "application/json; charset=utf-8")
                .POST(HttpRequest.BodyPublishers.ofString(json));
    }
    private static HttpResponse<String> send(HttpClient client, HttpRequest request) throws IOException, InterruptedException {
        return client.send(request, HttpResponse.BodyHandlers.ofString());
    }

    private static Map<String, Object> ready() {
        return new LinkedHashMap<>(Map.of("ready", true, "protocol", 1L, "durable", true,
                "sequence", 0L, "recovered_records", 0L, "truncated_tail_bytes", 0L));
    }

    private static String response(String command, int call) {
        String[] fields = command.split("\t");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("ok", true); result.put("code", "OK"); result.put("sequence", (long) call);
        if (fields[0].equals("ADD") || fields[0].equals("CANCEL")) {
            result.put("request_id", fields[1]); result.put("order_id", fields[2]);
            result.put("replayed", false); result.put("recorded", true); result.put("status", "RESTING");
            result.put("filled", 0L); result.put("remaining", fields[0].equals("ADD") ? Long.parseLong(fields[5]) : 0L);
            result.put("cancelled", 0L); result.put("expired", 0L); result.put("trades", List.of());
        } else if (fields[0].equals("BOOK")) {
            result.put("depth", Long.parseLong(fields[1])); result.put("bids", List.of()); result.put("asks", List.of());
        }
        return Json.stringify(result);
    }

    private static final class Fake implements Transport {
        final List<String> commands = Collections.synchronizedList(new ArrayList<>());
        final CountDownLatch firstEntered = new CountDownLatch(1);
        final CountDownLatch release;
        private final AtomicInteger calls = new AtomicInteger();
        private volatile boolean alive = true;
        Responder responder = GatewayTests::response;
        Fake(boolean blockFirst) { release = new CountDownLatch(blockFirst ? 1 : 0); }
        void entered() throws InterruptedException { check(firstEntered.await(3, TimeUnit.SECONDS), "native worker reached injected transport"); }
        @Override public Map<String, Object> startup() { return ready(); }
        @Override public boolean isAlive() { return alive; }
        @Override public String request(String line) throws Exception {
            int call = calls.incrementAndGet(); commands.add(line);
            if (call == 1) {
                firstEntered.countDown();
                if (!release.await(5, TimeUnit.SECONDS)) throw new IOException("injected transport latch timed out");
            }
            if (!alive) throw new IOException("injected transport closed");
            return responder.reply(line, call);
        }
        @Override public void close() { alive = false; release.countDown(); }
    }
}
