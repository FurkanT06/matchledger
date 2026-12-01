package matchledger;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

/** Serialized native ownership with distinct queued-expiry and already-dispatched outcomes. */
final class Broker implements AutoCloseable {
    enum State { QUEUED, DISPATCHED, EXPIRED, COMPLETED, REJECTED }

    static final class Ticket {
        final Command command;
        final long deadline;
        final AtomicReference<State> state = new AtomicReference<>(State.QUEUED);
        final AtomicBoolean uncertaintyCounted = new AtomicBoolean();
        final CompletableFuture<Reply> result = new CompletableFuture<>();
        Ticket(Command command, long deadline) { this.command = command; this.deadline = deadline; }
    }

    private static final Set<String> CODES = Set.of("OK", "ORDER_ID_USED", "UNKNOWN_ORDER", "ORDER_NOT_ACTIVE",
            "ACTIVE_LIMIT", "REQUEST_CONFLICT", "COMMAND_LIMIT", "INVALID_COMMAND");
    private final Transport transport;
    private final ArrayBlockingQueue<Ticket> queue;
    private final int capacity;
    private final Object lifecycle = new Object();
    private final Thread worker;
    private volatile boolean available = true;
    private volatile Ticket running;
    private final AtomicLong lastSequence;
    private final AtomicLong accepted = new AtomicLong();
    private final AtomicLong completed = new AtomicLong();
    private final AtomicLong rejected = new AtomicLong();
    private final AtomicLong expired = new AtomicLong();
    private final AtomicLong unknown = new AtomicLong();
    private final AtomicLong unavailableRequests = new AtomicLong();
    private final AtomicLong nativeFailures = new AtomicLong();
    private final AtomicLong readTimeouts = new AtomicLong();

    Broker(Transport transport, int capacity) {
        if (capacity < 1 || capacity > 4096) throw new IllegalArgumentException("queue capacity must be 1..4096");
        validateStartup(transport.startup());
        this.transport = transport; this.capacity = capacity; this.queue = new ArrayBlockingQueue<>(capacity);
        lastSequence = new AtomicLong((Long) transport.startup().get("sequence"));
        worker = Thread.ofPlatform().daemon(true).name("matchledger-native-owner").unstarted(this::work);
        worker.start();
    }

    static void validateStartup(Map<String, Object> ready) {
        if (!Boolean.TRUE.equals(ready.get("ready")) || !Long.valueOf(1).equals(ready.get("protocol"))
                || !Boolean.TRUE.equals(ready.get("durable")))
            throw new IllegalArgumentException("Native child must be ready, protocol 1, and durable.");
        for (String field : List.of("sequence", "recovered_records", "truncated_tail_bytes"))
            if (!(ready.get(field) instanceof Long number) || number < 0)
                throw new IllegalArgumentException("Invalid native startup " + field + ".");
    }

    Ticket submit(Command command, long deadline) {
        Ticket ticket = new Ticket(command, deadline);
        synchronized (lifecycle) {
            if (!available || !transport.isAlive()) {
                ticket.state.set(State.REJECTED); unavailableRequests.incrementAndGet();
                ticket.result.complete(unavailable(ticket, false));
            } else if (deadlinePassed(deadline)) {
                expire(ticket);
            } else if (!queue.offer(ticket)) {
                ticket.state.set(State.REJECTED); rejected.incrementAndGet();
                ticket.result.complete(Reply.error(429, "OVERLOADED", "Native queue is full; retry later.", "not_submitted", command));
            } else accepted.incrementAndGet();
        }
        return ticket;
    }

