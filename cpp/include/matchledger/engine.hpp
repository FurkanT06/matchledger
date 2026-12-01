#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace matchledger {

inline constexpr std::uint64_t max_price = 1'000'000'000;
inline constexpr std::uint64_t max_quantity = 1'000'000;
inline constexpr std::size_t max_command_bytes = 1024;
inline constexpr std::size_t default_active_limit = 4096;
inline constexpr std::size_t default_command_limit = 100000;

enum class Kind { add, cancel, book, order, stats, state, ping };
enum class Side { buy, sell };
enum class TimeInForce { gtc, ioc };

// Construct commands through parse_command. The native boundary accepts only
// canonical ASCII fields, so equivalent JSON requests produce one wire form.
struct Command {
    Kind kind = Kind::ping;
    std::string request_id;
    std::string order_id;
    Side side = Side::buy;
    std::uint64_t price = 0;
    std::uint64_t quantity = 0;
    TimeInForce time_in_force = TimeInForce::gtc;
    std::size_t depth = 0;
    std::string canonical;
    bool mutation() const noexcept { return kind == Kind::add || kind == Kind::cancel; }
};

bool valid_id(std::string_view value) noexcept;
std::optional<std::uint64_t> positive_decimal(std::string_view value) noexcept;
std::optional<Command> parse_command(std::string_view line);

struct Order {
    std::string order_id;
    Side side;
    std::uint64_t price;
    std::uint64_t remaining;
    std::uint64_t arrival_sequence;
};

struct Stats {
    std::uint64_t sequence = 0;
    std::size_t active_orders = 0;
    std::size_t seen_orders = 0;
    std::size_t recorded_requests = 0;
    std::uint64_t trades = 0;
    std::uint64_t matched_quantity = 0;
    std::uint64_t submitted_quantity = 0;
    std::uint64_t cancelled_quantity = 0;
    std::uint64_t expired_quantity = 0;
    std::uint64_t open_quantity = 0;
};

class Engine {
public:
    explicit Engine(std::size_t active_limit = default_active_limit,
                    std::size_t command_limit = default_command_limit);
    Engine(const Engine&) = delete;
    Engine& operator=(const Engine&) = delete;
    Engine(Engine&&) = delete;
    Engine& operator=(Engine&&) = delete;

    std::string handle(std::string_view line);
    std::string execute(const Command& command);
    // True only for syntactically valid, new mutations that need a journal
    // record. Business rejection is still an immutable recorded outcome.
    bool will_record(const Command& command) const;
    std::uint64_t sequence() const noexcept { return sequence_; }
    std::size_t command_limit() const noexcept { return command_limit_; }
    Stats stats() const noexcept;
    std::vector<Order> orders() const;
    std::string state_json() const;
    std::string stats_json() const;
    std::string invalid_json() const;
    void check_invariants() const;

private:
    struct Level { std::list<Order> orders; std::uint64_t quantity = 0; };
    struct Handle { Side side; std::uint64_t price; std::list<Order>::iterator iterator; };
    struct Trade { std::string maker_id; std::string taker_id; std::uint64_t price; std::uint64_t quantity; };
    struct Outcome {
        bool ok = true;
        std::string code = "OK";
        std::string request_id;
        std::string order_id;
        std::uint64_t sequence = 0;
        bool replayed = false;
        bool recorded = true;
        std::string status = "REJECTED";
        std::uint64_t filled = 0;
        std::uint64_t remaining = 0;
        std::uint64_t cancelled = 0;
        std::uint64_t expired = 0;
        std::vector<Trade> trades;
    };
    struct Receipt { std::string canonical; Outcome outcome; };

    std::size_t active_limit_;
    std::size_t command_limit_;
    std::uint64_t sequence_ = 0;
    std::map<std::uint64_t, Level, std::greater<std::uint64_t>> bids_;
    std::map<std::uint64_t, Level> asks_;
    std::unordered_map<std::string, Handle> active_;
    std::unordered_set<std::string> seen_;
    std::unordered_map<std::string, Receipt> receipts_;
    std::uint64_t trades_ = 0;
    std::uint64_t matched_quantity_ = 0;
    std::uint64_t submitted_quantity_ = 0;
    std::uint64_t cancelled_quantity_ = 0;
    std::uint64_t expired_quantity_ = 0;
    std::uint64_t open_quantity_ = 0;

    Outcome add(const Command& command);
    Outcome cancel(const Command& command);
    Outcome outcome(const Command& command) const;
    Outcome rejection(const Command& command, std::string code, bool recorded) const;
    static std::string outcome_json(const Outcome& result);
    static std::string order_json(const Order& order);
    std::string book_json(std::size_t depth) const;
    std::string order_lookup_json(const std::string& id) const;
    template<class Levels> void match(Levels& levels, const Command& command,
                                     std::uint64_t& remaining, Outcome& result);
};

}  // namespace matchledger
