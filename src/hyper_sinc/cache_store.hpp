#pragma once

#include "common.hpp"

// ============================================================
// Upkeep of the shared cache directory: size limits per file family and leftovers of interrupted writes
// ============================================================
namespace cache_store {

constexpr uint64_t kFilterBytes = 2ULL << 30; // hsinc_v*: upsampling filters
constexpr uint64_t kRoomBytes = 256ULL << 20; // brir_v*: synthesised rooms

// Marks a file as recently used.
inline void touch(const std::string& path) noexcept {
    std::error_code ec;
    fs::last_write_time(path, fs::file_time_type::clock::now(), ec);
}

// Deletes the least recently used "<family>*.bin" files, of any version, until the family fits `max_bytes`, and
// "<family>*.bin.tmp.*" files that no writer has touched for an hour. `keep` is never deleted.
inline void tidy(const std::string& dir, const std::string& family, uint64_t max_bytes, const std::string& keep) noexcept {
    try {
        struct Entry { fs::path path; uint64_t bytes; fs::file_time_type used; };
        std::vector<Entry> files;
        uint64_t total = 0;
        const fs::path keep_name = fs::path(keep).filename();
        const auto now = fs::file_time_type::clock::now();
        for (const auto& item : fs::directory_iterator(dir)) {
            const std::string name = item.path().filename().string();
            std::error_code ec;
            if (!name.starts_with(family) || !item.is_regular_file(ec)) continue;
            const auto used = item.last_write_time(ec);
            if (ec) continue;
            if (name.find(".bin.tmp.") != std::string::npos) {
                if (used < now - std::chrono::hours(1)) fs::remove(item.path(), ec);
                continue;
            }
            const uint64_t bytes = item.file_size(ec);
            if (ec || !name.ends_with(".bin")) continue;
            // Give older engines a day to reuse their own files. Only unlink
            // completed entries. An existing descriptor or mapping remains valid.
            if (family == "hsinc_v" && used < now - std::chrono::hours(24) && item.path().filename() != keep_name) {
                uint32_t version = 0;
                const char* end = name.data() + name.size();
                const auto parsed = std::from_chars(name.data() + family.size(), end, version);
                if (parsed.ec == std::errc{} && version < CACHE_VERSION &&
                    std::string_view(parsed.ptr, end).starts_with("_w") && fs::remove(item.path(), ec)) continue;
            }
            total += bytes;
            files.push_back({item.path(), bytes, used});
        }
        std::sort(files.begin(), files.end(), [](const Entry& a, const Entry& b) { return a.used < b.used; });
        for (const auto& f : files) {
            if (total <= max_bytes) break;
            std::error_code ec;
            if (f.path.filename() != keep_name && fs::remove(f.path, ec)) total -= f.bytes;
        }
    } catch (...) {
        // Housekeeping must never stop playback.
    }
}

// Writes a cache file under another name first, so that nobody ever reads half of it.
template <class Fill>
inline void write(const std::string& cache_dir, const std::string& final_p,
                  const char* family, uint64_t limit, Fill&& fill) noexcept {
    if (cache_dir.empty()) return;
    try {
        std::filesystem::create_directories(cache_dir);
        static std::atomic<uint64_t> seq{0};
        std::string tmp_p;
        int fd = -1;
        for (int attempt = 0; attempt < 16 && fd < 0; ++attempt) {
            tmp_p = final_p + ".tmp." + std::to_string(::getpid()) + "." + std::to_string(++seq);
            fd = ::open(tmp_p.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
        }
        if (fd < 0) return;
        auto write_all = [&](const void* buf, size_t bytes) -> bool {
            const auto* ptr = static_cast<const char*>(buf);
            size_t done = 0;
            while (done < bytes) {
                const ssize_t n = ::write(fd, ptr + done, bytes - done);
                if (n < 0) {
                    if (errno == EINTR) continue;
                    return false;
                }
                if (n == 0) return false;
                done += static_cast<size_t>(n);
            }
            return true;
        };
        const bool ok = fill(write_all);
        const bool close_ok = (::close(fd) == 0);
        if (!ok || !close_ok || ::rename(tmp_p.c_str(), final_p.c_str()) != 0) {
            ::unlink(tmp_p.c_str());
            return;
        }
        tidy(cache_dir, family, limit, final_p);
    } catch (...) {}
}

} // namespace cache_store
