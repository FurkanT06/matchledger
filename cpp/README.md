# Native matching engine

The C++ component has one writer and one synthetic instrument. It owns matching,
request receipts, quantity accounting, and the durable command journal. The Java
gateway serializes access to this process; the core itself does not create threads.

## Data structures and ownership

The bid and ask sides are ordered maps of price levels. Each level owns a
`std::list<Order>` in arrival order and its aggregate remaining quantity. A hash
table maps active order IDs to a side, price, and stable list iterator. Accepted
order IDs remain in a separate set after filling, cancellation, or expiry.

The maps and lists own their objects. Cached iterators point into those owned
lists; removing a maker removes its hash entry before erasing the list node.
`Engine` is deliberately not copyable or movable, so copying cannot leave handles
pointing into another engine. `Journal` owns its file descriptor and advisory
exclusive lock with a destructor that closes the descriptor.

With `L` price levels, `A` active orders, and `F` maker fills:

| Operation | Actual work |
|---|---|
| Add a resting order | `O(log L)` level lookup plus expected constant hash insertion |
| Match a taker | `O(F)` maker traversal plus any resting level insertion; response construction also scales with fills |
| Cancel | Expected constant ID lookup, `O(log L)` level lookup, constant list erasure |
| Read a book of depth `D` | `O(min(D, L))` per side; quantities are cached at each level |
| Lookup an active order | Expected constant hash lookup plus fixed size serialization |
| Exact request retry | Expected constant receipt lookup plus copying/serializing the original response and its trades |
| Read full state / check invariants | `O(A + L)` |

Hash table operations have worst cases beyond their expected bounds. This is a
bounded local educational service, without adversarial latency guarantees.

`check_invariants()` verifies price/time ordering, uncrossed resting prices,
positive remaining quantities, stable handle/index agreement, level aggregates,
capacity bounds, sequence/receipt agreement, and:

```
submitted_quantity = 2 * matched_quantity
                   + cancelled_quantity + expired_quantity + open_quantity
```

Accepted ADD quantities count on both sides of a trade, hence the factor of two.
Business rejections do not change this accounting but do consume a recorded
request sequence. At the active cap, GTC rejects before matching; IOC may still
match because it cannot rest. These choices are explicit in the public contract.

## Journal format and commit boundary

The exact ASCII header is `MATCHLEDGER\t1\n`. Each following frame is:

```
sequence<TAB>payload_length<TAB>crc32hex<TAB>canonical_command<LF>
```

Sequence and length use canonical positive decimal digits. Length counts command
bytes, excluding the final LF. The command itself contains TABs. `crc32hex` has
eight lowercase hexadecimal digits. IEEE CRC-32 covers precisely
`decimal_sequence + '\t' + canonical_command`; it excludes the length field and
final LF. The check value for `123456789` is `cbf43926`. CRC detects accidental
damage and does not authenticate a file.

For each new recordable mutation the process:

1. Builds and completely writes the frame, retrying interrupted writes.
2. Calls `fsync` on the journal descriptor.
3. Applies the command to the in-memory engine and stores its original receipt.
4. Constructs and writes the response.

A write, sync, allocation, invariant, or response failure stops the process.
After an append error the journal object is also poisoned against later appends.
The command may already be durable even if no response arrived. Restart and retry
the same request ID to resolve that uncertainty; a changed command with that ID
is a conflict.

On startup, recovery validates the header, bounded frame lengths, exact checksum
encoding, checksum, consecutive sequence, syntax, and new recordable request
identity. Replaying commands rebuilds both state and original outcomes. Only an
unterminated final frame within the byte bound is repairable: recovery truncates
it to the previous valid boundary and syncs that truncation. A complete corrupt
frame, bad header, duplicate receipt, sequence gap, or oversized frame fails
startup without skipping the damage. The ready line is emitted only after this
work succeeds. An existing empty file also fails as an incomplete header because
it cannot be distinguished from a truncated established journal. Only exclusive
creation of a new file authorizes writing an initial header. If initial creation
was interrupted before the header was complete, preserve that file for inspection
and choose a new journal path to start an empty engine.

The journal must be a regular file, and its parent directory must already exist.
The process takes a nonblocking exclusive advisory `flock` for its lifetime.
New files use mode `0600`; the journal path itself cannot be a symlink on systems
with `O_NOFOLLOW`. The parent directory is synced on initialization and reopening.
If the platform reports that directory sync is unsupported, ready metadata says
`directory_sync_supported:false`. File-content sync still occurs for every frame.

The durability scope is a cooperating single writer on a local POSIX filesystem.
An advisory lock does not stop software that deliberately ignores it. Directory
creation is the caller's responsibility. There are no snapshots, compaction,
replication, cross-host guarantees, or proof against arbitrary power loss or
storage-controller failures. The 100,000 recorded-request cap bounds receipts and
recovery work. Reads and exact retries remain available at that cap.

## Tests and benchmark

`cpp/tests/test_main.cpp` uses explicit checks, so release builds do not disable
them. It includes hand-calculated matching/cancellation/retry cases, capacity and
integer boundaries, 5,000 deterministic generated operations with invariants,
standard CRC vectors, journal restart, incomplete-tail repair, corruption refusal,
sequence and syntax guards, and lock/file-type checks. The repository's Python
tests exercise the native process boundary and an independently represented
reference engine.

Compile the separate crash-test binary with `-DMATCHLEDGER_TESTING`. Only that
build reads `MATCHLEDGER_FAULT_POINT` and `MATCHLEDGER_FAULT_REQUEST`. A selected
new mutation exits with status 86 at `before_append`, `after_sync`, or
`before_response`. The optional `sync_error` point throws after writing but before
syncing. Production builds cannot activate these hooks through the environment.

`matchledger-native-bench COMMAND_FILE TRIALS` accepts 1–9 measured trials and
up to 100,000 bounded LF-terminated command lines. Malformed bounded commands are
allowed so rejection work can be measured in the same mixed corpus. One warmup
and every measured trial use a fresh engine. Each trial checks its final state,
response byte count, and response checksum against the warmup. The Python harness
independently checks the corpus before recording measurements.

The measured interval includes parsing, matching/idempotency, result JSON, and
consumption of each result through an FNV-1a checksum. It excludes input-file
reads, engine construction/destruction, final-state serialization, invariant
checks, stdout, pipes, and all journal/fsync work. Output exposes raw trial
durations and these inclusion/exclusion labels. These values describe in-memory
processing of the supplied synthetic workload, not durable HTTP latency.
