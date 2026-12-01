#include "matchledger/engine.hpp"

#include <algorithm>
#include <charconv>
#include <iterator>
#include <sstream>
#include <stdexcept>

namespace matchledger {
namespace {
bool ascii_alnum(char value) noexcept {
    return (value >= 'A' && value <= 'Z') || (value >= 'a' && value <= 'z') ||
           (value >= '0' && value <= '9');
}
const char* side_name(Side side) noexcept { return side == Side::buy ? "BUY" : "SELL"; }
void require(bool condition, const char* message) {
    if (!condition) throw std::logic_error(message);
}
std::vector<std::string_view> fields(std::string_view line) {
    std::vector<std::string_view> result;
    std::size_t start = 0;
    while (true) {
        const auto next = line.find('\t', start);
        result.push_back(line.substr(start, next == std::string_view::npos ? next : next - start));
        if (next == std::string_view::npos) break;
        start = next + 1;
    }
    return result;
}
}  // namespace

bool valid_id(std::string_view value) noexcept {
    if (value.empty() || value.size() > 64 || !ascii_alnum(value.front())) return false;
    return std::all_of(value.begin(), value.end(), [](char c) {
        return ascii_alnum(c) || c == '_' || c == '.' || c == ':' || c == '-';
    });
}

std::optional<std::uint64_t> positive_decimal(std::string_view value) noexcept {
    if (value.empty() || value.front() < '1' || value.front() > '9') return std::nullopt;
    if (!std::all_of(value.begin(), value.end(), [](char c) { return c >= '0' && c <= '9'; })) return std::nullopt;
    std::uint64_t result = 0;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    if (parsed.ec != std::errc{} || parsed.ptr != value.data() + value.size()) return std::nullopt;
    return result;
}

std::optional<Command> parse_command(std::string_view line) {
    if (line.empty() || line.size() > max_command_bytes) return std::nullopt;
    const auto f = fields(line);
    Command result;
    result.canonical = line;
    if (f[0] == "ADD") {
        if (f.size() != 7 || !valid_id(f[1]) || !valid_id(f[2])) return std::nullopt;
        if (f[3] != "BUY" && f[3] != "SELL") return std::nullopt;
        if (f[6] != "GTC" && f[6] != "IOC") return std::nullopt;
        const auto price = positive_decimal(f[4]), quantity = positive_decimal(f[5]);
        if (!price || *price > max_price || !quantity || *quantity > max_quantity) return std::nullopt;
        result.kind = Kind::add;
        result.request_id = f[1]; result.order_id = f[2];
        result.side = f[3] == "BUY" ? Side::buy : Side::sell;
        result.price = *price; result.quantity = *quantity;
        result.time_in_force = f[6] == "GTC" ? TimeInForce::gtc : TimeInForce::ioc;
    } else if (f[0] == "CANCEL") {
        if (f.size() != 3 || !valid_id(f[1]) || !valid_id(f[2])) return std::nullopt;
        result.kind = Kind::cancel; result.request_id = f[1]; result.order_id = f[2];
    } else if (f[0] == "BOOK") {
        if (f.size() != 2) return std::nullopt;
        const auto depth = positive_decimal(f[1]);
        if (!depth || *depth > 100) return std::nullopt;
        result.kind = Kind::book; result.depth = static_cast<std::size_t>(*depth);
    } else if (f[0] == "ORDER") {
        if (f.size() != 2 || !valid_id(f[1])) return std::nullopt;
        result.kind = Kind::order; result.order_id = f[1];
    } else {
        if (f.size() != 1) return std::nullopt;
        if (f[0] == "STATS") result.kind = Kind::stats;
        else if (f[0] == "STATE") result.kind = Kind::state;
        else if (f[0] == "PING") result.kind = Kind::ping;
        else return std::nullopt;
    }
    return result;
}

Engine::Engine(std::size_t active_limit, std::size_t command_limit)
    : active_limit_(active_limit), command_limit_(command_limit) {
    if (active_limit == 0 || active_limit > default_active_limit || command_limit == 0 || command_limit > default_command_limit)
        throw std::invalid_argument("engine limits must be positive and within production bounds");
}

bool Engine::will_record(const Command& command) const {
    return command.mutation() && !receipts_.contains(command.request_id) && receipts_.size() < command_limit_;
}

std::string Engine::invalid_json() const {
    return "{\"ok\":false,\"code\":\"INVALID_COMMAND\",\"sequence\":" + std::to_string(sequence_) + "}";
}

std::string Engine::handle(std::string_view line) {
    const auto command = parse_command(line);
    return command ? execute(*command) : invalid_json();
}

Engine::Outcome Engine::outcome(const Command& command) const {
    Outcome result;
    result.request_id = command.request_id; result.order_id = command.order_id;
    result.sequence = sequence_;
    return result;
}

Engine::Outcome Engine::rejection(const Command& command, std::string code, bool recorded) const {
    auto result = outcome(command);
    result.ok = false; result.code = std::move(code); result.recorded = recorded;
    return result;
}

std::string Engine::execute(const Command& command) {
    if (!command.mutation()) {
        switch (command.kind) {
            case Kind::book: return book_json(command.depth);
            case Kind::order: return order_lookup_json(command.order_id);
            case Kind::stats: return stats_json();
            case Kind::state: return state_json();
            case Kind::ping: return "{\"ok\":true,\"code\":\"OK\",\"sequence\":" + std::to_string(sequence_) + "}";
            default: throw std::logic_error("unhandled command kind");
        }
    }
    if (const auto it = receipts_.find(command.request_id); it != receipts_.end()) {
        if (it->second.canonical != command.canonical) return outcome_json(rejection(command, "REQUEST_CONFLICT", false));
        auto result = it->second.outcome;
        result.replayed = true;
        return outcome_json(result);
    }
    if (receipts_.size() >= command_limit_) return outcome_json(rejection(command, "COMMAND_LIMIT", false));
    ++sequence_;
    auto result = command.kind == Kind::add ? add(command) : cancel(command);
    // If allocation fails after a durable append, the process must stop. Its
    // next startup reconstructs the entire command from the committed journal.
    receipts_.emplace(command.request_id, Receipt{command.canonical, result});
    return outcome_json(result);
}

template<class Levels>
void Engine::match(Levels& levels, const Command& command, std::uint64_t& remaining, Outcome& result) {
    while (remaining > 0 && !levels.empty()) {
        auto level_it = levels.begin();
        const auto price = level_it->first;
        const bool crosses = command.side == Side::buy ? command.price >= price : command.price <= price;
        if (!crosses) break;
        auto& level = level_it->second;
        while (remaining > 0 && !level.orders.empty()) {
            auto& maker = level.orders.front();
            const auto quantity = std::min(remaining, maker.remaining);
            result.trades.push_back(Trade{maker.order_id, command.order_id, maker.price, quantity});
            maker.remaining -= quantity; remaining -= quantity;
            level.quantity -= quantity; open_quantity_ -= quantity;
            ++trades_; matched_quantity_ += quantity; result.filled += quantity;
            if (maker.remaining == 0) {
                active_.erase(maker.order_id);
                level.orders.pop_front();
            }
        }
        if (level.orders.empty()) levels.erase(level_it);
    }
}

Engine::Outcome Engine::add(const Command& command) {
    if (seen_.contains(command.order_id)) return rejection(command, "ORDER_ID_USED", true);
    // Capacity rejection precedes any matching, even for a crossing GTC.
    if (command.time_in_force == TimeInForce::gtc && active_.size() >= active_limit_)
        return rejection(command, "ACTIVE_LIMIT", true);
    auto result = outcome(command);
    result.trades.reserve(active_.size());
    seen_.insert(command.order_id);
    submitted_quantity_ += command.quantity;
    auto remaining = command.quantity;
    if (command.side == Side::buy) match(asks_, command, remaining, result);
    else match(bids_, command, remaining, result);
    if (remaining == 0) {
        result.status = "FILLED";
    } else if (command.time_in_force == TimeInForce::ioc) {
        result.expired = remaining; expired_quantity_ += remaining;
        result.status = result.filled == 0 ? "EXPIRED" : "PARTIALLY_FILLED_EXPIRED";
    } else {
        auto rest = [&](auto& levels) {
            auto& level = levels.try_emplace(command.price).first->second;
            level.orders.push_back(Order{command.order_id, command.side, command.price, remaining, sequence_});
            const auto iterator = std::prev(level.orders.end());
            active_.emplace(command.order_id, Handle{command.side, command.price, iterator});
            level.quantity += remaining;
        };
        if (command.side == Side::buy) rest(bids_); else rest(asks_);
        open_quantity_ += remaining; result.remaining = remaining;
        result.status = result.filled == 0 ? "RESTING" : "PARTIALLY_FILLED";
    }
    return result;
}

Engine::Outcome Engine::cancel(const Command& command) {
    const auto found = active_.find(command.order_id);
    if (found == active_.end()) return rejection(command, seen_.contains(command.order_id) ? "ORDER_NOT_ACTIVE" : "UNKNOWN_ORDER", true);
    const auto handle = found->second;
    const auto quantity = handle.iterator->remaining;
    auto remove = [&](auto& levels) {
        const auto level_it = levels.find(handle.price);
        require(level_it != levels.end(), "active handle missing price level");
        auto& level = level_it->second;
        level.quantity -= quantity;
        level.orders.erase(handle.iterator);
        if (level.orders.empty()) levels.erase(level_it);
    };
    if (handle.side == Side::buy) remove(bids_); else remove(asks_);
    active_.erase(found);
    cancelled_quantity_ += quantity; open_quantity_ -= quantity;
    auto result = outcome(command);
    result.status = "CANCELLED"; result.cancelled = quantity;
    return result;
}

std::string Engine::outcome_json(const Outcome& r) {
    std::ostringstream out;
    out << "{\"ok\":" << (r.ok ? "true" : "false") << ",\"code\":\"" << r.code
        << "\",\"request_id\":\"" << r.request_id << "\",\"order_id\":\"" << r.order_id
        << "\",\"sequence\":" << r.sequence << ",\"replayed\":" << (r.replayed ? "true" : "false")
        << ",\"recorded\":" << (r.recorded ? "true" : "false") << ",\"status\":\"" << r.status
        << "\",\"filled\":" << r.filled << ",\"remaining\":" << r.remaining
        << ",\"cancelled\":" << r.cancelled << ",\"expired\":" << r.expired << ",\"trades\":[";
    bool first = true;
    for (const auto& trade : r.trades) {
        if (!first) out << ',';
        first = false;
        out << "{\"maker_id\":\"" << trade.maker_id << "\",\"taker_id\":\"" << trade.taker_id
            << "\",\"price\":" << trade.price << ",\"quantity\":" << trade.quantity << '}';
    }
    out << "]}";
    return out.str();
}

std::string Engine::order_json(const Order& order) {
    std::ostringstream out;
    out << "{\"order_id\":\"" << order.order_id << "\",\"side\":\"" << side_name(order.side)
        << "\",\"price\":" << order.price << ",\"remaining\":" << order.remaining
        << ",\"arrival_sequence\":" << order.arrival_sequence << '}';
    return out.str();
}

std::string Engine::order_lookup_json(const std::string& id) const {
    if (const auto found = active_.find(id); found != active_.end()) {
        return "{\"ok\":true,\"code\":\"OK\",\"sequence\":" + std::to_string(sequence_) +
               ",\"order\":" + order_json(*found->second.iterator) + "}";
    }
    return "{\"ok\":false,\"code\":\"" + std::string(seen_.contains(id) ? "ORDER_NOT_ACTIVE" : "UNKNOWN_ORDER") +
           "\",\"sequence\":" + std::to_string(sequence_) + ",\"order_id\":\"" + id + "\"}";
}

std::string Engine::book_json(std::size_t depth) const {
    std::ostringstream out;
    out << "{\"ok\":true,\"code\":\"OK\",\"sequence\":" << sequence_ << ",\"depth\":" << depth;
    auto levels_json = [&](const char* name, const auto& levels) {
        out << ",\"" << name << "\":[";
        std::size_t count = 0;
        for (const auto& [price, level] : levels) {
            if (count == depth) break;
            if (count++ > 0) out << ',';
            out << "{\"price\":" << price << ",\"quantity\":" << level.quantity << ",\"orders\":" << level.orders.size() << '}';
        }
        out << ']';
    };
    levels_json("bids", bids_); levels_json("asks", asks_);
    out << '}';
    return out.str();
}

Stats Engine::stats() const noexcept {
    return Stats{sequence_, active_.size(), seen_.size(), receipts_.size(), trades_, matched_quantity_,
                 submitted_quantity_, cancelled_quantity_, expired_quantity_, open_quantity_};
}

std::string Engine::stats_json() const {
    const auto s = stats();
    std::ostringstream out;
    out << "{\"ok\":true,\"code\":\"OK\",\"sequence\":" << s.sequence
        << ",\"active_orders\":" << s.active_orders << ",\"seen_orders\":" << s.seen_orders
        << ",\"recorded_requests\":" << s.recorded_requests << ",\"trades\":" << s.trades
        << ",\"matched_quantity\":" << s.matched_quantity << ",\"submitted_quantity\":" << s.submitted_quantity
        << ",\"cancelled_quantity\":" << s.cancelled_quantity << ",\"expired_quantity\":" << s.expired_quantity
        << ",\"open_quantity\":" << s.open_quantity << '}';
    return out.str();
}

std::vector<Order> Engine::orders() const {
    std::vector<Order> result;
    result.reserve(active_.size());
    auto collect = [&](const auto& levels) {
        for (const auto& [price, level] : levels) {
            static_cast<void>(price);
            result.insert(result.end(), level.orders.begin(), level.orders.end());
        }
    };
    collect(bids_); collect(asks_);
    return result;
}

std::string Engine::state_json() const {
    std::ostringstream out;
    out << "{\"ok\":true,\"code\":\"OK\",\"sequence\":" << sequence_ << ",\"orders\":[";
    bool first = true;
    for (const auto& order : orders()) {
        if (!first) out << ',';
        first = false; out << order_json(order);
    }
    out << "],\"stats\":" << stats_json() << '}';
    return out.str();
}

void Engine::check_invariants() const {
    require(receipts_.size() == sequence_, "sequence differs from recorded requests");
    require(receipts_.size() <= command_limit_, "request capacity exceeded");
    require(active_.size() <= active_limit_, "active capacity exceeded");
    require(active_.size() <= seen_.size(), "active IDs not included in seen IDs");
    if (!bids_.empty() && !asks_.empty()) require(bids_.begin()->first < asks_.begin()->first, "resting book is crossed");
    std::uint64_t open = 0;
    std::size_t active = 0;
    auto check_levels = [&](const auto& levels, Side side) {
        for (const auto& [price, level] : levels) {
            require(!level.orders.empty(), "empty price level retained");
            require(price > 0 && price <= max_price, "invalid level price");
            std::uint64_t quantity = 0, last_sequence = 0;
            for (const auto& order : level.orders) {
                require(order.side == side && order.price == price, "order stored in wrong level");
                require(order.remaining > 0 && order.remaining <= max_quantity, "invalid resting quantity");
                require(order.arrival_sequence > last_sequence && order.arrival_sequence <= sequence_, "FIFO order violated");
                last_sequence = order.arrival_sequence;
                require(seen_.contains(order.order_id), "active ID was not reserved");
                const auto found = active_.find(order.order_id);
                require(found != active_.end(), "order missing from ID lookup");
                require(found->second.side == side && found->second.price == price, "lookup points to wrong level");
                require(&*found->second.iterator == &order, "lookup points to wrong order");
                quantity += order.remaining; ++active;
            }
            require(quantity == level.quantity, "level aggregate mismatch");
            open += quantity;
        }
    };
    check_levels(bids_, Side::buy); check_levels(asks_, Side::sell);
    require(active == active_.size(), "active index size mismatch");
    require(open == open_quantity_, "open quantity mismatch");
    require(submitted_quantity_ == 2 * matched_quantity_ + cancelled_quantity_ + expired_quantity_ + open_quantity_, "quantity conservation violated");
}

}  // namespace matchledger
