package matchledger;

import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/** Validated immutable boundary value. Its line contains only canonical ASCII protocol tokens. */
record Command(String line, String requestId, String orderId, boolean mutation) {
    private static final Pattern ID = Pattern.compile("[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}");

    static Command add(Map<String, Object> body) {
        keys(body, Set.of("request_id", "order_id", "side", "price", "quantity", "time_in_force"));
        String request = id(body.get("request_id"), "request_id");
        String order = id(body.get("order_id"), "order_id");
        String side = choice(body.get("side"), "side", Set.of("BUY", "SELL"));
        String tif = choice(body.get("time_in_force"), "time_in_force", Set.of("GTC", "IOC"));
        long price = integer(body.get("price"), "price", 1, 1_000_000_000L);
        long quantity = integer(body.get("quantity"), "quantity", 1, 1_000_000);
        return new Command(String.join("\t", "ADD", request, order, side, Long.toString(price),
                Long.toString(quantity), tif), request, order, true);
    }

    static Command cancel(Map<String, Object> body) {
        keys(body, Set.of("request_id", "order_id"));
        String request = id(body.get("request_id"), "request_id");
        String order = id(body.get("order_id"), "order_id");
        return new Command("CANCEL\t" + request + "\t" + order, request, order, true);
    }

    static Command book(int depth) {
        if (depth < 1 || depth > 100) throw invalid("depth must be between 1 and 100.");
        return new Command("BOOK\t" + depth, null, null, false);
    }
    static Command order(String id) { return new Command("ORDER\t" + id(id, "order_id"), null, id, false); }
    static Command stats() { return new Command("STATS", null, null, false); }

    static String id(Object value, String field) {
        if (!(value instanceof String text) || !ID.matcher(text).matches())
            throw invalid(field + " must be a 1–64 character ASCII identifier.");
        return text;
    }
    private static long integer(Object value, String field, long low, long high) {
        if (!(value instanceof Long number) || number < low || number > high)
            throw invalid(field + " must be an integer from " + low + " through " + high + ".");
        return number;
    }
    private static String choice(Object value, String field, Set<String> options) {
        if (!(value instanceof String text) || !options.contains(text))
            throw invalid("Invalid " + field + ".");
        return text;
    }
    private static void keys(Map<String, Object> body, Set<String> expected) {
        if (!body.keySet().equals(expected)) throw invalid("JSON fields must match the endpoint schema exactly.");
    }
    static ApiException invalid(String message) { return new ApiException(400, "INVALID_REQUEST", message); }
}
