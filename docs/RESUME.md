# MatchLedger résumé entry

## Current descriptive entry

The repository was created with AI assistance. The current record does not establish that you personally implemented, independently validated or mastered it. This wording describes the artifact and keeps that attribution visible:

**MatchLedger — AI-assisted systems portfolio project**  
**C++20 · Java 21 · Python · HTTP · POSIX file I/O** | [Project source](../)

- Local matching service with price/time FIFO execution, a Java HTTP gateway, durable command replay and idempotent request receipts.
- Independent Python reference model and automated comparisons across 12,000 generated commands, with process-crash/restart tests and separate native, pipe and durable HTTP benchmark tools.

These two bullets fit a short projects entry. Replace the source link with the actual published project URL in the final résumé. Add a date range only for work you personally performed. The entry makes no claim that you authored the implementation independently or have already mastered each listed technology.

## Stronger wording after personal contribution

Use the following **only after** you personally review the relevant code, implement and test a substantive extension, and can explain the matching rules, data structures, deadline race and recovery behavior. Replace the bracketed text with your actual contribution before using it:

**MatchLedger — AI-assisted backend systems project**  
**C++20 · Java 21 · Python · HTTP · POSIX file I/O** | [Project source](../)

- Implemented **[your specific, verified extension]** in an AI-assisted C++/Java matching service; reviewed price/time ordering, request idempotency and journal recovery semantics.
- Validated **[the behavior you personally tested]** with an independent Python model, generated command histories and crash/restart checks; documented observed results and remaining limitations.

“Implemented,” “reviewed” and “validated” should each correspond to work you can show in a commit, review note or reproducible run. Keep the AI-assisted attribution. Use the current test count only if your own run exercised that suite successfully; report remote CI only from an actual completed workflow.

## Evidence behind the entry

| Claim | Source to show |
| --- | --- |
| Price/time matching and C++ data structures | [Engine](../cpp/src/engine.cpp), [ownership/complexity](../cpp/README.md) |
| Java admission, deadlines and one native owner | [Broker](../java/src/matchledger/Broker.java), [Java architecture](../java/README.md) |
| Durable replay and stable request receipts | [Journal](../cpp/src/journal.cpp), [real process recovery tests](../python/tests/test_native_recovery.py) |
| 12,000 generated commands per suite run | [12 seeds × 1,000 commands](../python/tests/test_differential.py) |
| Independent expected outcomes | [List/scanning reference](../python/matchledger_tools/oracle.py), [hand-calculated tests](../python/tests/test_oracle.py) |
| Real HTTP and separated measurement scopes | [HTTP integration](../python/tests/test_http_integration.py), [native/protocol benchmark](../python/matchledger_tools/benchmark.py), [durable HTTP benchmark](../python/matchledger_tools/http_benchmark.py) |

Prepare with the [interview guide](INTERVIEW_GUIDE.md). A source repository supplies inspectable evidence; your ability to explain decisions and make a correct change supplies the personal evidence an interview can examine. No deployment, user adoption, performance improvement or hiring outcome is claimed here.
