package matchledger;

import java.util.Map;

/** Exactly one broker worker calls request. close may run concurrently to terminate blocking I/O. */
interface Transport extends AutoCloseable {
    Map<String, Object> startup();
    String request(String command) throws Exception;
    boolean isAlive();
    @Override void close();
}
