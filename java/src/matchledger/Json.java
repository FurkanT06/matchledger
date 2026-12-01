package matchledger;

import java.math.BigDecimal;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Small bounded JSON codec. No duplicate keys, malformed Unicode, or silent numeric overflow. */
public final class Json {
    private Json() { }

    public static final class Invalid extends IllegalArgumentException {
        private static final long serialVersionUID = 1L;
        Invalid(String message) { super(message); }
    }

    public static String utf8(byte[] bytes) {
        try {
            return StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(bytes)).toString();
        } catch (CharacterCodingException error) {
            throw new Invalid("Input is not valid UTF-8.");
        }
    }

    public static Object parse(String text) { return new Parser(text).parse(); }

    public static Map<String, Object> object(String text) {
        Object value = parse(text);
        if (!(value instanceof Map<?, ?> map)) throw new Invalid("Expected a JSON object.");
        Map<String, Object> result = new LinkedHashMap<>();
        for (Map.Entry<?, ?> entry : map.entrySet()) result.put((String) entry.getKey(), entry.getValue());
        return result;
    }

    public static String stringify(Object value) {
        StringBuilder result = new StringBuilder();
        write(value, result, 0);
        return result.toString();
    }

    private static void write(Object value, StringBuilder out, int depth) {
        if (depth > 32) throw new Invalid("JSON nesting exceeds 32 levels.");
        if (depth >= 32 && (value instanceof Map<?, ?> || value instanceof Iterable<?>))
            throw new Invalid("JSON nesting exceeds 32 levels.");
        if (value == null) out.append("null");
        else if (value instanceof String text) quote(text, out);
        else if (value instanceof Boolean || value instanceof Long || value instanceof Integer
                || value instanceof Short || value instanceof Byte || value instanceof BigDecimal) out.append(value);
        else if (value instanceof Map<?, ?> map) {
            out.append('{'); boolean first = true;
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                if (!(entry.getKey() instanceof String key)) throw new Invalid("Object keys must be strings.");
                if (!first) out.append(','); first = false;
                quote(key, out); out.append(':'); write(entry.getValue(), out, depth + 1);
            }
            out.append('}');
        } else if (value instanceof Iterable<?> items) {
            out.append('['); boolean first = true;
            for (Object item : items) {
                if (!first) out.append(','); first = false;
                write(item, out, depth + 1);
            }
            out.append(']');
        } else throw new Invalid("Unsupported JSON value type.");
    }

    private static void quote(String text, StringBuilder out) {
        out.append('"');
        for (int index = 0; index < text.length(); index++) {
            char c = text.charAt(index);
            switch (c) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\b' -> out.append("\\b");
                case '\f' -> out.append("\\f");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (c < 0x20) {
                        out.append("\\u");
                        String hex = Integer.toHexString(c);
                        out.append("0".repeat(4 - hex.length())).append(hex);
                    } else if (Character.isHighSurrogate(c)) {
                        if (index + 1 >= text.length() || !Character.isLowSurrogate(text.charAt(index + 1)))
                            throw new Invalid("Unpaired Unicode surrogate.");
                        out.append(c).append(text.charAt(++index));
                    } else if (Character.isLowSurrogate(c)) throw new Invalid("Unpaired Unicode surrogate.");
                    else out.append(c);
                }
            }
        }
        out.append('"');
    }

    private static final class Parser {
        private final String text;
        private int position;
        Parser(String text) { this.text = text; }

        Object parse() {
            whitespace(); Object result = value(0); whitespace();
            if (position != text.length()) fail("Trailing content");
            return result;
        }

        private Object value(int depth) {
            if (depth > 32) fail("JSON nesting exceeds 32 levels");
            whitespace();
            if (position == text.length()) return fail("Unexpected end of JSON");
            return switch (text.charAt(position)) {
                case '{' -> object(depth + 1);
                case '[' -> array(depth + 1);
                case '"' -> string();
                case 't' -> literal("true", Boolean.TRUE);
                case 'f' -> literal("false", Boolean.FALSE);
                case 'n' -> literal("null", null);
                default -> number();
            };
        }

        private Map<String, Object> object(int depth) {
            if (depth > 32) fail("JSON nesting exceeds 32 levels");
            position++; whitespace(); Map<String, Object> result = new LinkedHashMap<>();
            if (take('}')) return result;
            while (true) {
                if (position == text.length() || text.charAt(position) != '"') return fail("Expected an object key");
                String key = string();
                if (result.containsKey(key)) fail("Duplicate object key");
                whitespace(); require(':');
                result.put(key, value(depth)); whitespace();
                if (take('}')) return result;
                require(','); whitespace();
            }
        }

        private List<Object> array(int depth) {
            if (depth > 32) fail("JSON nesting exceeds 32 levels");
            position++; whitespace(); List<Object> result = new ArrayList<>();
            if (take(']')) return result;
            while (true) {
                result.add(value(depth)); whitespace();
                if (take(']')) return result;
                require(','); whitespace();
            }
        }

        private String string() {
            require('"'); StringBuilder result = new StringBuilder();
            while (position < text.length()) {
                char c = text.charAt(position++);
                if (c == '"') return result.toString();
                if (c < 0x20) fail("Unescaped control character");
                if (c == '\\') {
                    if (position == text.length()) fail("Incomplete string escape");
                    char escaped = text.charAt(position++);
                    switch (escaped) {
                        case '"', '\\', '/' -> result.append(escaped);
                        case 'b' -> result.append('\b');
                        case 'f' -> result.append('\f');
                        case 'n' -> result.append('\n');
                        case 'r' -> result.append('\r');
                        case 't' -> result.append('\t');
                        case 'u' -> {
                            char first = hexCharacter();
                            if (Character.isHighSurrogate(first)) {
                                require('\\'); require('u'); char second = hexCharacter();
                                if (!Character.isLowSurrogate(second)) fail("Unpaired Unicode surrogate");
                                result.append(first).append(second);
                            } else if (Character.isLowSurrogate(first)) fail("Unpaired Unicode surrogate");
                            else result.append(first);
                        }
                        default -> fail("Invalid string escape");
                    }
                } else if (Character.isHighSurrogate(c)) {
                    if (position == text.length() || !Character.isLowSurrogate(text.charAt(position)))
                        fail("Unpaired Unicode surrogate");
                    result.append(c).append(text.charAt(position++));
                } else if (Character.isLowSurrogate(c)) fail("Unpaired Unicode surrogate");
                else result.append(c);
            }
            return fail("Unterminated string");
        }

        private char hexCharacter() {
            if (position + 4 > text.length()) return fail("Incomplete Unicode escape");
            int result = 0;
            for (int index = 0; index < 4; index++) {
                char c = text.charAt(position++);
                int digit = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10
                        : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
                if (digit < 0) fail("Invalid Unicode escape");
                result = result * 16 + digit;
            }
            return (char) result;
        }

        private Object number() {
            int start = position; take('-');
            if (take('0')) {
                if (digit()) fail("Leading zero in number");
            } else {
                if (!digit() || text.charAt(position) == '0') return fail("Expected a JSON value");
                while (digit()) position++;
            }
            boolean integral = true;
            if (take('.')) {
                integral = false;
                if (!digit()) fail("Missing fractional digits");
                while (digit()) position++;
            }
            if (take('e') || take('E')) {
                integral = false;
                if (!take('+')) take('-');
                if (!digit()) fail("Missing exponent digits");
                while (digit()) position++;
            }
            String token = text.substring(start, position);
            try {
                if (integral) return Long.valueOf(token);
                return new BigDecimal(token);
            } catch (NumberFormatException error) { return fail("Number is outside supported range"); }
        }

        private Object literal(String expected, Object value) {
            if (!text.startsWith(expected, position)) return fail("Invalid literal");
            position += expected.length(); return value;
        }
        private boolean digit() { return position < text.length() && text.charAt(position) >= '0' && text.charAt(position) <= '9'; }
        private boolean take(char c) { if (position < text.length() && text.charAt(position) == c) { position++; return true; } return false; }
        private void require(char c) { if (!take(c)) fail("Expected '" + c + "'"); }
        private void whitespace() {
            while (position < text.length()) {
                char c = text.charAt(position);
                if (c != ' ' && c != '\t' && c != '\n' && c != '\r') break;
                position++;
            }
        }
        private <T> T fail(String message) { throw new Invalid(message + " at character " + position + "."); }
    }
}
