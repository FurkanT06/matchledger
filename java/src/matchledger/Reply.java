package matchledger;

import java.util.LinkedHashMap;
import java.util.Map;

record Reply(int status, Map<String, Object> body) {
    static Reply error(int status, String code, String message, String outcome, Command command) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("ok", false); body.put("code", code); body.put("message", message);
        if (outcome != null) body.put("outcome", outcome);
        if (command != null && command.requestId() != null) body.put("request_id", command.requestId());
        if ("unknown".equals(outcome) && command != null && command.mutation()) body.put("retry_same_request", true);
        return new Reply(status, body);
    }

    static Reply nativeResponse(Map<String, Object> body) {
        int status = switch ((String) body.get("code")) {
            case "UNKNOWN_ORDER", "ORDER_NOT_ACTIVE" -> 404;
            case "ORDER_ID_USED", "REQUEST_CONFLICT", "ACTIVE_LIMIT", "COMMAND_LIMIT" -> 409;
            case "INVALID_COMMAND" -> 400;
            default -> 200;
        };
        return new Reply(status, body);
    }
}
