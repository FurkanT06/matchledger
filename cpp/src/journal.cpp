#include "matchledger/journal.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <cstdlib>
#include <fcntl.h>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

namespace matchledger {
namespace {

[[noreturn]] void io_error(const char* operation) {
    throw std::system_error(errno, std::generic_category(), operation);
}

void sync_file(int fd) {
    while (::fsync(fd) == -1) {
        if (errno != EINTR) io_error("journal fsync failed");
    }
}

void write_all(int fd, std::string_view bytes) {
    while (!bytes.empty()) {
        const auto written = ::write(fd, bytes.data(), bytes.size());
        if (written < 0) {
            if (errno == EINTR) continue;
            io_error("journal write failed");
        }
        if (written == 0) throw std::runtime_error("journal write made no progress");
        bytes.remove_prefix(static_cast<std::size_t>(written));
    }
}

ssize_t read_at(int fd, void* data, std::size_t size, off_t offset) {
    ssize_t count;
    do { count = ::pread(fd, data, size, offset); } while (count < 0 && errno == EINTR);
    if (count < 0) io_error("journal read failed");
    return count;
}

bool sync_parent(const std::filesystem::path& path) {
    const auto parent = path.has_parent_path() ? path.parent_path() : std::filesystem::path(".");
    const int directory_fd = ::open(parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (directory_fd < 0) io_error("cannot open journal parent directory");
    int result;
    do { result = ::fsync(directory_fd); } while (result < 0 && errno == EINTR);
    const int saved_errno = errno;
    ::close(directory_fd);
    if (result == 0) return true;
    // Some local platforms do not implement directory fsync. Report this in
    // startup metadata instead of silently claiming the metadata was synced.
    if (saved_errno == EINVAL || saved_errno == ENOTSUP) return false;
    throw std::system_error(saved_errno, std::generic_category(), "journal parent fsync failed");
}

std::string checksum_hex(std::string_view bytes) {
    std::ostringstream out;
    out << std::hex << std::setfill('0') << std::setw(8) << crc32(bytes);
    return out.str();
}

bool fault_selected(std::string_view point, std::string_view request_id) {
#ifdef MATCHLEDGER_TESTING
    const char* selected_point = std::getenv("MATCHLEDGER_FAULT_POINT");
    const char* selected_request = std::getenv("MATCHLEDGER_FAULT_REQUEST");
    return selected_point != nullptr && selected_request != nullptr &&
           point == selected_point && request_id == selected_request;
#else
    static_cast<void>(point);
    static_cast<void>(request_id);
    return false;
#endif
}

}  // namespace

std::uint32_t crc32(std::string_view bytes) noexcept {
    std::uint32_t crc = 0xffffffffU;
    for (const unsigned char byte : bytes) {
        crc ^= byte;
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1U) ^ (0xedb88320U & (0U - (crc & 1U)));
    }
    return crc ^ 0xffffffffU;
}

void crash_test_hook(std::string_view point, std::string_view request_id) {
    if (fault_selected(point, request_id)) std::_Exit(86);
}

Journal::Journal(const std::filesystem::path& path, Engine& engine) {
    if (engine.sequence() != 0) throw std::invalid_argument("journal recovery requires a fresh engine");
    int flags = O_RDWR | O_APPEND | O_CLOEXEC | O_NONBLOCK;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    fd_ = ::open(path.c_str(), flags | O_CREAT | O_EXCL, 0600);
    bool created = fd_ >= 0;
    if (fd_ < 0 && errno == EEXIST) fd_ = ::open(path.c_str(), flags);
    if (fd_ < 0) io_error("cannot open journal (parent directory must exist)");
    try {
        struct stat metadata {};
        if (::fstat(fd_, &metadata) < 0) io_error("cannot stat journal");
        if (!S_ISREG(metadata.st_mode)) throw std::runtime_error("journal must be a regular file");
        if (::flock(fd_, LOCK_EX | LOCK_NB) < 0) io_error("cannot acquire exclusive journal writer lock");
        // The file may have changed between open/stat and acquiring its lock.
        if (::fstat(fd_, &metadata) < 0) io_error("cannot stat locked journal");
        if (metadata.st_size < 0) throw std::runtime_error("invalid journal size");
        if (metadata.st_size == 0) {
            // An existing empty file could be a truncated established journal.
            // Only this process's exclusive creation authorizes initialization.
            if (!created) throw std::runtime_error("existing journal has an incomplete empty header");
            write_all(fd_, journal_header);
            sync_file(fd_);
            info_.directory_sync_supported = sync_parent(path);
        } else {
            if (created) throw std::logic_error("new journal unexpectedly nonempty");
            recover(engine, static_cast<std::uint64_t>(metadata.st_size));
            info_.directory_sync_supported = sync_parent(path);
        }
        last_sequence_ = engine.sequence();
    } catch (...) {
        ::close(fd_); fd_ = -1;
        throw;
    }
}

Journal::~Journal() { if (fd_ >= 0) ::close(fd_); }

void Journal::replay_frame(std::string_view frame, Engine& engine) {
    const auto first = frame.find('\t');
    const auto second = first == std::string_view::npos ? first : frame.find('\t', first + 1);
    const auto third = second == std::string_view::npos ? second : frame.find('\t', second + 1);
    if (third == std::string_view::npos) throw std::runtime_error("corrupt journal frame: missing fields");
    const auto sequence_text = frame.substr(0, first);
    const auto length_text = frame.substr(first + 1, second - first - 1);
    const auto checksum = frame.substr(second + 1, third - second - 1);
    const auto payload = frame.substr(third + 1);
    const auto sequence = positive_decimal(sequence_text), length = positive_decimal(length_text);
    if (!sequence || *sequence != engine.sequence() + 1)
        throw std::runtime_error("corrupt journal frame: non-sequential identity");
    if (!length || *length > max_command_bytes || *length != payload.size())
        throw std::runtime_error("corrupt journal frame: invalid payload length");
    if (checksum.size() != 8) throw std::runtime_error("corrupt journal frame: invalid checksum encoding");
    for (char c : checksum) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')))
            throw std::runtime_error("corrupt journal frame: invalid checksum encoding");
    }
    const std::string covered = std::string(sequence_text) + '\t' + std::string(payload);
    if (checksum != checksum_hex(covered)) throw std::runtime_error("corrupt journal frame: checksum mismatch");
    const auto command = parse_command(payload);
    if (!command || !command->mutation() || !engine.will_record(*command))
        throw std::runtime_error("corrupt journal frame: not a new recordable mutation");
    static_cast<void>(engine.execute(*command));
    if (engine.sequence() != *sequence) throw std::logic_error("journal replay sequence mismatch");
    ++info_.recovered_records;
}

