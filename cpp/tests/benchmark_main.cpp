#include "matchledger/engine.hpp"

#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace {

struct Observation {
    double seconds;
    std::uint64_t response_bytes;
    std::uint64_t response_checksum;
    std::string state;
};

std::vector<std::string> read_workload(const char* path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open command file");
    std::vector<std::string> commands;
    std::string line;
    char c;
    while (input.get(c)) {
        if (c == '\n') {
            if (commands.size() >= matchledger::default_command_limit)
                throw std::runtime_error("benchmark input exceeds 100000 command bound");
            // Invalid bounded commands are intentional in the mixed workload;
            // they must be parsed/rejected inside the timed engine boundary.
            commands.push_back(std::move(line));
            line.clear();
        } else {
            if (line.size() >= matchledger::max_command_bytes)
                throw std::runtime_error("benchmark command exceeds 1024 bytes");
            line.push_back(c);
        }
    }
    if (input.bad()) throw std::runtime_error("failed to read command file");
    if (!line.empty()) throw std::runtime_error("benchmark commands require LF termination");
    if (commands.empty()) throw std::runtime_error("benchmark workload must not be empty");
    return commands;
}

Observation run(const std::vector<std::string>& commands) {
    matchledger::Engine engine;
    std::uint64_t bytes = 0;
    std::uint64_t checksum = 14695981039346656037ULL;
    const auto started = std::chrono::steady_clock::now();
    for (const auto& command : commands) {
        const auto response = engine.handle(command);
        bytes += response.size();
        // Consume every result so the compiler cannot elide response work.
        // This checksum is part of the timed workload and is not a security hash.
        for (const unsigned char c : response) {
            checksum ^= c;
            checksum *= 1099511628211ULL;
        }
        checksum ^= static_cast<unsigned char>('\n');
        checksum *= 1099511628211ULL;
    }
    const auto stopped = std::chrono::steady_clock::now();
    engine.check_invariants();
    return {std::chrono::duration<double>(stopped - started).count(), bytes, checksum, engine.state_json()};
}

std::string quote(std::string_view text) {
    std::string result = "\"";
    for (char c : text) {
        if (c == '\\' || c == '"') result += '\\';
        if (static_cast<unsigned char>(c) < 32) throw std::runtime_error("unexpected control character in compiler metadata");
        result += c;
    }
    return result + '"';
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::invalid_argument("usage: matchledger-native-bench COMMAND_FILE TRIALS");
        const auto trials = matchledger::positive_decimal(argv[2]);
        if (!trials || *trials > 9) throw std::invalid_argument("trials must be between 1 and 9");
        const auto commands = read_workload(argv[1]);
        const auto warmup = run(commands);
        std::vector<double> samples;
        for (std::uint64_t trial = 0; trial < *trials; ++trial) {
            const auto sample = run(commands);
            if (sample.state != warmup.state || sample.response_bytes != warmup.response_bytes ||
                sample.response_checksum != warmup.response_checksum)
                throw std::logic_error("nondeterministic benchmark outcome");
            if (!std::isfinite(sample.seconds) || sample.seconds <= 0)
                throw std::runtime_error("clock did not yield a positive finite duration");
            samples.push_back(sample.seconds);
        }
        std::cout << std::setprecision(12)
                  << "{\"mode\":\"memory\",\"commands\":" << commands.size() << ",\"trials\":" << *trials
                  << ",\"warmup_seconds\":" << warmup.seconds << ",\"samples_seconds\":[";
        for (std::size_t i = 0; i < samples.size(); ++i) {
            if (i != 0) std::cout << ',';
            std::cout << samples[i];
        }
        std::cout << "],\"final_state\":" << warmup.state << ",\"compiler\":" << quote(__VERSION__)
                  << ",\"cpp_standard\":20,\"response_bytes\":" << warmup.response_bytes
                  << ",\"response_checksum\":" << quote(std::to_string(warmup.response_checksum))
                  << ",\"includes\":[\"command parsing\",\"matching and idempotency\",\"response JSON construction\",\"response checksum\"]"
                  << ",\"excludes\":[\"input file reads\",\"engine construction and destruction\",\"final state serialization\",\"invariant checks\",\"stdout and pipes\",\"journal and fsync\"]}\n";
        if (!std::cout) throw std::runtime_error("failed to write benchmark output");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "matchledger-native-bench: " << error.what() << '\n';
        return 2;
    }
}
