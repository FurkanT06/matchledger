#include "matchledger/engine.hpp"
#include "matchledger/journal.hpp"

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {
using matchledger::Engine;
using matchledger::Journal;

std::size_t checks = 0;

void check(bool condition, const std::string& detail) {
    ++checks;
    if (!condition) throw std::runtime_error(detail);
}

void contains(std::string_view text, std::string_view fragment) {
    check(text.find(fragment) != std::string_view::npos,
          "missing fragment " + std::string(fragment) + " in " + std::string(text));
}

template<class Function>
void must_throw(Function&& function, const std::string& detail) {
    bool threw = false;
    try { function(); } catch (const std::exception&) { threw = true; }
    check(threw, detail);
}

std::string command(std::string_view request, std::string_view order, std::string_view side,
                    std::uint64_t price, std::uint64_t quantity, std::string_view tif = "GTC") {
    return "ADD\t" + std::string(request) + '\t' + std::string(order) + '\t' + std::string(side) + '\t' +
           std::to_string(price) + '\t' + std::to_string(quantity) + '\t' + std::string(tif);
}

std::string apply_checked(Engine& engine, const std::string& line) {
    const auto response = engine.handle(line);
    engine.check_invariants();
    return response;
}

std::string durable_apply(Engine& engine, Journal& journal, const std::string& line) {
    const auto parsed = matchledger::parse_command(line);
    check(parsed.has_value(), "test supplied invalid command");
    if (engine.will_record(*parsed)) journal.append(*parsed, engine.sequence() + 1);
    const auto response = engine.execute(*parsed);
    engine.check_invariants();
    return response;
}

class TempDirectory {
public:
    TempDirectory() {
        char pattern[] = "/tmp/matchledger-cpp-XXXXXX";
        const auto result = ::mkdtemp(pattern);
        if (result == nullptr) throw std::runtime_error("mkdtemp failed");
        path = result;
    }
    ~TempDirectory() {
        std::error_code ignored;
        std::filesystem::remove_all(path, ignored);
    }
    TempDirectory(const TempDirectory&) = delete;
    TempDirectory& operator=(const TempDirectory&) = delete;
    std::filesystem::path path;
};

std::string read_file(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read test journal");
    return {std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()};
}

void write_file(const std::filesystem::path& path, std::string_view bytes, bool append = false) {
    std::ofstream output(path, std::ios::binary | (append ? std::ios::app : std::ios::trunc));
    output.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    output.close();
    check(static_cast<bool>(output), "cannot write test journal");
}

std::string frame(std::uint64_t sequence, const std::string& payload) {
    const auto seq = std::to_string(sequence);
    std::ostringstream checksum;
    checksum << std::hex << std::setfill('0') << std::setw(8) << matchledger::crc32(seq + '\t' + payload);
    return seq + '\t' + std::to_string(payload.size()) + '\t' + checksum.str() + '\t' + payload + '\n';
}

void parser_contract() {
    check(matchledger::valid_id("A_2.b:c-9"), "valid ID rejected");
    check(matchledger::valid_id(std::string(64, 'x')), "64-character ID rejected");
    for (const std::string id : {"", "_bad", "-bad", "has space", "quote\"", "slash/", "é"})
        check(!matchledger::valid_id(id), "invalid ID accepted");
    check(!matchledger::valid_id(std::string(65, 'x')), "65-character ID accepted");
    check(matchledger::parse_command(command("r", "o", "BUY", 1, 1)).has_value(), "minimum values rejected");
    check(matchledger::parse_command(command("r", "o", "SELL", 1'000'000'000, 1'000'000, "IOC")).has_value(), "maximum values rejected");
    const std::vector<std::string> invalid = {
        "", "PING\t", "PING\r", " PING", "ping", "STATE\tignored", "ORDER\t_bad", "BOOK\t0",
        "BOOK\t01", "BOOK\t101", "BOOK\t+1", "BOOK\t-1", "BOOK\t1.0", "BOOK\t18446744073709551616",
        "ADD\tr\to\tBUY\t01\t1\tGTC", "ADD\tr\to\tBUY\t1\t0\tGTC", "ADD\tr\to\tBUY\t1\t1\tGTC\textra",
        command("r", "o", "buy", 1, 1), command("r", "o", "BUY", 1'000'000'001, 1),
        command("r", "o", "BUY", 1, 1'000'001), command("r", "o", "BUY", 1, 1, "FOK"),
        std::string(1025, 'x'), std::string("PING\0", 5)
    };
    Engine engine;
    for (const auto& line : invalid) {
        check(!matchledger::parse_command(line), "invalid command parsed");
        check(apply_checked(engine, line) == "{\"ok\":false,\"code\":\"INVALID_COMMAND\",\"sequence\":0}", "invalid command mutated sequence");
    }
    must_throw([] { Engine bad(0); }, "zero active cap accepted");
    must_throw([] { Engine bad(1, 100001); }, "excessive request cap accepted");
}

void price_time_priority_buy() {
    Engine engine;
    apply_checked(engine, command("r1", "expensive", "SELL", 102, 4));
    apply_checked(engine, command("r2", "first", "SELL", 100, 5));
    apply_checked(engine, command("r3", "second", "SELL", 100, 7));
    const auto result = apply_checked(engine, command("r4", "taker", "BUY", 105, 9));
    contains(result, "\"status\":\"FILLED\",\"filled\":9");
    contains(result, "\"trades\":[{\"maker_id\":\"first\",\"taker_id\":\"taker\",\"price\":100,\"quantity\":5},{\"maker_id\":\"second\",\"taker_id\":\"taker\",\"price\":100,\"quantity\":4}]");
    const auto orders = engine.orders();
    check(orders.size() == 2 && orders[0].order_id == "second" && orders[0].remaining == 3 && orders[1].order_id == "expensive", "wrong residual ask order");
    check(engine.stats().matched_quantity == 9 && engine.stats().submitted_quantity == 25 && engine.stats().open_quantity == 7, "wrong buy-side accounting");
}

void price_time_priority_sell() {
    Engine engine;
    apply_checked(engine, command("r1", "low", "BUY", 100, 3));
    apply_checked(engine, command("r2", "first", "BUY", 102, 4));
    apply_checked(engine, command("r3", "second", "BUY", 102, 5));
    const auto result = apply_checked(engine, command("r4", "taker", "SELL", 99, 10));
    contains(result, "\"trades\":[{\"maker_id\":\"first\",\"taker_id\":\"taker\",\"price\":102,\"quantity\":4},{\"maker_id\":\"second\",\"taker_id\":\"taker\",\"price\":102,\"quantity\":5},{\"maker_id\":\"low\",\"taker_id\":\"taker\",\"price\":100,\"quantity\":1}]");
    const auto orders = engine.orders();
    check(orders.size() == 1 && orders[0].order_id == "low" && orders[0].remaining == 2, "wrong residual bid");
}

void partial_fill_becomes_maker() {
    Engine engine;
    apply_checked(engine, command("r1", "ask", "SELL", 100, 2));
    const auto first = apply_checked(engine, command("r2", "bid", "BUY", 101, 5));
    contains(first, "\"status\":\"PARTIALLY_FILLED\",\"filled\":2,\"remaining\":3");
    const auto second = apply_checked(engine, command("r3", "seller", "SELL", 100, 1));
    contains(second, "\"maker_id\":\"bid\",\"taker_id\":\"seller\",\"price\":101,\"quantity\":1");
    const auto orders = engine.orders();
    check(orders.size() == 1 && orders[0].arrival_sequence == 2 && orders[0].remaining == 2, "resting partial lost its arrival priority");
}

void immediate_or_cancel() {
    Engine engine;
    contains(apply_checked(engine, command("r1", "empty", "BUY", 100, 5, "IOC")), "\"status\":\"EXPIRED\",\"filled\":0,\"remaining\":0,\"cancelled\":0,\"expired\":5");
    apply_checked(engine, command("r2", "ask", "SELL", 105, 7));
    const auto result = apply_checked(engine, command("r3", "taker", "BUY", 110, 10, "IOC"));
    contains(result, "\"status\":\"PARTIALLY_FILLED_EXPIRED\",\"filled\":7,\"remaining\":0,\"cancelled\":0,\"expired\":3");
    check(engine.orders().empty() && engine.stats().expired_quantity == 8 && engine.stats().matched_quantity == 7, "IOC accounting wrong");
    contains(apply_checked(engine, command("r4", "empty", "BUY", 100, 1)), "\"code\":\"ORDER_ID_USED\"");
    contains(apply_checked(engine, "ORDER\tempty"), "\"code\":\"ORDER_NOT_ACTIVE\"");
}

void cancel_middle_and_partial() {
    Engine engine;
    apply_checked(engine, command("r1", "a", "BUY", 100, 4));
    apply_checked(engine, command("r2", "b", "BUY", 100, 3));
    apply_checked(engine, command("r3", "c", "BUY", 100, 2));
    contains(apply_checked(engine, "CANCEL\tr4\tb"), "\"cancelled\":3");
    contains(apply_checked(engine, "BOOK\t1"), "\"bids\":[{\"price\":100,\"quantity\":6,\"orders\":2}]");
    apply_checked(engine, command("r5", "seller", "SELL", 100, 5));
    contains(apply_checked(engine, "CANCEL\tr6\tc"), "\"status\":\"CANCELLED\",\"filled\":0,\"remaining\":0,\"cancelled\":1");
    check(engine.orders().empty() && engine.stats().cancelled_quantity == 4, "cancel did not remove partial residual/empty level");
    contains(apply_checked(engine, "CANCEL\tr7\ta"), "\"code\":\"ORDER_NOT_ACTIVE\"");
    contains(apply_checked(engine, "CANCEL\tr8\tmissing"), "\"code\":\"UNKNOWN_ORDER\"");
    check(engine.sequence() == 8, "business rejections were not recorded");
}

void retries_preserve_original_result() {
    Engine engine;
    const auto original = command("request", "order", "BUY", 100, 8);
    const auto first = apply_checked(engine, original);
    apply_checked(engine, "CANCEL\tcancel\torder");
    const auto retry = apply_checked(engine, original);
    auto expected = first;
    const auto replayed = expected.find("\"replayed\":false");
    expected.replace(replayed, std::string("\"replayed\":false").size(), "\"replayed\":true");
    check(retry == expected, "retry did not preserve original full outcome");
    check(engine.sequence() == 2 && engine.orders().empty(), "retry reapplied mutation");
    const auto conflict = apply_checked(engine, command("request", "new_order", "SELL", 101, 1));
    contains(conflict, "\"code\":\"REQUEST_CONFLICT\",\"request_id\":\"request\",\"order_id\":\"new_order\",\"sequence\":2,\"replayed\":false,\"recorded\":false");
    check(engine.sequence() == 2, "conflict changed sequence");
}

void rejection_replay_after_state_changes() {
    Engine engine;
    const std::string missing = "CANCEL\tbefore\tlater";
    contains(apply_checked(engine, missing), "\"code\":\"UNKNOWN_ORDER\"");
    apply_checked(engine, command("add", "later", "BUY", 100, 2));
    const auto retry = apply_checked(engine, missing);
    contains(retry, "\"code\":\"UNKNOWN_ORDER\"");
    contains(retry, "\"sequence\":1,\"replayed\":true,\"recorded\":true");
    check(engine.orders().size() == 1 && engine.sequence() == 2, "rejected retry acted on later order");
}

void capacity_before_cross_and_rejected_id_reuse() {
    Engine engine(1);
    apply_checked(engine, command("r1", "maker", "SELL", 100, 5));
    contains(apply_checked(engine, command("r2", "blocked", "BUY", 110, 5)), "\"code\":\"ACTIVE_LIMIT\"");
    check(engine.stats().matched_quantity == 0 && engine.stats().seen_orders == 1, "GTC capacity rejection mutated book or reserved ID");
    contains(apply_checked(engine, command("r3", "ioc", "BUY", 100, 2, "IOC")), "\"status\":\"FILLED\"");
    apply_checked(engine, "CANCEL\tr4\tmaker");
    contains(apply_checked(engine, command("r5", "blocked", "BUY", 99, 1)), "\"status\":\"RESTING\"");
    check(engine.stats().seen_orders == 3, "rejected ID could not be used by new request");
}

void request_cap_preserves_reads_and_retries() {
    Engine engine(2, 2);
    const auto first = command("r1", "o1", "BUY", 100, 1);
    apply_checked(engine, first);
    apply_checked(engine, "CANCEL\tr2\tunknown");
    contains(apply_checked(engine, "CANCEL\tr3\to1"), "\"code\":\"COMMAND_LIMIT\"");
    contains(apply_checked(engine, first), "\"sequence\":1,\"replayed\":true,\"recorded\":true");
    contains(apply_checked(engine, "ORDER\to1"), "\"remaining\":1");
    check(engine.sequence() == 2 && engine.stats().active_orders == 1, "request limit changed existing state");
}

void book_depth_and_state_order() {
    Engine engine;
    apply_checked(engine, command("r1", "b1", "BUY", 99, 1));
    apply_checked(engine, command("r2", "b2", "BUY", 100, 2));
    apply_checked(engine, command("r3", "b3", "BUY", 100, 3));
    apply_checked(engine, command("r4", "a1", "SELL", 102, 4));
    apply_checked(engine, command("r5", "a2", "SELL", 101, 5));
    check(apply_checked(engine, "BOOK\t1") == "{\"ok\":true,\"code\":\"OK\",\"sequence\":5,\"depth\":1,\"bids\":[{\"price\":100,\"quantity\":5,\"orders\":2}],\"asks\":[{\"price\":101,\"quantity\":5,\"orders\":1}]}", "book aggregation/depth incorrect");
    const auto orders = engine.orders();
    std::vector<std::string> ids;
    for (const auto& order : orders) ids.push_back(order.order_id);
    check(ids == std::vector<std::string>({"b2", "b3", "b1", "a2", "a1"}), "STATE does not follow price/FIFO/side order");
    check(engine.sequence() == 5, "read advanced sequence");
}

void extreme_integer_quantities() {
    Engine engine;
    for (std::uint64_t i = 0; i < 200; ++i) {
        const auto suffix = std::to_string(i);
        apply_checked(engine, command("b" + suffix, "buy" + suffix, "BUY", 1'000'000'000, 1'000'000));
        apply_checked(engine, command("s" + suffix, "sell" + suffix, "SELL", 1, 1'000'000));
    }
    const auto stats = engine.stats();
    check(stats.matched_quantity == 200'000'000 && stats.submitted_quantity == 400'000'000 && stats.trades == 200, "large integer accounting wrong");
    check(stats.active_orders == 0 && stats.expired_quantity == 0, "exact fills left residuals");
}

void seeded_invariant_sequences() {
    Engine engine(32, 6000);
    std::mt19937_64 random(0x5eedULL);
    std::vector<std::string> original_commands;
    for (std::uint64_t i = 0; i < 5000; ++i) {
        std::string line;
        if (i > 0 && i % 7 == 0) line = original_commands[static_cast<std::size_t>(random() % original_commands.size())];
        else if (i > 0 && i % 5 == 0) line = "CANCEL\tr" + std::to_string(i) + "\to" + std::to_string(random() % i);
        else line = command("r" + std::to_string(i), "o" + std::to_string(i), random() % 2 == 0 ? "BUY" : "SELL", 95 + random() % 11, 1 + random() % 50, random() % 3 == 0 ? "IOC" : "GTC");
        original_commands.push_back(line);
        apply_checked(engine, line);
    }
    check(engine.sequence() > 4000 && engine.sequence() < 5000, "seeded run did not exercise new commands and retries");
}

void checksum_known_vectors() {
    check(matchledger::crc32("") == 0, "empty CRC-32 incorrect");
    check(matchledger::crc32("123456789") == 0xcbf43926U, "standard IEEE CRC-32 check vector incorrect");
}

void journal_roundtrip_and_retry() {
    TempDirectory temp;
    const auto path = temp.path / "events.log";
    const auto add = command("r1", "bid", "BUY", 100, 5);
    std::string state;
    {
        Engine engine;
        Journal journal(path, engine);
        check(journal.info().recovered_records == 0, "new journal unexpectedly recovered records");
        durable_apply(engine, journal, add);
        durable_apply(engine, journal, command("r2", "seller", "SELL", 99, 2, "IOC"));
        durable_apply(engine, journal, "CANCEL\tr3\tmissing");
        state = engine.state_json();
        const auto before = std::filesystem::file_size(path);
        durable_apply(engine, journal, add);
        durable_apply(engine, journal, "BOOK\t2");
        check(std::filesystem::file_size(path) == before, "retry/read created journal frames");
    }
    {
        Engine engine;
        Journal journal(path, engine);
        check(engine.state_json() == state && journal.info().recovered_records == 3, "journal replay differs from committed state");
        contains(durable_apply(engine, journal, add), "\"sequence\":1,\"replayed\":true");
        contains(durable_apply(engine, journal, "CANCEL\tr3\tmissing"), "\"code\":\"UNKNOWN_ORDER\"");
        check(engine.sequence() == 3, "recovered business rejection was not idempotent");
        durable_apply(engine, journal, "CANCEL\tr4\tbid");
        check(engine.orders().empty(), "append after recovery failed");
    }
    const auto bytes = read_file(path);
    check(bytes.starts_with(matchledger::journal_header), "journal magic/version wrong");
    check(bytes.find(frame(1, add)) == matchledger::journal_header.size(), "documented journal frame encoding differs");
}

void journal_incomplete_tail_repair() {
    TempDirectory temp;
    const auto path = temp.path / "events.log";
    const auto add = command("r1", "bid", "BUY", 100, 5);
    const auto complete = std::string(matchledger::journal_header) + frame(1, add);
    const auto next = frame(2, "CANCEL\tr2\tbid");
    const auto partial = next.substr(0, next.size() - 1);
    write_file(path, complete + partial);
    {
        Engine engine;
        Journal journal(path, engine);
        check(journal.info().truncated_tail_bytes == partial.size() && journal.info().recovered_records == 1, "incomplete tail recovery metadata wrong");
        check(std::filesystem::file_size(path) == complete.size() && engine.orders().size() == 1, "unterminated final mutation was applied");
        durable_apply(engine, journal, "CANCEL\tr2\tbid");
    }
    Engine recovered;
    Journal journal(path, recovered);
    check(recovered.sequence() == 2 && recovered.orders().empty(), "append after truncated tail did not recover");
}

void journal_complete_corruption_fails_closed() {
    TempDirectory temp;
    const auto path = temp.path / "events.log";
    auto damaged = frame(1, command("r1", "bid", "BUY", 100, 5));
    damaged[damaged.find("100")] = '2';
    const auto bytes = std::string(matchledger::journal_header) + damaged;
    write_file(path, bytes);
    must_throw([&] { Engine engine; Journal journal(path, engine); }, "complete corrupt final record was accepted");
    check(read_file(path) == bytes, "complete corrupt record was silently truncated");
}

void journal_header_sequence_and_command_guards() {
    TempDirectory temp;
    const auto path = temp.path / "events.log";
    const auto valid = command("r1", "bid", "BUY", 100, 5);
    const std::vector<std::string> invalid = {
        "", "MATCHLEDGER\t2\n", "MATCH", "garbage\nheader\n",
        std::string(matchledger::journal_header) + frame(2, valid),
        std::string(matchledger::journal_header) + frame(1, "PING"),
        std::string(matchledger::journal_header) + frame(1, "ADD\tr1\tbid\tBUY\t0\t1\tGTC"),
        std::string(matchledger::journal_header) + frame(1, valid) + frame(2, valid),
        std::string(matchledger::journal_header) + "1\t999999999\t00000000\tPING\n",
        std::string(matchledger::journal_header) + "1\t4\tFFFFFFFF\tPING\n",
        std::string(matchledger::journal_header) + std::string(matchledger::max_frame_bytes + 1, 'x')
    };
    for (const auto& bytes : invalid) {
        write_file(path, bytes);
        must_throw([&] { Engine engine; Journal journal(path, engine); }, "invalid journal accepted");
        check(read_file(path) == bytes, "invalid complete data was modified during failed recovery");
    }
}

void journal_lock_and_file_guards() {
    TempDirectory temp;
    const auto path = temp.path / "events.log";
    {
        Engine first;
        Journal writer(path, first);
        must_throw([&] { Engine second; Journal duplicate(path, second); }, "second writer acquired same journal lock");
        const auto alias = temp.path / "alias.log";
        std::filesystem::create_symlink(path, alias);
        must_throw([&] { Engine second; Journal symlink(alias, second); }, "symlink journal was accepted");
        must_throw([&] { Engine second; Journal directory(temp.path, second); }, "directory was accepted as journal");
    }
    Engine next;
    Journal reopened(path, next);
    check(next.sequence() == 0, "journal could not reopen after lock owner closed");
}

}  // namespace

int main() {
    const std::vector<std::pair<std::string, std::function<void()>>> tests = {
        {"strict command parser and bounds", parser_contract},
        {"buy matching: better price then FIFO", price_time_priority_buy},
        {"sell matching: better price then FIFO", price_time_priority_sell},
        {"partial fill rests at taker limit with original arrival", partial_fill_becomes_maker},
        {"IOC expiry and permanent accepted IDs", immediate_or_cancel},
        {"cancellation handles middle and partial orders", cancel_middle_and_partial},
        {"exact retry and request conflict", retries_preserve_original_result},
        {"business rejection replays after state changes", rejection_replay_after_state_changes},
        {"active cap precedes matching and preserves rejected ID", capacity_before_cross_and_rejected_id_reuse},
        {"request cap allows reads and exact retries", request_cap_preserves_reads_and_retries},
        {"book aggregation, depth and deterministic state order", book_depth_and_state_order},
        {"large integer quantity conservation", extreme_integer_quantities},
        {"5000 seeded operations preserve internal invariants", seeded_invariant_sequences},
        {"standard CRC-32 check vectors", checksum_known_vectors},
        {"durable replay and recovered idempotency", journal_roundtrip_and_retry},
        {"unterminated final frame truncation and append", journal_incomplete_tail_repair},
        {"complete corrupt frame is never skipped", journal_complete_corruption_fails_closed},
        {"journal header, sequence, syntax and byte bounds", journal_header_sequence_and_command_guards},
        {"journal exclusive lock and regular-file guards", journal_lock_and_file_guards}
    };
    std::size_t passed = 0;
    for (const auto& [name, test] : tests) {
        try {
            test();
            ++passed;
            std::cout << "PASS " << name << '\n';
        } catch (const std::exception& error) {
            std::cerr << "FAIL " << name << ": " << error.what() << '\n';
            return 1;
        }
    }
    std::cout << "C++ unit tests: " << passed << " groups, " << checks << " explicit checks passed\n";
    return 0;
}