void Journal::recover(Engine& engine, std::uint64_t file_size) {
    const auto max_file_size = journal_header.size() +
        static_cast<std::uint64_t>(engine.command_limit()) * (max_frame_bytes + 1U) + max_frame_bytes;
    if (file_size > max_file_size) throw std::runtime_error("journal exceeds configured recovery byte bound");
    if (file_size < journal_header.size()) throw std::runtime_error("unsupported or incomplete journal header");
    std::string header(journal_header.size(), '\0');
    std::size_t header_read = 0;
    while (header_read < header.size()) {
        const auto count = read_at(fd_, header.data() + header_read, header.size() - header_read, static_cast<off_t>(header_read));
        if (count == 0) throw std::runtime_error("journal changed while reading header");
        header_read += static_cast<std::size_t>(count);
    }
    if (header != journal_header) throw std::runtime_error("unsupported or corrupt journal header");
    std::array<char, 64 * 1024> buffer {};
    std::string frame;
    frame.reserve(max_frame_bytes);
    std::uint64_t offset = journal_header.size(), valid_boundary = offset;
    while (offset < file_size) {
        const auto wanted = static_cast<std::size_t>(std::min<std::uint64_t>(buffer.size(), file_size - offset));
        const auto count = read_at(fd_, buffer.data(), wanted, static_cast<off_t>(offset));
        if (count == 0) throw std::runtime_error("journal changed while reading records");
        for (ssize_t i = 0; i < count; ++i) {
            const char c = buffer[static_cast<std::size_t>(i)];
            if (c == '\n') {
                replay_frame(frame, engine);
                frame.clear();
                valid_boundary = offset + static_cast<std::uint64_t>(i) + 1;
            } else {
                if (frame.size() >= max_frame_bytes) throw std::runtime_error("journal frame exceeds recovery byte bound");
                frame.push_back(c);
            }
        }
        offset += static_cast<std::uint64_t>(count);
    }
    if (!frame.empty()) {
        // Only an unterminated final frame is repairable. Any complete corrupt
        // record, even the last one, has already failed replay above.
        if (::ftruncate(fd_, static_cast<off_t>(valid_boundary)) < 0) io_error("cannot truncate incomplete journal tail");
        sync_file(fd_);
        info_.truncated_tail_bytes = file_size - valid_boundary;
    }
    engine.check_invariants();
}

void Journal::append(const Command& command, std::uint64_t sequence) {
    if (failed_) throw std::runtime_error("journal is unavailable after a previous write or sync error");
    if (!command.mutation() || sequence != last_sequence_ + 1 || command.canonical.size() > max_command_bytes)
        throw std::invalid_argument("append requires the next canonical mutation");
    const auto sequence_text = std::to_string(sequence);
    const auto covered = sequence_text + '\t' + command.canonical;
    const auto frame = sequence_text + '\t' + std::to_string(command.canonical.size()) + '\t' + checksum_hex(covered) + '\t' + command.canonical + '\n';
    crash_test_hook("before_append", command.request_id);
    try {
        write_all(fd_, frame);
        if (fault_selected("sync_error", command.request_id)) throw std::runtime_error("injected journal sync error");
        sync_file(fd_);
        last_sequence_ = sequence;
        crash_test_hook("after_sync", command.request_id);
    } catch (...) {
        failed_ = true;
        throw;
    }
}

}  // namespace matchledger
