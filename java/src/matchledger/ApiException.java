package matchledger;

/** An expected HTTP input failure, never a native engine outcome. */
final class ApiException extends RuntimeException {
    private static final long serialVersionUID = 1L;
    final int status;
    final String code;
    ApiException(int status, String code, String message) {
        super(message); this.status = status; this.code = code;
    }
}
