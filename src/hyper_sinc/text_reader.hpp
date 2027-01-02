#pragma once

#include "common.hpp"

// ============================================================
// Text files that say how something sounds: reads them and names the line that is wrong. Filter styles and DSD modulators use it.
// ============================================================

// The text of a small file. A pipe could keep the music waiting, so only a regular file is read.
inline std::string small_file(const std::string& path, const std::string& name) {
    constexpr size_t kMaxBytes = 262144;
    std::error_code ec;
    std::ifstream in;
    if (fs::is_regular_file(path, ec)) in.open(path, std::ios::binary);
    std::string text(kMaxBytes + 1, '\0');
    in.read(text.data(), static_cast<std::streamsize>(text.size()));
    if (!in.is_open() || in.bad()) throw std::invalid_argument(name + ": the file cannot be read");
    text.resize(static_cast<size_t>(in.gcount()));
    if (text.size() > kMaxBytes) throw std::invalid_argument(name + ": the file is larger than " + std::to_string(kMaxBytes) + " bytes");
    return text;
}

// A word for the page: name, short or group, perhaps with a language behind it, as in name.zh
inline bool is_page_text(std::string_view key) {
    const std::string_view kind = key.substr(0, key.find('.')), language = key.substr(std::min(kind.size() + 1, key.size()));
    return (kind == "name" || kind == "short" || kind == "group") &&
           (key == kind || (!language.empty() && std::all_of(language.begin(), language.end(), [](char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-'; })));
}

// The words of a file, line by line, and what to say about them.
class StyleReader {
    std::string name;
    std::string_view rest;
    int line = 0; // the last one read

public:
    struct Word {
        std::string_view text;
        int line;
    };
    using Words = std::vector<Word>;

    StyleReader(std::string file, std::string_view text) : name(std::move(file)), rest(text) {
        if (rest.starts_with("\xEF\xBB\xBF")) rest.remove_prefix(3); // some editors put a byte order mark in front
        if (const size_t good = utf8_until(rest); good < rest.size()) {
            refuse(1 + static_cast<int>(std::count(rest.begin(), rest.begin() + static_cast<std::ptrdiff_t>(good), '\n')), "this is not UTF-8");
        }
    }

    int last_line() const noexcept { return std::max(line, 1); }

    [[noreturn]] void refuse(int at, const std::string& what) const {
        throw std::invalid_argument(name + " line " + std::to_string(at) + ": " + what);
    }

    // Text of a file in a message, which also goes into the telemetry.
    static std::string plain(std::string_view text, size_t most) {
        std::string s(text.substr(0, most));
        for (char& c : s) if (c < ' ' || c > '~') c = '?';
        return text.size() > most ? s + "..." : s;
    }
    static std::string quoted(std::string_view text) { return '"' + plain(text, 24) + '"'; }

    // Goes on to the next line with words. False at the end.
    bool next(Words& words) {
        constexpr std::string_view blank = " \t";
        words.clear();
        while (words.empty() && !rest.empty()) {
            const std::string_view row = rest.substr(0, rest.find_first_of("\r\n"));
            rest.remove_prefix(row.size());
            rest.remove_prefix(rest.starts_with("\r\n") ? 2 : rest.empty() ? 0 : 1);
            ++line;
            for (size_t a = row.find_first_not_of(blank); a != row.npos && !(words.empty() && row[a] == '#');) {
                const size_t b = std::min(row.find_first_of(blank, a), row.size());
                words.push_back({row.substr(a, b - a), line});
                a = row.find_first_not_of(blank, b);
            }
        }
        return !words.empty();
    }

    static bool begins_like_a_number(const Word& w) noexcept { return w.text.find_first_of("0123456789+-.") == 0; }

    double number(const Word& w) const {
        const std::string s(w.text);
        char* end = nullptr;
        const double v = std::strtod(s.c_str(), &end); // the locale is always "C" here
        if (s.find_first_not_of("0123456789+-.eE") != s.npos || end != s.c_str() + s.size() || !std::isfinite(v)) refuse(w.line, quoted(s) + " is not a number");
        return v;
    }

    double number(const Word& w, double lo, double hi) const {
        const double v = number(w);
        if (v < lo || v > hi) refuse(w.line, plain(w.text, 24) + " is not between " + std::to_string(std::lround(lo)) + " and " + std::to_string(std::lround(hi)));
        return v;
    }

    int whole(const Word& w, int lo = 0, int hi = std::numeric_limits<int>::max()) const {
        int v = 0;
        if (w.text.find_first_not_of("0123456789") != w.text.npos) refuse(w.line, quoted(w.text) + " is not a whole number");
        if (std::from_chars(w.text.data(), w.text.data() + w.text.size(), v).ec != std::errc{}) v = std::numeric_limits<int>::max(); // as good as any other of that size
        if (v < lo) refuse(w.line, plain(w.text, 24) + " is less than " + std::to_string(lo));
        if (v > hi) refuse(w.line, plain(w.text, 24) + " is more than " + std::to_string(hi));
        return v;
    }

private:
    static size_t utf8_until(std::string_view s) noexcept {
        const auto byte = [&](size_t i) { return static_cast<unsigned char>(s[i]); };
        for (size_t i = 0; i < s.size();) {
            const unsigned c = byte(i);
            const size_t n = c < 0x80 ? 1 : c >= 0xC2 && c < 0xE0 ? 2 : c >= 0xE0 && c < 0xF0 ? 3 : c >= 0xF0 && c < 0xF5 ? 4 : 0;
            if (n == 0 || n > s.size() - i) return i;
            // Not in a longer form than needed, no half of a surrogate pair, nothing above U+10FFFF.
            if ((c == 0xE0 && byte(i + 1) < 0xA0) || (c == 0xED && byte(i + 1) > 0x9F) || (c == 0xF0 && byte(i + 1) < 0x90) || (c == 0xF4 && byte(i + 1) > 0x8F)) return i;
            for (size_t k = 1; k < n; ++k) if ((byte(i + k) & 0xC0) != 0x80) return i;
            i += n;
        }
        return s.size();
    }
};