    Reply await(Ticket ticket) {
        while (true) {
            if (ticket.result.isDone()) return ticket.result.join();
            long remaining = ticket.deadline - System.nanoTime();
            if (remaining <= 0) return timeout(ticket);
            try { return ticket.result.get(remaining, TimeUnit.NANOSECONDS); }
            catch (TimeoutException timedOut) { return timeout(ticket); }
            catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt(); return timeout(ticket);
            } catch (ExecutionException impossible) {
                throw new IllegalStateException("Broker results must complete normally.", impossible);
            }
        }
    }

    private Reply timeout(Ticket ticket) {
        while (true) {
            State state = ticket.state.get();
            if (state == State.QUEUED) {
                if (expire(ticket)) { queue.remove(ticket); return ticket.result.join(); }
            } else if (state == State.DISPATCHED) {
                // The worker retains the ticket and must consume its eventual native response.
                if (ticket.command.mutation()) {
                    countUnknown(ticket);
                    return Reply.error(504, "OUTCOME_UNKNOWN", "Deadline elapsed after native dispatch. Retry only the same request identity.", "unknown", ticket.command);
                }
                if (ticket.uncertaintyCounted.compareAndSet(false, true)) readTimeouts.incrementAndGet();
                return Reply.error(504, "READ_TIMEOUT", "Deadline elapsed while waiting for the native read.", "read_not_completed", ticket.command);
            } else return ticket.result.join();
        }
    }

    private boolean expire(Ticket ticket) {
        if (!ticket.state.compareAndSet(State.QUEUED, State.EXPIRED)) return false;
        expired.incrementAndGet();
        ticket.result.complete(Reply.error(504, "EXPIRED_BEFORE_DISPATCH", "Deadline elapsed before native dispatch.", "not_submitted", ticket.command));
        return true;
    }

    private static boolean deadlinePassed(long deadline) { return System.nanoTime() - deadline >= 0; }

    private void work() {
        try {
            while (available) {
                if (!transport.isAlive()) { fail(); break; }
                Ticket ticket = queue.poll(50, TimeUnit.MILLISECONDS);
                if (ticket == null) continue;
                boolean dispatch = false;
                synchronized (lifecycle) {
                    if (!available) rejectUnavailable(ticket);
                    else if (deadlinePassed(ticket.deadline)) expire(ticket);
                    else if (ticket.state.compareAndSet(State.QUEUED, State.DISPATCHED)) {
                        running = ticket; dispatch = true;
                    }
                }
                if (!dispatch) continue;
                try {
                    Map<String, Object> response = Json.object(transport.request(ticket.command.line()));
                    validateResponse(ticket.command, response);
                    synchronized (lifecycle) {
                        if (ticket.state.compareAndSet(State.DISPATCHED, State.COMPLETED)) {
                            lastSequence.accumulateAndGet((Long) response.get("sequence"), Math::max);
                            completed.incrementAndGet(); ticket.result.complete(Reply.nativeResponse(response));
                        }
                        if (running == ticket) running = null;
                    }
                } catch (Exception error) {
                    if (available) {
                        System.err.println("matchledger: native transport failed (" + error.getClass().getSimpleName() + ").");
                        nativeFailures.incrementAndGet(); fail();
                    }
                }
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            if (available) fail();
        }
    }

    private static void validateResponse(Command command, Map<String, Object> response) {
        if (!(response.get("ok") instanceof Boolean ok) || !(response.get("sequence") instanceof Long sequence)
                || sequence < 0 || !(response.get("code") instanceof String code) || !CODES.contains(code)
                || ok != code.equals("OK")) throw new IllegalArgumentException("Invalid native result envelope.");
        if (command.mutation()) {
            if (!command.requestId().equals(response.get("request_id")) || !command.orderId().equals(response.get("order_id"))
                    || !(response.get("recorded") instanceof Boolean) || !(response.get("replayed") instanceof Boolean)
                    || !(response.get("status") instanceof String) || !(response.get("trades") instanceof List<?>))
                throw new IllegalArgumentException("Native mutation correlation or shape mismatch.");
            for (String field : List.of("filled", "remaining", "cancelled", "expired"))
                if (!(response.get(field) instanceof Long number) || number < 0)
                    throw new IllegalArgumentException("Invalid native quantity.");
        }
    }

    boolean available() {
        if (available && !transport.isAlive()) fail();
        return available;
    }

    void noteAdmissionRejection() { rejected.incrementAndGet(); }

    Map<String, Object> metrics() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("accepted", accepted.get()); result.put("completed", completed.get());
        result.put("rejected", rejected.get()); result.put("expired_before_dispatch", expired.get());
        result.put("unknown_after_dispatch", unknown.get()); result.put("read_timeouts_after_dispatch", readTimeouts.get());
        result.put("unavailable_requests", unavailableRequests.get()); result.put("native_failures", nativeFailures.get());
        result.put("queue_size", queue.size()); result.put("queue_capacity", capacity);
        result.put("native_running", running != null); result.put("sequence", lastSequence.get());
        return result;
    }

    Map<String, Object> startup() { return transport.startup(); }

    private void countUnknown(Ticket ticket) {
        if (ticket.command.mutation() && ticket.uncertaintyCounted.compareAndSet(false, true)) unknown.incrementAndGet();
    }
    private Reply unavailable(Ticket ticket, boolean dispatched) {
        String outcome = dispatched && ticket.command.mutation() ? "unknown"
                : dispatched ? "read_not_completed" : "not_submitted";
        if (dispatched) countUnknown(ticket);
        return Reply.error(503, "ENGINE_UNAVAILABLE", "Native engine is unavailable; restart the gateway after checking its journal.", outcome, ticket.command);
    }
    private void rejectUnavailable(Ticket ticket) {
        if (ticket.state.compareAndSet(State.QUEUED, State.REJECTED)) {
            unavailableRequests.incrementAndGet(); ticket.result.complete(unavailable(ticket, false));
        }
    }
    private void fail() {
        List<Ticket> pending = new ArrayList<>();
        synchronized (lifecycle) {
            if (!available) return;
            available = false; queue.drainTo(pending);
            Ticket active = running;
            if (active != null && active.state.compareAndSet(State.DISPATCHED, State.COMPLETED)) {
                unavailableRequests.incrementAndGet(); active.result.complete(unavailable(active, true));
            }
            running = null;
            for (Ticket ticket : pending) rejectUnavailable(ticket);
        }
        transport.close(); worker.interrupt();
    }

    @Override public void close() {
        fail();
        if (Thread.currentThread() != worker) {
            try { worker.join(2000); }
            catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
        }
    }
}
