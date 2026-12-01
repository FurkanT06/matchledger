package matchledger;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

/** A private journal-mode child; stdout is a bounded response channel, stderr remains diagnostic. */
final class NativeProcess implements Transport {
    private static final int MAX_RESPONSE_BYTES = 4 * 1024 * 1024;
    private final Process process;
    private final BufferedInputStream output;
    private final BufferedOutputStream input;
    private final Map<String, Object> startup;
    private final AtomicBoolean closed = new AtomicBoolean();

    NativeProcess(Path engine, Path journal) throws IOException {
        process = new ProcessBuilder(engine.toAbsolutePath().toString(), "--journal", journal.toAbsolutePath().toString())
                .redirectError(ProcessBuilder.Redirect.INHERIT).start();
        output = new BufferedInputStream(process.getInputStream());
        input = new BufferedOutputStream(process.getOutputStream());
        FutureTask<String> readyLine = new FutureTask<>(() -> readLine(8192));
        Thread.ofPlatform().daemon(true).name("matchledger-native-startup").start(readyLine);
        try {
            Map<String, Object> ready = Json.object(readyLine.get(5, TimeUnit.SECONDS));
            Broker.validateStartup(ready);
            startup = Collections.unmodifiableMap(new LinkedHashMap<>(ready));
        } catch (ExecutionException | TimeoutException | InterruptedException | RuntimeException error) {
            if (error instanceof InterruptedException) Thread.currentThread().interrupt();
            close();
            throw new IOException("Native startup failed or did not complete within five seconds.", error);
        } finally {
            readyLine.cancel(true);
        }
    }

    @Override public Map<String, Object> startup() { return startup; }
    @Override public boolean isAlive() { return !closed.get() && process.isAlive(); }

    @Override public String request(String command) throws IOException {
        if (!isAlive()) throw new IOException("Native process is not running.");
        input.write((command + "\n").getBytes(StandardCharsets.US_ASCII));
        input.flush();
        return readLine(MAX_RESPONSE_BYTES);
    }

    private String readLine(int limit) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        while (true) {
            int next = output.read();
            if (next < 0) throw new IOException("Native response channel closed before a complete response.");
            if (next == '\n') return Json.utf8(line.toByteArray());
            if (line.size() == limit) throw new IOException("Native response exceeds the byte limit.");
            line.write(next);
        }
    }

    @Override public void close() {
        if (!closed.compareAndSet(false, true)) return;
        process.destroy();
        try {
            if (!process.waitFor(500, TimeUnit.MILLISECONDS)) {
                process.destroyForcibly();
                process.waitFor(500, TimeUnit.MILLISECONDS);
            }
        } catch (InterruptedException interrupted) {
            process.destroyForcibly(); Thread.currentThread().interrupt();
        }
        try { input.close(); } catch (IOException ignored) { }
        try { output.close(); } catch (IOException ignored) { }
    }
}
