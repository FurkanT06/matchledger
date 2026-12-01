#include "matchledger/engine.hpp"
#include "matchledger/journal.hpp"

#include <exception>
#include <filesystem>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>

namespace {
struct Line { std::string text; bool terminated = false; bool overlong = false; bool present = false; };

Line bounded_line(std::istream& input) {
    Line line;
    line.text.reserve(matchledger::max_command_bytes);
    char c;
    while (input.get(c)) {
        line.present = true;
        if (c == '\n') { line.terminated = true; return line; }
        if (line.text.size() < matchledger::max_command_bytes) line.text.push_back(c);
        else line.overlong = true;
    }
    if (input.bad()) throw std::runtime_error("failed to read command input");
    return line;
}
}  // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    try {
        bool memory = false, journal_mode = false, check = false;
        std::filesystem::path path;
        for (int i = 1; i < argc; ++i) {
            const std::string arg = argv[i];
            if (arg == "--memory" && !memory) memory = true;
            else if (arg == "--journal" && !journal_mode && i + 1 < argc) {
                journal_mode = true;
                path = argv[++i];
                if (path.empty()) throw std::invalid_argument("journal path must not be empty");
            }
            else if (arg == "--check-invariants" && !check) check = true;
            else throw std::invalid_argument("usage: matchledger-core (--journal PATH | --memory) [--check-invariants]");
        }
        if (memory == journal_mode) throw std::invalid_argument("choose exactly one of --journal PATH or --memory");
        matchledger::Engine engine;
        std::unique_ptr<matchledger::Journal> journal;
        if (!memory) journal = std::make_unique<matchledger::Journal>(path, engine);
        const auto recovery = journal ? journal->info() : matchledger::RecoveryInfo{};
        std::cout << "{\"ready\":true,\"protocol\":1,\"durable\":" << (journal ? "true" : "false")
                  << ",\"sequence\":" << engine.sequence() << ",\"recovered_records\":" << recovery.recovered_records
                  << ",\"truncated_tail_bytes\":" << recovery.truncated_tail_bytes;
        if (journal) std::cout << ",\"directory_sync_supported\":" << (recovery.directory_sync_supported ? "true" : "false");
        std::cout << "}\n" << std::flush;
        if (!std::cout) throw std::runtime_error("failed to write startup response");
        while (true) {
            const auto line = bounded_line(std::cin);
            if (!line.present) break;
            const auto command = line.terminated && !line.overlong ? matchledger::parse_command(line.text) : std::nullopt;
            std::string response;
            if (!command) response = engine.invalid_json();
            else {
                const bool records = engine.will_record(*command);
                if (records && journal) journal->append(*command, engine.sequence() + 1);
                response = engine.execute(*command);
                if (check) engine.check_invariants();
                if (records && journal) matchledger::crash_test_hook("before_response", command->request_id);
            }
            std::cout << response << '\n' << std::flush;
            if (!std::cout) throw std::runtime_error("failed to write command response");
        }
        return 0;
    } catch (const std::exception& error) {
        // A durable frame may already exist. Never acknowledge this command
        // or process later commands after any failure; restart and retry its ID.
        std::cerr << "matchledger-core: " << error.what() << '\n';
        return 2;
    }
}
