// sox-dsd: SoX itself, and two conversions of stereo sound for which it makes better use of the processor. SoX lets one effect work
// for a while, then the next one; here all of them work at the same time, with a thread for each channel of each.
//
//   sox-dsd modulate <rate> <24 or 32 bits> <DSD rate> <modulator> <bits to drop in front> <DSF file or -> < samples
//   sox-dsd decode <rate> <DSF or DSDIFF file> > samples of 32 bits
//   sox-dsd decode <rate> - <dsf, dff, or the rate of samples of 32 bits> < DSD or samples > samples of 32 bits
//   sox-dsd <anything else>        what SoX does with it
//
// The effects and the formats of the files are those of the library of SoX as it is, so that not a bit differs from
//
//   sox -t raw -r <rate> -e signed-integer -b <bits> -c 2 -L - -t dsf -b 1 <output> rate -v -s <DSD rate> sdm -f <modulator> trim <drop>s
//   sox <input> -t raw -e signed-integer -b 32 -c 2 -L - gain -6.0 rate -v -s <rate>
//
// This file is part of the DSP Console and under the AGPL-3.0. SoX is GPL-2.0-or-later, its library LGPL-2.1-or-later.

#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include <mutex>
#include <string_view>
#include <thread>
#include <unistd.h>
#include <utility>
#include <vector>

#include <sox.h>

extern "C" int sox_main(int argc, char** argv);  // the main() of SoX, which the package gives this name

namespace {

[[noreturn]] void fail(const char* what, const char* why) {
    std::fprintf(stderr, "sox-dsd: %s: %s\n", what, why);
    _exit(1);  // with all threads, whatever they wait for
}

struct Block {  // samples of one channel; without any, it is the end
    std::size_t size = 0;
    alignas(64) std::array<sox_sample_t, 32768> samples;
};

// Takes blocks from one thread to another. Either of them sleeps while there is no room, or nothing to take. "rate" makes up to
// 220,000 samples at once: with room for less, it and the modulator would take turns instead of working at the same time. The room
// grows from a single block, so that on few processors the first sound is not kept waiting by work on what follows it.
class Queue {
public:
    Block& to_fill() { return wait([&] { return filled_ - emptied_ < std::min(blocks_.size(), emptied_ + 1); }, filled_); }
    Block& to_empty() { return wait([&] { return filled_ != emptied_; }, emptied_); }
    void filled() { pass(filled_); }
    void emptied() { pass(emptied_); }

private:
    template <class Ready>
    Block& wait(Ready ready, const std::size_t& at) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, ready);
        return blocks_[at % blocks_.size()];
    }
    void pass(std::size_t& at) {
        {
            std::lock_guard lock(mutex_);
            ++at;
        }
        changed_.notify_one();
    }

    std::array<Block, 8> blocks_;
    std::size_t filled_ = 0, emptied_ = 0;
    std::mutex mutex_;
    std::condition_variable changed_;
};
using Stereo = std::array<Queue, 2>;

void read_all(sox_format_t& file, Stereo& out) {
    static std::array<sox_sample_t, 2 * 32768> frames;
    const std::size_t channels = file.signal.channels, most = file.signal.rate < 2e6 ? 4096 : 32768;  // more would only delay the first sound
    for (std::size_t size = 1; size;) {
        size = sox_read(&file, frames.data(), most * channels) / channels;
        if (std::ferror(static_cast<std::FILE*>(file.fp))) fail("cannot read", std::strerror(file.sox_errno));
        for (std::size_t ch = 0; ch < 2; ++ch) {
            Block& block = out[ch].to_fill();
            if (channels == 1) std::copy_n(frames.data(), size, block.samples.data());  // the same on both sides
            else for (std::size_t i = 0; i < size; ++i) block.samples[i] = frames[2 * i + ch];
            block.size = size;
            out[ch].filled();
        }
    }
}

// An effect takes as much as it likes, and may hand on what it makes of that only when it is asked again. These do not fail any more
// once they have started.
void run(sox_effect_t& effect, Queue& in, Queue& out) {
    static std::mutex ending;  // drain() of "rate" has a variable that is one and the same for all channels
    for (bool more = true; more;) {
        const Block& given = in.to_empty();
        more = given.size != 0;
        for (std::size_t used = 0, made = 1; used < given.size || made;) {
            Block& block = out.to_fill();
            std::size_t taken = given.size - used;
            made = block.samples.size();
            if (more) {
                effect.handler.flow(&effect, given.samples.data() + used, block.samples.data(), &taken, &made);
            } else {
                std::lock_guard lock(ending);
                effect.handler.drain(&effect, block.samples.data(), &made);
            }
            used += taken;
            block.size = made;
            if (made || !more) out.filled();
        }
        in.emptied();
    }
}

void write_all(sox_format_t& file, Stereo& in, std::uint64_t drop) {
    static std::array<sox_sample_t, 2 * 32768> frames;
    for (bool begun = false;;) {
        const Block &left = in[0].to_empty(), &right = in[1].to_empty();  // always as long as each other
        if (!left.size) return;
        const std::size_t from = std::min<std::uint64_t>(drop, left.size), size = 2 * (left.size - from);
        drop -= from;
        for (std::size_t i = 0; i < size; i += 2) {
            frames[i] = left.samples[from + i / 2];
            frames[i + 1] = right.samples[from + i / 2];
        }
        in[0].emptied();
        in[1].emptied();
        sox_write(&file, frames.data(), size);
        if (file.sox_errno) fail("cannot write", std::strerror(file.sox_errno));  // what sox_write returns does not always tell
        if (size && !std::exchange(begun, true) && std::fflush(static_cast<std::FILE*>(file.fp)) != 0)  // the player waits for the first sound
            fail("cannot write", std::strerror(errno));
    }
}

