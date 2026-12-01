#pragma once

#include "matchledger/engine.hpp"

#include <cstdint>
#include <filesystem>
#include <string_view>

namespace matchledger {

inline constexpr std::string_view journal_header = "MATCHLEDGER\t1\n";
inline constexpr std::size_t max_frame_bytes = max_command_bytes + 64;

// IEEE CRC-32, polynomial 0xedb88320, initial/final XOR 0xffffffff.
// This detects accidental damage; it does not authenticate the journal.
std::uint32_t crc32(std::string_view bytes) noexcept;

struct RecoveryInfo {
    std::uint64_t recovered_records = 0;
    std::uint64_t truncated_tail_bytes = 0;
    bool directory_sync_supported = true;
};

// One journal owns one advisory exclusive writer lock for its lifetime. The
// caller must stop on any exception, including allocation failure after append.
// The parent directory must already exist. Regular local files are supported;
// symlinks as the journal itself and non-regular files are rejected.
class Journal {
public:
    Journal(const std::filesystem::path& path, Engine& engine);
    ~Journal();
    Journal(const Journal&) = delete;
    Journal& operator=(const Journal&) = delete;
    Journal(Journal&&) = delete;
    Journal& operator=(Journal&&) = delete;

    // Append, then fsync, then return. Apply to Engine only after this succeeds.
    // A thrown sync error is an indeterminate outcome: recovery may find the
    // frame. This instance is poisoned and cannot append again.
    void append(const Command& command, std::uint64_t sequence);
    const RecoveryInfo& info() const noexcept { return info_; }

private:
    int fd_ = -1;
    bool failed_ = false;
    std::uint64_t last_sequence_ = 0;
    RecoveryInfo info_;

    void recover(Engine& engine, std::uint64_t file_size);
    void replay_frame(std::string_view frame, Engine& engine);
};

// A separate test build is required. Production code does not inspect the
// environment or expose a runtime switch that enables crash injection.
void crash_test_hook(std::string_view point, std::string_view request_id);

}  // namespace matchledger
