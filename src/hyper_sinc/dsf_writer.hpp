#pragma once

#include "common.hpp"

// ============================================================
// DSF, the files that carry DSD: 92 bytes about the music, then 4096 bytes of the left channel, 4096 of the right, and so on
//
// The first bit of a byte is at the bottom here, the other way round than from the modulator. 0 fills up the last blocks.
// ============================================================
class DsfWriter {
    static constexpr size_t kBlock = 4096;

    std::array<uint8_t, 2 * kBlock> blocks{};
    size_t filled = 0; // bytes of each channel in them

    void put(uint8_t left, uint8_t right, std::vector<uint8_t>& out) {
        const auto turned = [](unsigned b) { return static_cast<uint8_t>(((b * 0x80200802ULL) & 0x0884422110ULL) * 0x0101010101ULL >> 32); };
        blocks[filled] = turned(left);
        blocks[filled + kBlock] = turned(right);
        if (++filled < kBlock) return;
        out.insert(out.end(), blocks.begin(), blocks.end());
        blocks.fill(0);
        filled = 0;
    }

public:
    static constexpr size_t kHead = 92;

    // What stands in front of the blocks. `bits` is the length of each channel. Before it is known the numbers are those that
    // sox-dsd writes into a pipe; they have to be put right at the end, or no player makes a sound of it.
    static std::array<uint8_t, kHead> head(uint32_t dsd_rate, std::optional<uint64_t> bits) noexcept {
        const uint64_t data = bits ? (*bits + 8 * kBlock - 1) / (8 * kBlock) * (2 * kBlock) : 0;
        std::array<uint8_t, kHead> h{};
        size_t at = 0;
        const auto text = [&](std::string_view s) { at = static_cast<size_t>(std::copy(s.begin(), s.end(), h.begin() + static_cast<std::ptrdiff_t>(at)) - h.begin()); };
        const auto number = [&](uint64_t v, size_t bytes) { for (size_t i = 0; i < bytes; ++i) h[at++] = static_cast<uint8_t>(v >> 8 * i); };
        text("DSD ");
        number(28, 8);
        number(bits ? kHead + data : 0, 8); // of the whole file
        number(0, 8);                       // no tags
        text("fmt ");
        number(52, 8);
        number(1, 4); // version
        number(0, 4); // plain DSD
        number(2, 4); // stereo
        number(2, 4); // channels
        number(dsd_rate, 4);
        number(1, 4); // the first bit at the bottom
        number(bits.value_or(~uint64_t{0}), 8);
        number(kBlock, 4);
        number(0, 4);
        text("data");
        number(12 + data, 8);
        return h;
    }

    // Bytes for the left and the right in turn, as they come from DsdConverter. Adds the blocks that are full to `out`.
    void run(std::span<const uint8_t> bytes, std::vector<uint8_t>& out) {
        for (size_t i = 0; i + 1 < bytes.size(); i += 2) put(bytes[i], bytes[i + 1], out);
    }
    void finish(std::vector<uint8_t>& out) {
        while (filled > 0) put(0, 0, out);
    }
};