struct Effect {
    const char* name;
    std::vector<const char*> options;
};

int convert(sox_format_t* in, sox_format_t* out, std::initializer_list<Effect> effects, std::uint64_t drop = 0) {
    if (!in || !out) return 1;  // SoX has told why, here and below
    if (in->signal.channels > 2) fail("cannot convert", "more than two channels");
    sox_effects_chain_t* const chain = sox_create_effects_chain(&in->encoding, &out->encoding);  // here it only holds them
    sox_signalinfo_t signal = in->signal;
    signal.channels = 2;  // as read_all() hands them on
    const auto add = [&](const Effect& e) {
        sox_effect_t* effect = sox_create_effect(sox_find_effect(e.name));
        if (sox_effect_options(effect, int(e.options.size()), const_cast<char* const*>(e.options.data())) != SOX_SUCCESS ||
            sox_add_effect(chain, effect, &signal, &out->signal) != SOX_SUCCESS)
            _exit(1);
        return chain->length;
    };
    static std::array<Stereo, 3> queues;
    std::vector<std::jthread> threads;
    threads.emplace_back(read_all, std::ref(*in), std::ref(queues[0]));
    std::size_t steps = 0;
    for (const Effect& e : effects) {
        const std::size_t at = chain->length;
        if (add(e) == at) continue;  // "rate" has nothing to do
        // "gain" has a single part for all channels and is needed twice. The others have one for each, which share their filters.
        sox_effect_t* const left = chain->effects[at];
        sox_effect_t* const right = left->flows == 2 ? left + 1 : chain->effects[add(e) - 1];
        threads.emplace_back(run, std::ref(*left), std::ref(queues[steps][0]), std::ref(queues[steps + 1][0]));
        threads.emplace_back(run, std::ref(*right), std::ref(queues[steps][1]), std::ref(queues[steps + 1][1]));
        ++steps;
    }
    write_all(*out, queues[steps], drop);
    threads.clear();

    sox_delete_effects_chain(chain);  // which tells how many samples were clipped
    // SoX then goes back to the head of a DSF file and fills in the length. In a pipe it cannot, and the head stays as it is.
    const bool ended = !out->handler.stopwrite || out->handler.stopwrite(out) == SOX_SUCCESS || (!out->seekable && out->sox_errno == SOX_EOF);
    if (!ended || std::fflush(nullptr) != 0) fail("cannot write", std::strerror(errno));
    return 0;
}

unsigned number(const char* text, unsigned least, unsigned most) {
    unsigned value = 0;
    const char* const end = text + std::strlen(text);
    const auto [stop, error] = std::from_chars(text, end, value);
    if (error != std::errc() || stop != end || value < least || value > most) fail("cannot be used here", text);
    return value;
}

sox_signalinfo_t stereo(unsigned rate, unsigned bits) { return {double(rate), 2, bits, SOX_UNSPEC, nullptr}; }

// Samples come in and go out with the lowest byte first.
sox_format_t* samples(bool out, unsigned rate, unsigned bits) {
    const sox_signalinfo_t signal = stereo(rate, bits);
    const sox_encodinginfo_t pcm{SOX_ENCODING_SIGN2, bits, 0, sox_option_no, sox_option_no, sox_option_no, sox_false};
    return out ? sox_open_write("-", &signal, &pcm, "raw", nullptr, nullptr) : sox_open_read("-", &signal, &pcm, "raw");
}

int modulate(char** args) {
    const unsigned rate = number(args[0], 8000, 1536000), bits = number(args[1], 24, 32), drop = number(args[4], 0, 1u << 31);
    if (bits % 8) fail("cannot be used here", args[1]);
    const sox_signalinfo_t dsd = stereo(number(args[2], 2822400, 24576000), 1);
    return convert(samples(false, rate, bits), sox_open_write(args[5], &dsd, nullptr, "dsf", nullptr, nullptr),
                   {{"rate", {"-v", "-s", args[2]}}, {"sdm", {"-f", args[3]}}}, drop);
}

int decode(char** args, const char* kind) {
    const unsigned rate = number(args[0], 8000, 1536000);
    const bool pcm = kind && *kind >= '0' && *kind <= '9';
    return convert(pcm ? samples(false, number(kind, 8000, 1536000), 32) : sox_open_read(args[1], nullptr, nullptr, kind), samples(true, rate, 32),
                   {{"gain", {"-6.0"}}, {"rate", {"-v", "-s", args[0]}}});
}

}  // namespace

int main(int argc, char** argv) {
    const std::string_view task = argc > 1 ? argv[1] : "";
    if (task != "modulate" && task != "decode") return sox_main(argc, argv);
    if (task == "modulate" ? argc != 8 : argc != 4 && argc != 5)
        fail("usage", "modulate <rate> <bits> <DSD rate> <modulator> <bits to drop> <file or ->, or decode <rate> <file or -> [what - is]");
    sox_get_globals()->bufsiz = 32768;  // bytes at once, for reading and for writing
    sox_init();
    return task == "modulate" ? modulate(argv + 2) : decode(argv + 2, argv[4]);
}
